"""Listen again to the edges of a class: short pieces, cut at the speaker's pauses.

The transcript of the whole recording is made in long chunks. Whisper then skips much of the
chanting and its segment times are coarse. For the opening (up to the oblations) and the last
minutes, the audio is split where the speaker pauses (loudness) and every piece is transcribed
on its own, with word times. Boundaries come from the audio; the text only says what a piece is.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from mam.config import Settings
from mam.errors import MamError
from mam.helpers.audio_optimizer.ffmpeg import binary
from mam.helpers.progress import check_cancelled, report
from mam.helpers.transcriber import Segment
from mam.tools.class_trimmer import phrases

log = logging.getLogger(__name__)

SR = 16000
HOP = 320  # 20 ms loudness frames
MIN_PAUSE_S = 0.7
LONG_PIECE_S = 12.0  # in longer pieces Whisper skips chanting: split them at shorter pauses
SHORT_PAUSE_S = 0.4
MAX_PIECE_S = 28.0  # Whisper hears at most 30 s at once
MIN_PIECE_S = 0.25
PAD_BEFORE_S, PAD_AFTER_S = 0.15, 0.2  # audio given to Whisper around a piece

END_S = 150.0  # the last minutes: the closing "ki jaya"
NO_VERSE_S = 240.0  # without a verse only the opening mantra and ambience matter
LEAD_S = 180.0  # the opening mantra comes before the announcement
AFTER_ANNOUNCE_S = 12 * 60.0  # the oblations usually end within this
UNANNOUNCED_S = 15 * 60.0
MAX_AFTER_S = 30 * 60.0
AFTER_OBLATION_S = 150.0
AFTER_TRANSLATION_S = 7 * 60.0


@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class Piece:
    start: float
    end: float
    words: list[Word] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


@dataclass
class Heard:
    window: tuple[float, float]
    pieces: list[Piece]

    def to_dict(self) -> dict[str, Any]:
        return {
            "window": list(self.window),
            "pieces": [
                {
                    "start": round(p.start, 3),
                    "end": round(p.end, 3),
                    "words": [[round(w.start, 3), round(w.end, 3), w.text] for w in p.words],
                }
                for p in self.pieces
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Heard:
        pieces = [
            Piece(p["start"], p["end"], [Word(*w) for w in p["words"]]) for p in data["pieces"]
        ]
        return cls((data["window"][0], data["window"][1]), pieces)


def spread_words(text: str, start: float, end: float) -> list[Word]:
    """Word times when the engine gives none: spread evenly by word length."""
    words = text.split()
    total = sum(len(w) for w in words)
    out, at = [], start
    for word in words:
        width = (end - start) * len(word) / total
        out.append(Word(at, at + width, word))
        at += width
    return out


def _sounding(db: np.ndarray) -> np.ndarray:
    """Which frames are sound, with the level taken from these frames themselves."""
    floor, loud = np.percentile(db, 8), np.percentile(db, 92)
    return db > floor + 0.35 * (loud - floor)


def _runs(sounding: np.ndarray, min_pause: float) -> list[tuple[int, int]]:
    """Stretches of sound, in frames, separated by pauses of at least `min_pause`."""
    frame = HOP / SR
    spans: list[tuple[int, int]] = []
    start = last = None
    for i, on in enumerate(sounding):
        if on:
            start = i if start is None else start
            last = i
        elif start is not None and (i - last) * frame >= min_pause - 1e-9:
            spans.append((start, last + 1))
            start = None
    if start is not None:
        spans.append((start, last + 1))
    return spans


def utterances(samples: np.ndarray) -> list[tuple[float, float]]:
    """(start, end) seconds of the stretches of sound between pauses. The level that counts as
    sound is taken from these samples, so it follows the recording's own noise. A long stretch
    is split again at shorter pauses, judged by its own level."""
    frame = HOP / SR
    frames = len(samples) // HOP
    if frames == 0:
        return []
    blocks = samples[: frames * HOP].reshape(frames, HOP).astype("float64")
    db = 20 * np.log10(np.sqrt(np.mean(blocks**2, axis=1) + 1e-12))
    todo: list[tuple[int, int]] = []
    for a, b in _runs(_sounding(db), MIN_PAUSE_S):
        if (b - a) * frame <= LONG_PIECE_S:
            todo.append((a, b))
            continue
        parts = _runs(_sounding(db[a:b]), SHORT_PAUSE_S)
        todo += [(a + x, a + y) for x, y in parts]
    out: list[tuple[float, float]] = []
    while todo:
        x, y = todo.pop(0)
        if (y - x) * frame < MIN_PIECE_S:
            continue
        if (y - x) * frame <= MAX_PIECE_S:
            out.append((x * frame, y * frame))
            continue
        # still too long for Whisper: cut at the quietest frame, again and again
        low = x + int(5.0 / frame)
        high = min(y - int(2.0 / frame), x + int(MAX_PIECE_S / frame))
        cut = low + int(np.argmin(db[low:high]))
        todo[:0] = [(x, cut), (cut, y)]
    return out


def windows(
    segs: list[Segment], duration: float, *, announce_at: float | None, has_verse: bool
) -> list[tuple[float, float]]:
    """Which stretches to listen to again, from the transcript of the whole recording."""
    if not has_verse:
        return [(0.0, min(NO_VERSE_S, duration))]
    base = announce_at or 0.0
    start = max(0.0, base - LEAD_S)
    end = base + (AFTER_ANNOUNCE_S if announce_at is not None else UNANNOUNCED_S)
    for s in segs:
        if not base <= s.start <= base + MAX_AFTER_S:
            continue
        if phrases.is_oblation(s.text):
            end = max(end, s.end + AFTER_OBLATION_S)
        elif phrases.says_translation(s.text):
            end = max(end, s.end + AFTER_TRANSLATION_S)
    end = min(end, duration)
    tail = (max(0.0, duration - END_S), duration)
    if end >= tail[0]:
        return [(start, duration)]
    return [(start, end), tail]


def transcribe_pieces(
    samples: np.ndarray,
    window: tuple[float, float],
    hear: Callable[[int, float, float], dict[str, Any]],
    *,
    first_index: int = 0,
) -> Heard:
    """Split `window` of `samples` at its pauses and transcribe each piece with `hear(index,
    start, end)`, which answers like Whisper with times relative to `start`."""
    lo, hi = window
    part = samples[int(lo * SR) : int(hi * SR)]
    scale = 32768.0 if part.dtype == np.int16 else 1.0
    spans = utterances(part.astype("float32") / scale)
    pieces = []
    for n, (a, b) in enumerate(spans):
        check_cancelled()
        start = max(0.0, lo + a - PAD_BEFORE_S)
        result = hear(first_index + n, start, lo + b + PAD_AFTER_S)
        words: list[Word] = []
        for seg in result.get("segments", []):
            if seg.get("words"):
                for w in seg["words"]:
                    text = str(w.get("word", "")).strip()
                    if text and w.get("start") is not None and w.get("end") is not None:
                        words.append(Word(start + w["start"], start + w["end"], text))
            else:
                text = (seg.get("text") or "").strip()
                if text:
                    words += spread_words(text, start + seg["start"], start + seg["end"])
        pieces.append(Piece(lo + a, lo + b, words))
        if n % 10 == 0:
            report(f"Listening to the edges: piece {n + 1} of {len(spans)}")
    return Heard(window, pieces)


def decode(audio: Path) -> np.ndarray:
    """The whole recording as 16 kHz mono, the timeline the transcript uses."""
    proc = subprocess.run(
        [binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(audio), "-map"]
        + ["0:a:0", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise MamError(f"ffmpeg could not read {audio.name}: {proc.stderr[-300:]!r}")
    return np.frombuffer(proc.stdout, dtype=np.int16)


def listen(
    audio: Path, spans: list[tuple[float, float]], settings: Settings, language: str = "en"
) -> list[Heard]:
    """Transcribe the pieces of every window, with mlx-whisper or whisper.cpp."""
    from mam.helpers.transcriber.backends import _cpp_fallback_for, pick_backend
    from mam.helpers.transcriber.mlx_runner import REPAIR_OPTIONS, MlxRunner

    samples = decode(audio)
    timeout = float(settings.transcribe_chunk_timeout_s)
    runner = None
    if pick_backend(settings) == "mlx":
        runner = MlxRunner(
            audio, settings.whisper_mlx_model, language, True, float(settings.transcribe_chunk_s)
        )
        runner.start(timeout=max(120.0, timeout))

        def hear(index: int, start: float, end: float) -> dict[str, Any]:
            options = {**REPAIR_OPTIONS, "language": language}
            for attempt in (1, 2):
                try:
                    if runner.proc is None:
                        runner.start(timeout=max(120.0, timeout))
                    return runner.run_chunk(index, start, end, options, timeout)
                except MamError as exc:
                    check_cancelled()
                    log.warning("Piece at %.0f s, attempt %d: %s", start, attempt, exc)
            return {"segments": []}  # a lost piece leaves a gap, the review shows the result

    else:
        chunk = _cpp_fallback_for(audio, settings, language)
        if chunk is None:
            raise MamError("whisper.cpp is not set up (WHISPER_CLI and WHISPER_CPP_MODEL)")

        def hear(index: int, start: float, end: float) -> dict[str, Any]:
            return chunk(start, end)

    out, index = [], 0
    try:
        for window in spans:
            heard = transcribe_pieces(samples, window, hear, first_index=index)
            index += len(heard.pieces)
            out.append(heard)
    finally:
        if runner is not None:
            runner.stop()
    return out
