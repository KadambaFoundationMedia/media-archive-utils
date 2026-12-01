"""Transcription backends. Both return a `Transcript` with the same segment contract."""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from mam.config import Settings
from mam.errors import MamError
from mam.helpers.progress import killable
from mam.helpers.transcriber.models import Segment, Transcript

log = logging.getLogger(__name__)


def apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def mlx_available() -> bool:
    if not apple_silicon():
        return False
    try:
        import mlx_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def pick_backend(settings: Settings) -> str:
    """'mlx' on Apple Silicon when mlx-whisper is installed, else 'whispercpp'."""
    choice = settings.transcriber_backend
    if choice in ("mlx", "whispercpp"):
        return choice
    return "mlx" if mlx_available() else "whispercpp"


# ------------------------------------------------------------------------- mlx
def _timed_word(w: dict[str, Any]) -> dict[str, Any]:
    text = w.get("word", "")
    word = {"w": text.strip(), "s": w.get("start"), "e": w.get("end")}
    if w.get("probability") is not None:
        word["p"] = round(float(w["probability"]), 3)
    if text and not text.startswith(" "):
        word["glue"] = True
    return word


def _mlx_segments(result: dict[str, Any], with_words: bool) -> list[Segment]:
    language = result.get("language")
    segments = []
    for seg in result.get("segments", []):
        text = (seg.get("text") or "").strip()
        if not text or float(seg["end"]) - float(seg["start"]) < 0.02:
            continue  # empty, or a zero-length segment of a stuck decode
        logprob = seg.get("avg_logprob")
        words = seg.get("certainty") or None  # [{"w", "p"}] when word timestamps are off
        if with_words and seg.get("words"):
            words = [_timed_word(w) for w in seg["words"]]
        segments.append(
            Segment(
                start=float(seg["start"]),
                end=float(seg["end"]),
                text=text,
                language=language,
                confidence=None if logprob is None else float(logprob),
                words=words,
            )
        )
    return segments


def _cpp_fallback_for(audio: Path, settings: Settings, language: str | None):
    """A function that gives one chunk to whisper.cpp, or None when it is not set up."""
    cli = settings.whisper_cli or shutil.which("whisper-cli")
    model = settings.whisper_cpp_model
    if not cli or model is None or not Path(model).is_file():
        return None
    from mam.helpers.audio_optimizer.ffmpeg import binary, run

    def chunk(start: float, end: float) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(dir=settings.work_dir) as tmp:
            part = Path(tmp) / "chunk.wav"
            run([binary("ffmpeg"), "-hide_banner", "-nostats", "-y", "-ss", str(start),
                 "-t", str(end - start), "-i", str(audio), "-vn", "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", str(part)])  # fmt: skip
            t = transcribe_whispercpp(part, settings, language)
        return {
            "language": t.language,
            "segments": [
                {
                    "start": x.start,
                    "end": x.end,
                    "text": x.text,
                    "avg_logprob": None,
                    "certainty": x.words,
                }
                for x in t.segments
            ],
        }

    return chunk


def _plain(text: str) -> str:
    return re.sub(r"\W+", " ", text).strip().lower()


def _without_repeats(segments: list[Segment]) -> list[Segment]:
    """A repaired gap overlaps its neighbours by a few seconds: where two overlapping segments
    say the same (or one is the start of the other) keep the longer one."""
    out: list[Segment] = []
    for seg in segments:
        if out and seg.start < out[-1].end - 0.5:
            a, b = _plain(out[-1].text), _plain(seg.text)
            if a == b or b.startswith(a) or a.startswith(b):
                if len(b) > len(a):
                    out[-1] = seg
                continue
        out.append(seg)
    return out


def transcribe_mlx(audio: Path, settings: Settings, language: str | None) -> Transcript:
    try:
        import mlx_whisper  # noqa: F401
    except ImportError as exc:
        raise MamError("mlx-whisper is not installed. Run `uv sync` on the Mac.") from exc
    from importlib.metadata import PackageNotFoundError, version

    from mam.helpers.transcriber.chunking import (
        collapse_loops,
        is_invented_credit,
        looks_looped,
    )
    from mam.helpers.transcriber.mlx_runner import MlxRunner, run_chunks

    repo = settings.whisper_mlx_model
    from mam.helpers.transcriber import glossary

    terms = glossary.load(settings.sanskrit_glossary_path)
    prompt = terms.prompt() if terms and settings.transcribe_glossary_prompt else None
    results, events = run_chunks(
        lambda: MlxRunner(
            audio,
            repo,
            language,
            settings.transcribe_words,
            float(settings.transcribe_chunk_s),
            prompt,
            settings.transcribe_speech_only,
            settings.transcribe_unclear_below > 0,
        ),
        float(settings.transcribe_chunk_timeout_s),
        _cpp_fallback_for(audio, settings, language),
        None if language else settings.language_set(),
        "en",
    )
    segments: list[Segment] = []
    spans: dict[str, float] = {}
    loops = dropped = 0
    for chunk in results:
        offset = chunk["offset"]
        language_here = chunk.get("language")
        part = _mlx_segments(chunk, settings.transcribe_words)
        for seg in part:
            if is_invented_credit(seg.text):
                dropped += 1  # 'Altyazı M.K.', 'Shabbat Shalom': invented over music
                continue
            seg.start += offset
            seg.end += offset
            for w in seg.words or []:
                for key in ("s", "e"):
                    if w.get(key) is not None:
                        w[key] += offset
            if looks_looped(seg.text):
                loops += 1
                seg.text = collapse_loops(seg.text)
            segments.append(seg)
            if language_here:
                spans[language_here] = spans.get(language_here, 0.0) + (seg.end - seg.start)
    segments = _without_repeats(sorted(segments, key=lambda x: (x.start, x.end)))
    detected = language or (max(spans, key=spans.get) if spans else None)
    try:
        engine_version = version("mlx-whisper")
    except PackageNotFoundError:
        engine_version = None
    notes = {
        "chunks": len(results),
        "loops_collapsed": loops,
        "invented_dropped": dropped,
        "events": events,
        "skipped_chunks": sum(1 for e in events if e.get("skipped")),
        "non_speech_dropped": sum(e.get("non_speech_dropped", 0) for e in events),
    }
    return Transcript(
        segments=segments,
        language=detected,
        engine="mlx-whisper",
        engine_version=engine_version,
        model=repo,
        model_hash=None,
        backend="mlx",
        fallback=notes if (events or loops or dropped) else None,
    )


# ------------------------------------------------------------------ whisper.cpp
def whisper_cli_path(settings: Settings) -> str:
    found = settings.whisper_cli or shutil.which("whisper-cli")
    if not found:
        raise MamError("whisper-cli was not found. Install whisper.cpp (winget or Homebrew).")
    return found


def _cpp_words(tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The words of a segment from the tokens in whisper-cli's full JSON (`-ojf`)."""
    from mam.helpers.transcriber.unclear import group_words

    return group_words(
        (t["text"], [] if t.get("p") is None else [float(t["p"])])
        for t in tokens
        if t.get("text") and not t["text"].startswith("[_")  # [_BEG_], [_TT_150]
    )


def cpp_segments(data: dict[str, Any]) -> tuple[list[Segment], str | None]:
    """Normalize whisper-cli's `-oj` JSON (millisecond offsets) into segments."""
    language = (data.get("result") or {}).get("language")
    segments = []
    for item in data.get("transcription", []):
        text = (item.get("text") or "").strip()
        if not text:
            continue
        off = item.get("offsets") or {}
        segments.append(
            Segment(
                start=off.get("from", 0) / 1000,
                end=off.get("to", 0) / 1000,
                text=text,
                language=language,
                words=_cpp_words(item.get("tokens") or []) or None,
            )
        )
    return segments, language


def transcribe_whispercpp(audio: Path, settings: Settings, language: str | None) -> Transcript:
    cli = whisper_cli_path(settings)
    model = settings.whisper_cpp_model
    if model is None or not Path(model).is_file():
        raise MamError(
            "The whisper.cpp model (ggml-large-v3-turbo.bin) was not found. "
            "Set WHISPER_CPP_MODEL in .env."
        )
    from mam.helpers.audio_optimizer.ffmpeg import binary, run

    with tempfile.TemporaryDirectory(dir=settings.work_dir) as tmp:
        wav = Path(tmp) / "audio.wav"
        run([binary("ffmpeg"), "-hide_banner", "-nostats", "-y", "-i", str(audio), "-vn",
             "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])  # fmt: skip
        out = Path(tmp) / "out"
        threads = max(2, min(8, (os.cpu_count() or 4) - 2))
        limit = float(settings.transcribe_chunk_timeout_s) * 4 + 600  # a whole recording

        full = ["-ojf"] if settings.transcribe_unclear_below > 0 else []  # with the tokens

        def attempt(extra: list[str]) -> subprocess.CompletedProcess:
            try:
                cmd = [cli, "-m", str(model), "-f", str(wav), "-oj", "-of", str(out),
                       "-l", language or "auto", "-t", str(threads), "-tp", "0.0", "-mc", "0",
                       *full, *extra]  # fmt: skip
                popen = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
                )
                with killable(popen.kill):  # the Stop button ends it at once
                    try:
                        stdout, stderr = popen.communicate(timeout=limit)
                    except subprocess.TimeoutExpired as exc:
                        popen.kill()
                        popen.communicate()
                        raise MamError(f"whisper-cli made no result in {limit:.0f} s") from exc
                return subprocess.CompletedProcess(cmd, popen.returncode, stdout, stderr)
            except OSError as exc:
                raise MamError(f"whisper-cli could not start: {exc}") from exc

        fallback = None
        proc = attempt([])
        if proc.returncode != 0 and settings.whisper_device == "auto":
            fallback = {"from": "metal", "to": "cpu", "reason": proc.stderr[-300:]}
            proc = attempt(["-ng"])  # no GPU: local CPU
        if proc.returncode != 0:
            raise MamError(f"whisper-cli failed: {proc.stderr[-300:]}")
        # a token can hold half a letter (ṛ is several bytes), so bad bytes are replaced
        raw = out.with_suffix(".json").read_text(encoding="utf-8", errors="replace")
        data = json.loads(raw)
    segments, detected = cpp_segments(data)
    ver = subprocess.run([cli, "--help"], capture_output=True, text=True, check=False)
    return Transcript(
        segments=segments,
        language=detected or language,
        engine="whisper.cpp",
        engine_version=None if ver.returncode else "whisper-cli",
        model=Path(model).name,
        model_hash=None,
        backend="cpu" if fallback or sys.platform == "win32" else "metal",
        fallback=fallback,
    )


def run_backend(audio: Path, settings: Settings, language: str | None) -> Transcript:
    if pick_backend(settings) == "mlx":
        transcript = transcribe_mlx(audio, settings, language)
    else:
        transcript = transcribe_whispercpp(audio, settings, language)
    if settings.transcribe_glossary_fix:
        apply_glossary(transcript, settings)
    return transcript


def apply_glossary(transcript: Transcript, settings: Settings) -> int:
    """Write the glossary's spelling for the variants Whisper is known to produce."""
    from mam.helpers.transcriber import glossary

    terms = glossary.load(settings.sanskrit_glossary_path)
    if terms is None:
        return 0
    total = 0
    for seg in transcript.segments:
        seg.text, count = terms.correct(seg.text)
        total += count
    if total:
        transcript.fallback = {**(transcript.fallback or {}), "glossary_fixed": total}
    return total
