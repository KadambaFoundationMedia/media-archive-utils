"""The speaker's voice profile.

Every class gets a profile from its own talk, because the microphone and the room change a voice
more than the years do. The stored KKS profile (local DB, `voice_profile`) is the starting point
and the check: it grows with every class a person approves.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.helpers.local_db import models as m
from mam.helpers.speaker_profile.passages import WINDOW_S, Scored

NAME = "KKS"
OPENING_S = 1200.0  # the speaker's own talk is looked for in this much of the class
MIN_WINDOWS = 60  # about 30 s of speech
KEEP_SHARE = 0.8  # the windows furthest from the rest are left out
MIN_AGREEMENT = 0.45  # a class profile this close to the stored one is the same person
MAX_SOURCES = 50


@dataclass
class ClassProfile:
    vector: np.ndarray
    windows: int
    agreement: float | None  # with the stored profile; None when there is none
    problem: str | None = None


def unit(v: np.ndarray) -> np.ndarray:
    return v / max(float(np.linalg.norm(v)), 1e-9)


def centre(vectors: np.ndarray, rounds: int = 3) -> np.ndarray:
    """The middle of the dominant voice: the mean, again without the windows furthest from it."""
    c = unit(vectors.mean(axis=0))
    for _ in range(rounds):
        scores = vectors @ c
        c = unit(vectors[scores >= np.quantile(scores, 1 - KEEP_SHARE)].mean(axis=0))
    return c


def class_profile(
    scored: Scored, start: float, stored: np.ndarray | None, speaker: float
) -> ClassProfile:
    """The speaker's voice in this class, from the talk after `start` (where the class begins).

    With a stored profile only the windows that already sound like it take part, so a
    translator or a long audience talk at the beginning cannot become "the speaker".
    """
    inside = (scored.centres >= start + WINDOW_S / 2) & (scored.centres <= start + OPENING_S)
    vectors = scored.vectors[inside]
    if len(vectors) < MIN_WINDOWS:
        vectors = scored.vectors[scored.centres >= start]
    if stored is not None and len(vectors):
        like = vectors[vectors @ stored >= speaker - 0.1]
        if len(like) >= MIN_WINDOWS:
            vectors = like
    if len(vectors) < MIN_WINDOWS:
        if stored is not None:
            return ClassProfile(stored, 0, None)
        return ClassProfile(
            np.zeros(1), len(vectors), None, "Too little speech to learn the speaker's voice."
        )
    vector = centre(vectors)
    agreement = None if stored is None else float(vector @ stored)
    problem = None
    if agreement is not None and agreement < MIN_AGREEMENT:
        problem = (
            "The main voice at the start of this class does not match the stored speaker "
            f"profile (similarity {agreement:.2f})."
        )
    return ClassProfile(vector, len(vectors), agreement, problem)


def active(session: Session, model: str) -> m.VoiceProfile | None:
    return session.scalar(
        select(m.VoiceProfile)
        .where(
            m.VoiceProfile.name == NAME,
            m.VoiceProfile.model == model,
            m.VoiceProfile.active.is_(True),
        )
        .order_by(m.VoiceProfile.id.desc())
    )


def stored_vector(session: Session, model: str) -> np.ndarray | None:
    row = active(session, model)
    return None if row is None else np.array(row.embedding, dtype=np.float32)


def add_source(
    session: Session, model: str, key: str, label: str, vector: np.ndarray, windows: int
) -> m.VoiceProfile:
    """Add (or replace) one recording's coverage and rebuild the stored profile from all of
    them. `key` identifies the recording, so approving it again does not count it twice."""
    row = active(session, model)
    sources = [s for s in (row.sources if row else []) if s["key"] != key]
    sources.append(
        {
            "key": key,
            "label": label,
            "windows": windows,
            "embedding": [round(float(x), 6) for x in vector],
        }
    )
    sources = sources[-MAX_SOURCES:]
    mean = unit(np.mean([s["embedding"] for s in sources], axis=0))
    if row is None:
        row = m.VoiceProfile(name=NAME, model=model, embedding=[], sources=[])
        session.add(row)
    row.embedding = [round(float(x), 6) for x in mean]
    row.sources = sources
    session.flush()
    return row
