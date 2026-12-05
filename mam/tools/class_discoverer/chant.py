"""Listen to the chanted verse again, as Hindi.

Heard as English, Whisper garbles chanted Sanskrit or loops on it ('Sarasvatham atanusucham'
four times for the first half of SB 3.1.21, decided 2026-12-05). Told that the language is Hindi,
it writes the sounds in Devanagari far more faithfully. The pieces between the pauses after the
announcement are heard that way, read back as consonants for the comparison with vedabase.io,
and the lines of a confirmed verse replace the garbled lines of the transcript.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from pathlib import Path

from mam.config import Settings
from mam.helpers.transcriber import Segment, Transcript
from mam.helpers.vedabase import Verse
from mam.tools.class_discoverer.match import ngrams, skeleton
from mam.tools.class_trimmer.listen import Heard, listen

log = logging.getLogger(__name__)

LANGUAGE = "hi"
WINDOW_S = 200.0  # the verse is chanted, and repeated, right after the announcement
# English or Czech heard as Hindi loops until the token limit: a lower limit saves a fifth of the
# time and the chanted lines score the same
MAX_TOKENS = 120
LOOP_COPIES = 3  # this many lines with the same text are Whisper looping
LOOP_REACH_S = 60.0
LINE_MATCH = 0.45  # likeness of consonants at which a piece counts as these lines of the verse
MIN_TRIGRAMS = 6  # shorter pieces ('Hare Hare', a synonym) match by chance
MAX_LINES = 4  # a piece without pauses holds at most the whole verse

_DEVANAGARI = "कखगघङचछजझञटठडढणतथदधनपफबभमयरलळवशषसह"
_LATIN = "k kh g gh n c ch j jh n t th d dh n t th d dh n p ph b bh m y r l l v s s s h"
_SOUNDS = dict(zip(_DEVANAGARI, _LATIN.split(), strict=True)) | {
    "ं": "m", "ँ": "n", "ः": "h", "ृ": "r", "ऋ": "r",
}  # fmt: skip


def romanize(text: str) -> str:
    """The consonants of Devanagari text in Latin letters (vowels are not compared, so every
    other Devanagari sign counts as 'a'). Latin text passes unchanged."""
    return "".join(_SOUNDS.get(c) or ("a" if "ऀ" <= c <= "ॿ" else c) for c in text)


def hear(audio: Path, sha: str, start: float, settings: Settings) -> list[tuple[float, float, str]]:
    """(start, end, text) of the pieces from `start` on, heard as Hindi. Kept in the work
    folder by the audio's content, so a re-run listens once."""
    start = max(0.0, float(int(start)))
    kept = settings.work_dir / "class-discoverer" / "chant" / f"{sha}-{int(start)}.json"
    if kept.exists():
        heard = Heard.from_dict(json.loads(kept.read_text(encoding="utf-8")))
    else:
        heard = listen(
            audio,
            [(start, start + WINDOW_S)],
            settings,
            LANGUAGE,
            progress=(0.9, 0.95),
            decode_options={"sample_len": MAX_TOKENS},
        )[0]
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps(heard.to_dict(), ensure_ascii=False), encoding="utf-8")
    return [(p.start, p.end, p.text) for p in heard.pieces]


def as_segments(pieces: list[tuple[float, float, str]]) -> list[tuple[float, str]]:
    return [(a, romanize(text)) for a, _, text in pieces]


def verse_lines(heard: str, verses: list[Verse]) -> tuple[str, float] | None:
    """The run of lines of `verses` that sounds most like `heard`, if it sounds enough like it."""
    got = ngrams(list(skeleton(romanize(heard))))
    if len(got) < MIN_TRIGRAMS:
        return None
    best: tuple[str, float] | None = None
    for verse in verses:
        lines = [line.strip() for line in verse.transliteration.splitlines() if line.strip()]
        for i in range(len(lines)):
            for j in range(i + 1, min(i + MAX_LINES, len(lines)) + 1):
                text = " ".join(lines[i:j])
                wanted = ngrams(list(skeleton(text)))
                likeness = 2 * len(got & wanted) / (len(got) + len(wanted)) if wanted else 0.0
                if likeness >= LINE_MATCH and (best is None or likeness > best[1]):
                    best = (text, likeness)
    return best


def restore(
    transcript: Transcript, verses: list[Verse], pieces: list[tuple[float, float, str]]
) -> tuple[Transcript, int]:
    """The transcript with each recognised chanted piece written as the verse's own lines, in
    place of what was made of it before. Returns it with the number of pieces written."""
    chanted = []
    for start, end, text in pieces:
        found = verse_lines(text, verses)
        if found:
            chanted.append(Segment(start, end, found[0]))
    if not chanted:
        return transcript, 0

    def replaced(seg: Segment) -> bool:
        covered = sum(max(0.0, min(seg.end, c.end) - max(seg.start, c.start)) for c in chanted)
        return covered >= 0.5 * max(seg.end - seg.start, 0.001)

    gone = [s for s in transcript.segments if replaced(s)]
    texts = Counter(s.text for s in transcript.segments)
    looped = {s.text for s in gone if texts[s.text] >= LOOP_COPIES} - {c.text for c in chanted}
    first, last = chanted[0].start, chanted[-1].end

    def rest_of_loop(seg: Segment) -> bool:
        """A copy of a looped line that stood where the verse now stands, running on past it."""
        return seg.text in looped and first - LOOP_REACH_S <= seg.start <= last + LOOP_REACH_S

    segments = [s for s in transcript.segments if not (replaced(s) or rest_of_loop(s))]
    segments = sorted(segments + chanted, key=lambda s: s.start)
    transcript.segments = segments
    return transcript, len(chanted)
