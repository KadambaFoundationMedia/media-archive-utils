"""How clearly the speaker can be heard: a score from 0 to 100 and a "poor audio" mark.

SPEC.md section 5, "Audio quality". It costs no extra time: it reads the certainty Whisper
already stored with every word (`mam.helpers.transcriber.unclear`). Trying to improve the audio
first (ffmpeg filters, UVR5 vocal separation) was tested on 2026-12-01 and dropped: no reliable
gain in the transcript, and an hour per file for UVR.

- **Score:** 100 times the average certainty of the spoken words (muffled speech scores lower).
- **Unclear share:** the share of words that show as `[unclear]`.
- **Poor audio:** at least `poor_audio_stretches` stretches of 5 minutes, after the first
  10 minutes, with more than `poor_audio_unclear_percent` percent of their words unclear. The
  first minutes are left out because a class starts with chanting and a room settling in.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from mam.config import Settings
from mam.helpers.transcriber.models import Transcript
from mam.helpers.transcriber.unclear import guessed

STRETCH_S = 300.0  # the length of a stretch that is judged on its own
SKIP_S = 600.0  # the first 10 minutes are not judged
MIN_WORDS = 50  # a stretch with fewer words says too little
DEFAULT_BELOW = 0.4  # the certainty under which a word counts as unclear (as marking)
COLUMN = "audio_quality"  # a number column in the Baserow media table


def row_values(client: Any, score: int | None) -> dict[str, Any]:
    """The score as a media row value; empty without a score, or while the table has no such
    column (the portal cannot add columns)."""
    if score is None:
        return {}
    column = client.fields(client.media_table).get(COLUMN)
    if column is None:
        return {}
    return {COLUMN: str(score) if column.type == "text" else score}


@dataclass(frozen=True)
class Quality:
    score: int  # 0 to 100
    unclear_share: float  # 0 to 1, over all words
    poor_stretches: int  # stretches (after the first 10 minutes) over the limit
    poor: bool
    words: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def label(self) -> str:
        return f"{self.score}/100 ({self.unclear_share * 100:.1f}% unclear)"


def assess(transcript: Transcript, settings: Settings) -> Quality | None:
    """The quality of the speech in a transcript, or None when its words carry no certainty
    (a transcript made before [unclear] marking, or with it off, or by a model that gives none)."""
    below = settings.transcribe_unclear_below or DEFAULT_BELOW
    limit = settings.poor_audio_unclear_percent / 100
    total = unclear = 0
    certainty = 0.0
    known = 0
    stretches: dict[int, list[int]] = {}  # index -> [words, unclear words]
    for seg in transcript.segments:
        words = seg.words or []
        if not any(w.get("p") is not None for w in words):
            continue
        hide = guessed(words, below)
        bucket = stretches.setdefault(int(seg.start // STRETCH_S), [0, 0])
        for word, hidden in zip(words, hide, strict=True):
            total += 1
            bucket[0] += 1
            if hidden:
                unclear += 1
                bucket[1] += 1
            if word.get("p") is not None:
                certainty += word["p"]
                known += 1
    if not total or not known:
        return None
    poor_stretches = sum(
        1
        for index, (n, bad) in stretches.items()
        if index * STRETCH_S >= SKIP_S and n >= MIN_WORDS and bad / n > limit
    )
    return Quality(
        score=round(100 * certainty / known),
        unclear_share=round(unclear / total, 4),
        poor_stretches=poor_stretches,
        poor=poor_stretches >= max(1, settings.poor_audio_stretches),
        words=total,
    )
