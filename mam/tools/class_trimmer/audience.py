"""Find audience questions and the gain they need (helpers/audio-optimizer/SPECS.md).

Evidence, all of it required for a turn to get gain:
- question time was announced by the speaker ("Any questions?", "Ok, questions") in the
  transcript, and the turn comes after it;
- the turn follows a pause and is a question (a question mark or question words in the
  transcript) or is followed, after a pause, by the main speaker at his own level (the answer);
- measured on active speech only, the turn is at least 3 dB below the main speaker's typical
  level before the questions, so low volume alone never triggers gain;
- chanting and collective responses ("ki jaya", "haribol", Hare Krishna) are never turns.

A turn with a doubtful boundary, a required gain above 12 dB, or a peak that would pass the
true-peak ceiling is not given gain: it is listed so the reviewer sees it. There is no speaker
diarization yet, so the speaker change is judged by the level step and the pause.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from mam.helpers.audio_optimizer.intervals import (
    Interval,
    active_level,
    peak_db,
    window_levels,
)
from mam.helpers.audio_optimizer.loudness import TARGET_TP
from mam.helpers.transcriber import Segment

MIN_GAIN_DB = 3.0  # quieter than this below the speaker's level gets gain
MAX_GAIN_DB = 12.0  # above this a person decides
MIN_PAUSE_S = 0.8  # before a turn
TURN_GAP_S = 1.0  # segments closer than this are one utterance
MIN_TURN_S = 2.0
RAMP_S = 0.15
PAD_S = 0.3
PEAK_CEILING_DB = TARGET_TP - 1.0  # sample peaks, with room for the true peak and the encoder
MIN_REFERENCE_SEGMENTS = 8

CUE = re.compile(r"\b(any|more|other)?\s*questions?\b", re.I)
QUESTION = re.compile(
    r"\?|^\s*(maharaj|maharaja|prabhu|mataji|my question|i have a question|can you|could you|"
    r"how|why|what|when|where|who|is it|does|do you|if)\b",
    re.I,
)
RESPONSE = re.compile(r"\b(ki jaya|haribol|hare krishna|jaya|gaura|nitai|srila)\b", re.I)


@dataclass
class Turn:
    start: float
    end: float
    level: float
    gain_db: float
    text: str
    applied: bool = True
    note: str = ""


@dataclass
class AudiencePlan:
    cue_at: float | None = None
    reference: float | None = None
    turns: list[Turn] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def applied(self) -> list[Turn]:
        return [t for t in self.turns if t.applied]

    def intervals(self) -> list[Interval]:
        return [Interval(t.start, t.end, t.gain_db, RAMP_S) for t in self.applied]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cue_at": self.cue_at,
            "reference": self.reference,
            "turns": [asdict(t) for t in self.turns],
            "reasons": self.reasons,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AudiencePlan:
        return cls(
            d.get("cue_at"),
            d.get("reference"),
            [Turn(**t) for t in d.get("turns", [])],
            list(d.get("reasons", [])),
        )


def find_cue(segments: list[Segment], duration: float) -> float | None:
    """The speaker announcing question time: a short segment with 'questions' after the first
    third of the class (the first mention in the last two thirds that stands alone)."""
    for seg in segments:
        words = seg.text.split()
        if seg.start >= duration * 0.25 and len(words) <= 8 and CUE.search(seg.text):
            return seg.end
    return None


def utterances(segments: list[Segment], after: float) -> list[tuple[float, float, str]]:
    out: list[list[Any]] = []
    for seg in segments:
        if seg.start < after - 0.01:
            continue
        if out and seg.start - out[-1][1] < TURN_GAP_S:
            out[-1][1] = seg.end
            out[-1][2] += " " + seg.text.strip()
        else:
            out.append([seg.start, seg.end, seg.text.strip()])
    return [(a, b, t) for a, b, t in out]


def plan_gain(
    segments: list[Segment], samples: np.ndarray, duration: float, rate: int = 8000
) -> AudiencePlan:
    plan = AudiencePlan()
    cue = find_cue(segments, duration)
    if cue is None:
        plan.reasons.append("No question time was announced in the recording: no audience gain.")
        return plan
    plan.cue_at = cue
    levels = window_levels(samples, rate)
    before = [
        active_level(levels, s.start, s.end)
        for s in segments
        if s.end <= cue and s.end - s.start >= 3.0 and s.start >= cue - 20 * 60
    ]
    before = [lv for lv in before if lv is not None]
    if len(before) < MIN_REFERENCE_SEGMENTS:
        plan.reasons.append(
            "Too little speech before the questions to measure the speaker's level."
        )
        return plan
    plan.reference = round(float(np.median(before)), 1)
    utts = utterances(segments, cue)
    for i, (a, b, text) in enumerate(utts):
        if b - a < MIN_TURN_S or RESPONSE.search(text):
            continue
        level = active_level(levels, a, b)
        if level is None or plan.reference - level < MIN_GAIN_DB:
            continue
        pause_before = a - (utts[i - 1][1] if i else cue)
        if pause_before < MIN_PAUSE_S:
            continue
        answer = i + 1 < len(utts) and utts[i + 1][0] - b >= 0.5
        answer_level = active_level(levels, utts[i + 1][0], utts[i + 1][1]) if answer else None
        answered = answer_level is not None and abs(answer_level - plan.reference) <= MIN_GAIN_DB
        if not (QUESTION.search(text) or answered):
            continue
        gain = round((plan.reference - level) * 2) / 2
        turn = Turn(round(a, 3), round(b, 3), round(level, 1), gain, text[:160])
        gap_after = (utts[i + 1][0] - b) if i + 1 < len(utts) else duration - b
        pad_before, pad_after = min(PAD_S, pause_before / 2), min(PAD_S, gap_after / 2)
        turn.start, turn.end = round(a - pad_before, 3), round(b + pad_after, 3)
        if gain > MAX_GAIN_DB:
            turn.applied, turn.note = False, f"needs {gain:.1f} dB: a person decides"
        elif peak_db(samples, a, b, rate) + gain > PEAK_CEILING_DB:
            turn.applied, turn.note = False, "the gain would pass the true-peak ceiling"
        elif min(pause_before, gap_after) < 2 * RAMP_S:
            turn.applied, turn.note = False, "the pause next to it is too short for a smooth join"
        plan.turns.append(turn)
    return plan
