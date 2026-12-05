"""Audience speech and the gain it needs (helpers/audio-optimizer/SPECS.md).

Who speaks is decided by the voice (mam/helpers/speaker_profile), not by the words: a class
often turns into a discussion without questions or pauses. The level of every passage is
measured in LUFS on the real file:

- audience passages more than 2 LU below the speaker are raised to the speaker's level;
- a passage that needs more than 12 dB, and every unsure passage, is listed with its gain
  switched off until a person decides;
- the speaker's own passages are never raised, however quiet.

The transcript only gives each passage its text on the review page.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from mam.helpers.audio_optimizer.blocks import Blocks
from mam.helpers.audio_optimizer.intervals import Interval
from mam.helpers.audio_optimizer.loudness import TARGET_TP
from mam.helpers.speaker_profile.passages import AUDIENCE, SPEAKER, UNSURE, Passage
from mam.helpers.transcriber import Segment

TOLERANCE_LU = 2.0  # the editing standard: audience speech within this of the speaker
MAX_GAIN_DB = 12.0  # above this a person decides
EDIT_MAX_DB = 20.0  # the most a person can ask for
RAMP_S = 0.15
EDGE_SEARCH_S = 0.25  # a passage edge moves to the quietest moment this close
LOCAL_S = 600.0  # the speaker's level is taken from this far around a passage
MIN_REFERENCE_S = 30.0
MIN_PASSAGE_S = 0.8
MIN_INTERVAL_S = 0.3
SPLIT_S = 6.0  # a longer passage of another voice is looked at in pieces
PIECE_S = 2.5
PAUSE_BELOW_LU = 12.0  # a pause: this far under the passage's own level
SAME_LEVEL_LU = 3.0  # neighbouring pieces this close get one gain
CEILING_DB = TARGET_TP - 0.5  # raised speech is limited under this
CALL = re.compile(r"\b(ki jaya|haribol|hare krishna|jaya)\b", re.I)


@dataclass
class Turn:
    """One passage on the class's timeline before any trim."""

    start: float
    end: float
    level: float | None  # LUFS
    gain_db: float
    text: str = ""
    applied: bool = True
    note: str = ""
    label: str = AUDIENCE
    score: float | None = None  # similarity to the speaker's voice
    speaker_level: float | None = None  # LUFS, the speaker around this passage
    peak: float | None = None  # dBFS of the real file
    after: float | None = None  # LUFS measured on the new file

    @property
    def below(self) -> float | None:
        if self.level is None or self.speaker_level is None:
            return None
        return round(self.speaker_level - self.level, 1)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Turn:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class AudiencePlan:
    cue_at: float | None = None  # only in results stored by the first version
    reference: float | None = None  # LUFS of the speaker over the whole class
    turns: list[Turn] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    profile: dict[str, Any] | None = None  # the class's voice, to learn from an approval

    @property
    def applied(self) -> list[Turn]:
        return [t for t in self.turns if t.applied and t.gain_db > 0]

    @property
    def undecided(self) -> list[Turn]:
        """Passages that would need gain but wait for a person."""
        return [t for t in self.turns if not t.applied and t.gain_db > 0]

    def intervals(self, turns: Sequence[Turn] | None = None) -> list[Interval]:
        return fit_intervals(
            [(t.start, t.end, t.gain_db) for t in (self.applied if turns is None else turns)]
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "cue_at": self.cue_at,
            "reference": self.reference,
            "turns": [{**asdict(t), "below": t.below} for t in self.turns],
            "reasons": self.reasons,
            "profile": self.profile,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AudiencePlan:
        return cls(
            d.get("cue_at"),
            d.get("reference"),
            [Turn.from_dict(t) for t in d.get("turns", [])],
            list(d.get("reasons", [])),
            d.get("profile"),
        )


def fit_intervals(raised: Sequence[tuple[float, float, float]]) -> list[Interval]:
    """Gain intervals whose ramps never overlap: neighbours share the space between them."""
    out: list[list[float]] = []
    for start, end, gain in sorted(raised):
        start = max(start, RAMP_S)
        if out:
            last = out[-1]
            if start - RAMP_S < last[1] + RAMP_S:
                if abs(gain - last[2]) < 0.25:
                    last[1] = max(last[1], end)
                    continue
                middle = (last[1] + start) / 2
                last[1], start = middle - RAMP_S - 0.001, middle + RAMP_S + 0.001
        out.append([start, end, gain])
    return [
        Interval(round(a, 3), round(b, 3), g, RAMP_S) for a, b, g in out if b - a >= MIN_INTERVAL_S
    ]


def _clip(passages: Sequence[Passage], areas: Sequence[tuple[float, float]]) -> list[Passage]:
    out = []
    for p in passages:
        for low, high in areas:
            start, end = max(p.start, low), min(p.end, high)
            if end - start >= MIN_PASSAGE_S:
                out.append(Passage(start, end, p.label, p.score))
    return out


def _words(segments: Sequence[Segment], start: float, end: float) -> str:
    inside = [
        s.text.strip()
        for s in segments
        if min(s.end, end) - max(s.start, start) > min(0.5, (s.end - s.start) / 2)
    ]
    return " ".join(inside)[:200]


def level_pieces(blocks: Blocks, start: float, end: float) -> list[tuple[float, float]]:
    """A long passage of another voice often holds several people, near and far from the
    microphone, so one gain would leave the quiet parts quiet. It is cut at its pauses where
    the level changes; the gain only ever changes in a pause."""
    level = blocks.loudness((start, end))
    if end - start <= SPLIT_S or level is None:
        return [(start, end)]
    pieces, a = [], start
    for cut in blocks.pauses(start, end, level - PAUSE_BELOW_LU):
        if cut - a >= PIECE_S and end - cut >= PIECE_S:
            pieces.append((a, cut))
            a = cut
    pieces.append((a, end))
    while len(pieces) > 1:  # join the two neighbours that are most alike, while they are
        levels = [blocks.loudness(p) for p in pieces]
        differences = [
            0.0 if x is None or y is None else abs(x - y)
            for x, y in zip(levels, levels[1:], strict=False)
        ]
        i = min(range(len(differences)), key=differences.__getitem__)
        if differences[i] > SAME_LEVEL_LU:
            break
        pieces[i : i + 2] = [(pieces[i][0], pieces[i + 1][1])]
    return pieces


def _turn(
    blocks: Blocks,
    segments: Sequence[Segment],
    p: Passage,
    start: float,
    end: float,
    speaker_level: float,
) -> Turn | None:
    level = blocks.loudness((start, end))
    if level is None:
        return None
    deficit = speaker_level - level
    gain = round(deficit * 2) / 2 if deficit > TOLERANCE_LU else 0.0
    turn = Turn(
        round(start, 3),
        round(end, 3),
        round(level, 1),
        0.0 if p.label == SPEAKER else gain,
        _words(segments, start, end),
        applied=False,
        label=p.label,
        score=p.score,
        speaker_level=round(speaker_level, 1),
        peak=round(blocks.peak_db(start, end), 1),
    )
    if p.label == SPEAKER:
        turn.note = "the speaker: not raised"
    elif not gain:
        turn.note = "already within 2 LU of the speaker"
    elif p.label == UNSURE:
        turn.gain_db = min(gain, MAX_GAIN_DB)
        turn.note = "unsure who speaks: off until you decide"
    elif gain > MAX_GAIN_DB:
        turn.note = f"needs {gain:.1f} dB, more than {MAX_GAIN_DB:.0f}: you decide"
        turn.gain_db = MAX_GAIN_DB
    elif len(turn.text.split()) <= 6 and CALL.search(turn.text):
        turn.note = "a call or chanting: off until you decide"
    else:
        turn.applied = True
    return turn


def plan_gain(
    passages: Sequence[Passage],
    blocks: Blocks,
    segments: Sequence[Segment],
    areas: Sequence[tuple[float, float]],
) -> AudiencePlan:
    """The passages within `areas` (the kept parts of the class) with their levels and gain."""
    plan = AudiencePlan()
    inside = _clip(passages, areas)
    speaker = [(p.start, p.end) for p in inside if p.label == SPEAKER]
    if sum(b - a for a, b in speaker) < MIN_REFERENCE_S:
        plan.reasons.append("Too little of the speaker to measure the level: no audience gain.")
        return plan
    overall = blocks.loudness(*speaker)
    if overall is None:
        plan.reasons.append("The speaker's level could not be measured: no audience gain.")
        return plan
    plan.reference = round(overall, 1)
    for p in inside:
        near = [(a, b) for a, b in speaker if b > p.start - LOCAL_S and a < p.end + LOCAL_S]
        local = overall
        if sum(b - a for a, b in near) >= MIN_REFERENCE_S:
            local = blocks.loudness(*near) or overall
        if p.label == SPEAKER:
            pieces = [(p.start, p.end)]
        else:
            start = blocks.quietest(p.start, EDGE_SEARCH_S)
            end = blocks.quietest(p.end, EDGE_SEARCH_S)
            if end - start < MIN_PASSAGE_S:
                start, end = p.start, p.end
            pieces = level_pieces(blocks, start, end)
        for start, end in pieces:
            turn = _turn(blocks, segments, p, start, end, local)
            if turn is not None:
                plan.turns.append(turn)
    return plan


def apply_choices(plan: AudiencePlan, choices: dict[int, tuple[bool, float]]) -> bool:
    """A person's on/off and gain per passage (by position). True when anything changed."""
    changed = False
    for index, (on, gain) in choices.items():
        turn = plan.turns[index]
        on = on and gain > 0
        if on != (turn.applied and turn.gain_db > 0) or abs(gain - turn.gain_db) > 0.01:
            changed = True
            turn.note = "set by you" if on else "switched off by you"
        turn.applied, turn.gain_db = on, gain
    return changed


__all__ = [
    "AUDIENCE",
    "CEILING_DB",
    "EDIT_MAX_DB",
    "MAX_GAIN_DB",
    "RAMP_S",
    "SPEAKER",
    "UNSURE",
    "AudiencePlan",
    "Turn",
    "apply_choices",
    "fit_intervals",
    "plan_gain",
]
