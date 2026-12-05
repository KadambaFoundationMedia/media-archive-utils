"""Who speaks when: score the speech of a recording against the speaker's voice.

Windows of 1.5 s every 0.5 s over the seconds with speech (voice-activity model) get a
similarity to the speaker profile. The windows become passages: speaker, audience (clearly
another voice) or unsure.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

from mam.helpers.speaker_profile.features import RATE
from mam.helpers.speaker_profile.model import Embedder

WINDOW_S = 1.5
HOP_S = 0.5
MIN_SPEECH = 0.35  # mean voice probability of the seconds under a window
SMOOTH_S = 0.5  # median over this far on both sides
JOIN_GAP_S = 1.5  # the same voice across a shorter silence is one passage
MIN_PASSAGE_S = 1.5
BRIDGE_S = 6.0  # an unsure stretch up to this long takes the voice around it
SPEAKER = "speaker"
AUDIENCE = "audience"
UNSURE = "unsure"


@dataclass
class Scored:
    centres: np.ndarray  # seconds
    vectors: np.ndarray  # one unit vector per window


@dataclass
class Passage:
    start: float
    end: float
    label: str
    score: float


def speech_windows(samples: np.ndarray, voice: Sequence[float | None]) -> list[float]:
    """Start times of the windows that hold speech."""
    out = []
    duration = len(samples) / RATE
    t = 0.0
    while t + WINDOW_S <= duration:
        part = [p or 0.0 for p in voice[int(t) : int(np.ceil(t + WINDOW_S))]]
        if part and float(np.mean(part)) >= MIN_SPEECH:
            out.append(round(t, 3))
        t += HOP_S
    return out


def embed_recording(
    embedder: Embedder,
    samples: np.ndarray,
    voice: Sequence[float | None],
    progress: Callable[[float], None] | None = None,
) -> Scored:
    starts = speech_windows(samples, voice)
    size = int(WINDOW_S * RATE)
    clips = [samples[int(t * RATE) : int(t * RATE) + size] for t in starts]
    vectors = embedder.embed(clips, progress) if clips else np.zeros((0, 1), dtype=np.float32)
    return Scored(np.array([t + WINDOW_S / 2 for t in starts]), vectors)


def label_of(score: float, speaker: float, audience: float) -> str:
    if score >= speaker:
        return SPEAKER
    return AUDIENCE if score <= audience else UNSURE


def smooth(centres: np.ndarray, scores: np.ndarray) -> np.ndarray:
    return np.array([np.median(scores[np.abs(centres - t) <= SMOOTH_S + 1e-6]) for t in centres])


def _runs(centres: np.ndarray, scores: np.ndarray, speaker: float, audience: float) -> list[list]:
    """[start, end, label, scores]: neighbouring windows with the same label."""
    out: list[list] = []
    for t, score in zip(centres, scores, strict=True):
        label = label_of(float(score), speaker, audience)
        start, end = float(t) - HOP_S / 2, float(t) + HOP_S / 2
        if out and start - out[-1][1] <= JOIN_GAP_S and out[-1][2] == label:
            out[-1][1] = end
            out[-1][3].append(float(score))
        else:
            if out and start < out[-1][1]:
                start = out[-1][1]
            out.append([start, end, label, [float(score)]])
    return out


def passages(scored: Scored, profile: np.ndarray, speaker: float, audience: float) -> list[Passage]:
    if not len(scored.centres):
        return []
    scores = smooth(scored.centres, scored.vectors @ profile)
    runs = _runs(scored.centres, scores, speaker, audience)
    # a blip too short to judge joins the neighbour it touches (the longer one)
    while True:
        short = [
            (r[1] - r[0], i)
            for i, r in enumerate(runs)
            if r[1] - r[0] < MIN_PASSAGE_S
            and any(
                0 <= j < len(runs) and abs(_gap(runs, i, j)) <= JOIN_GAP_S for j in (i - 1, i + 1)
            )
        ]
        if not short:
            break
        _, i = min(short)
        near = [
            j for j in (i - 1, i + 1) if 0 <= j < len(runs) and abs(_gap(runs, i, j)) <= JOIN_GAP_S
        ]
        j = max(near, key=lambda k: runs[k][1] - runs[k][0])
        keep, gone = runs[j], runs.pop(i)
        keep[0], keep[1] = min(keep[0], gone[0]), max(keep[1], gone[1])
        _merge_equal(runs)
    _bridge(runs, speaker, audience)
    return [
        Passage(round(a, 3), round(b, 3), label, round(float(np.median(values)), 3))
        for a, b, label, values in runs
    ]


def _bridge(runs: list[list], speaker: float, audience: float) -> None:
    """Short unsure stretches are mostly a window with two voices, or a weak moment of one:
    with the same clear voice on both sides they are that voice; with a clear voice on one side
    only (silence on the other) when their own score leans the same way. Between the speaker and
    someone else they stay unsure."""
    middle = (speaker + audience) / 2
    changed = True
    while changed:
        changed = False
        for i, run in enumerate(runs):
            if run[2] != UNSURE or run[1] - run[0] > BRIDGE_S:
                continue
            near = [
                runs[j][2]
                for j in (i - 1, i + 1)
                if 0 <= j < len(runs) and _gap(runs, i, j) <= JOIN_GAP_S and runs[j][2] != UNSURE
            ]
            score = float(np.median(run[3]))
            between = len(near) == 2 and near[0] == near[1]
            leaning = len(near) == 1 and (near[0] == SPEAKER) == (score >= middle)
            if between or leaning:
                run[2], changed = near[0], True
        _merge_equal(runs)


def _gap(runs: list[list], i: int, j: int) -> float:
    return runs[i][0] - runs[j][1] if j < i else runs[j][0] - runs[i][1]


def _merge_equal(runs: list[list]) -> None:
    i = 1
    while i < len(runs):
        a, b = runs[i - 1], runs[i]
        if a[2] == b[2] and b[0] - a[1] <= JOIN_GAP_S:
            a[1] = b[1]
            a[3].extend(b[3])
            runs.pop(i)
        else:
            i += 1
