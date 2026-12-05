"""The audience analysis of one class: who speaks when, and the gain plan that follows."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from sqlalchemy.orm import Session

from mam.config import Settings
from mam.errors import JobCancelled, MamError
from mam.helpers.audio_optimizer.blocks import read_blocks
from mam.helpers.audio_optimizer.intervals import decode_mono
from mam.helpers.progress import report
from mam.helpers.speaker_profile import passages as who
from mam.helpers.speaker_profile import profile as voices
from mam.helpers.speaker_profile.features import RATE
from mam.helpers.speaker_profile.model import Embedder, load_embedder
from mam.helpers.transcriber import Segment
from mam.tools.class_trimmer.audience import AudiencePlan, plan_gain
from mam.tools.class_trimmer.sections import Section
from mam.tools.kirtan_splitter.features import profile_from_samples

log = logging.getLogger(__name__)

STEP = "Identifying the speakers"
# before these the class has not started: the audience repeats the verse and the synonyms
BEFORE_CLASS = ("oblations", "purport", "translation", "synonyms")


def class_areas(sections: Sequence[Section], duration: float) -> list[tuple[float, float]]:
    """The kept parts of the class itself: after the oblations (or the last of the opening
    parts that was found). Without any of them, everything that is kept."""
    start = 0.0
    for label in BEFORE_CLASS:
        found = [s for s in sections if s.label == label]
        if found:
            start = max(s.end for s in found)
            break
    out = []
    for s in sorted(sections, key=lambda x: x.start):
        low = max(s.start, start)
        if s.keep and min(s.end, duration) - low > 0:
            out.append((low, min(s.end, duration)))
    return out or [(0.0, duration)]


def _cached(
    embedder: Embedder,
    audio: Path,
    sha: str,
    settings: Settings,
    span: tuple[float, float],
) -> who.Scored:
    """The voice vectors of the recording, kept in the work folder: a dry run and a run listen
    once."""
    path = settings.work_dir / "class-trimmer" / "speakers" / f"{sha}-{embedder.name}.npz"
    if path.exists():
        stored = np.load(path)
        return who.Scored(stored["centres"], stored["vectors"])
    low, high = span

    def at(share: float) -> None:
        report(STEP, low + (high - low) * share)

    at(0.0)
    samples = decode_mono(audio, RATE)
    at(0.05)
    voice = profile_from_samples(samples)  # the voice-activity model: where is speech
    at(0.25)
    scored = who.embed_recording(embedder, samples, voice, lambda done: at(0.25 + 0.75 * done))
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.stem}.part.npz")
    np.savez(part, centres=scored.centres, vectors=scored.vectors)
    part.replace(path)
    return scored


def analyse_audience(
    session: Session,
    audio: Path,
    sha: str,
    segments: Sequence[Segment],
    sections: Sequence[Section],
    duration: float,
    settings: Settings,
    span: tuple[float, float] = (0.0, 1.0),
) -> AudiencePlan:
    """The gain plan of a class. A problem never stops the trim: it is said in the reasons."""
    if not settings.class_audience_gain:
        return AudiencePlan(reasons=["Raising the audience is off (Settings, Class trimmer)."])
    low, high = span

    def at(share: float) -> float:
        return low + (high - low) * share

    try:
        report(STEP, low)
        embedder = load_embedder(
            settings, lambda done: report("Downloading the speaker model", low)
        )
        stored = voices.stored_vector(session, embedder.name)
        session.commit()  # listening takes a while; do not hold the database
        scored = _cached(embedder, audio, sha, settings, (at(0.0), at(0.85)))
        areas = class_areas(sections, duration)
        speaker = settings.class_speaker_similarity
        learned = voices.class_profile(scored, areas[0][0], stored, speaker)
        if len(learned.vector) < 2:
            return AudiencePlan(reasons=[learned.problem or "No speech was found."])
        found = who.passages(scored, learned.vector, speaker, settings.class_audience_similarity)
        report("Measuring the passages", at(0.88))
        plan = plan_gain(found, read_blocks(audio), segments, areas)
    except JobCancelled:
        raise
    except (MamError, OSError, RuntimeError, ValueError) as exc:
        log.warning("The speakers of %s could not be told apart: %s", audio.name, exc)
        return AudiencePlan(reasons=[f"No audience gain: {exc}"])
    plan.profile = {
        "model": embedder.name,
        "vector": [round(float(x), 6) for x in learned.vector],
        "windows": learned.windows,
        "agreement": None if learned.agreement is None else round(learned.agreement, 3),
        "trusted": learned.problem is None and learned.windows > 0,
    }
    if learned.problem:  # not sure whose voice this is: nothing is raised on its own
        plan.reasons.append(learned.problem + " Every passage is off until you decide.")
        for turn in plan.turns:
            turn.applied = False
    return plan
