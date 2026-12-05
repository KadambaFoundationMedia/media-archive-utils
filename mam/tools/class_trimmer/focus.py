"""Where to listen again: only around the places where a cut is decided.

The transcript of the whole recording places the parts roughly (decided 2026-12-01). The
second listening then covers a short stretch around each expected boundary; a part the
transcript cannot place gets a wider stretch, and when the sections still cannot be found the
whole opening is listened to, as before.
"""

from __future__ import annotations

from mam.helpers.transcriber import Segment
from mam.helpers.vedabase import Verse
from mam.tools.class_trimmer import anchors
from mam.tools.class_trimmer.listen import END_S, Heard, cover
from mam.tools.class_trimmer.sections import Detection

MARGIN_S = 30.0  # around an expected boundary
BEFORE_ANNOUNCE_S = 90.0  # the opening mantra and the talk before the announcement
AFTER_ANNOUNCE_S = 150.0  # the speaker's chanting and the return of its first line
BEFORE_OBLATIONS_S = anchors.OBLATION_LOOKBACK_S + 15.0
AFTER_OBLATIONS_S = 45.0  # the class is spoken again
UNPLACED_PURPORT_S = 180.0
UNPLACED_OBLATIONS_S = 8 * 60.0
OBLATIONS_WITHIN_S = 7 * 60.0  # they follow the purport this soon
LATE_OBLATIONS_S = 10 * 60.0  # after the translation: probably not them
BEFORE_CLOSING_S = 40.0
JOIN_S = 20.0  # stretches closer than this become one


def wanted(
    segments: list[Segment],
    duration: float,
    *,
    verses: list[Verse] | None,
    announce_at: float | None,
) -> list[tuple[float, float]] | None:
    """The stretches to listen to, or None to listen to everything (no verse, or the
    transcript places neither the announcement nor the translation)."""
    segments = [s for s in segments if s.text.strip() and s.end > s.start]
    if not verses or not segments:
        return None
    text = anchors.Text(anchors.from_segments(segments))
    announced = anchors.announcement(segments, text, announce_at)
    if announced is None:
        return None
    ann_start, ann_end = announced
    limit = ann_end + anchors.SEARCH_S
    placed = None
    for verse in verses:
        translation = anchors.find_translation([text], verse, ann_end, limit)
        if translation is None:
            continue
        chants = anchors.find_chants([text, text], [verse], ann_end - 1.0, translation)
        restart = chants[0].restart if chants else None
        synonyms = anchors.find_synonyms(text, verse, (restart or ann_end) + 2.0, translation)
        option = (verse, translation, restart, synonyms)
        placed = placed or option
        if synonyms is not None:
            placed = option
            break
    if placed is None:
        return None
    verse, translation, restart, synonyms = placed

    mantra = anchors.mantra(text, ann_start, BEFORE_ANNOUNCE_S * 2)
    first = ann_start - BEFORE_ANNOUNCE_S
    if mantra:
        first = min(first, mantra[0] - MARGIN_S)
    last = ann_end + AFTER_ANNOUNCE_S
    if restart is not None:
        last = max(last, restart + MARGIN_S)
    out = [(first, last)]
    if synonyms is None:  # anywhere between the verse and the translation
        out.append((ann_end, translation))
    else:
        at = text.words[synonyms].start
        out.append((at - MARGIN_S, at + MARGIN_S))
    out.append((translation - MARGIN_S, translation + MARGIN_S))
    purport = anchors.find_purport([text], verse, translation)
    if purport is None:
        out.append((translation, translation + UNPLACED_PURPORT_S))
    else:
        out.append((purport - MARGIN_S, purport + MARGIN_S))
    oblations = anchors.find_oblations(text, translation)
    base = purport or translation
    if oblations is None or oblations[0] - base > OBLATIONS_WITHIN_S:
        # not placed: prayers heard much later are not the ones before the class
        out.append((base, base + UNPLACED_OBLATIONS_S))
    else:
        out.append((oblations[0] - BEFORE_OBLATIONS_S, oblations[1] + AFTER_OBLATIONS_S))
    closing = anchors.closing(segments, text, duration)
    if closing is None:
        out.append((duration - END_S, duration))
    else:
        out.append((closing - BEFORE_CLOSING_S, duration))
    return _joined(out, duration)


def _joined(spans: list[tuple[float, float]], duration: float) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted((max(0.0, a), min(duration, b)) for a, b in spans):
        if b <= a:
            continue
        if out and a - out[-1][1] < JOIN_S:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def incomplete(detection: Detection) -> bool:
    """A part of the opening is missing: it may lie outside what was listened to."""
    found = detection.found
    parts = ("book-verse-intro", "sanskrit-verse", "translation", "oblations")
    repeated = any(s.label == "sanskrit-verse-repeated" for s in detection.sections)
    start = {s.label: s.start for s in detection.sections}
    late = (
        "oblations" in start
        and "translation" in start
        and start["oblations"] - start["translation"] > LATE_OBLATIONS_S
    )
    return (
        late
        or not all(found.get(p) for p in parts)
        or (repeated and not found.get("synonyms"))
        or any(r.startswith("No repetition") for r in detection.reasons)
    )


def restrict(heard: list[Heard], spans: list[tuple[float, float]] | None) -> list[Heard]:
    """What `heard` would have been had only `spans` been listened to."""
    if spans is None:
        return heard
    out = []
    for h in heard:
        lo, hi = h.window
        inside = [(max(a, lo), min(b, hi)) for a, b in spans if b > lo and a < hi]
        for window, chosen in cover([(p.start, p.end) for p in h.pieces], inside):
            pieces = [p for p in h.pieces if (p.start, p.end) in chosen]
            out.append(Heard(window, pieces))
    return out
