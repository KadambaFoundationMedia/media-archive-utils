"""Find the verse of a recording by what is said, when the speaker names no verse (decided
2026-12-05): the English translation read in the first minutes is compared with every verse in
the vedabase.io cache (`mam vedabase-corpus bg` fills it)."""

from __future__ import annotations

from dataclasses import dataclass

from mam.helpers.transcriber import Transcript
from mam.helpers.vedabase import Verse, VerseRef
from mam.tools.class_discoverer.announce import is_section_marker
from mam.tools.class_discoverer.match import CONFIRM_SHARE, N, ngrams, normalize_words

SEARCH_SECONDS = 900.0  # the translation is read in the first quarter of an hour
MARGIN = 0.10  # the best verse must beat the next one by this much
MIN_HITS = 8  # and this many must be heard (CC Adi 2.113 passed at 4 of 13 common phrases)
MIN_GRAMS = 6  # a translation with fewer distinctive three-word sequences is too short to tell
# The maha-mantra is chanted in every class, so a translation that quotes it (CC Antya 9.56)
# matched ordinary chanting at 56%; these words are left out of the comparison (2026-12-05).
MANTRA_WORDS = {"hare", "krishna", "krsna", "rama"}


def _words(text: str) -> list[str]:
    return [w for w in normalize_words(text) if w not in MANTRA_WORDS]


@dataclass
class Found:
    ref: VerseRef
    share: float
    start: float
    runner_up: float


def _heard(transcript: Transcript) -> tuple[set[tuple[str, ...]], list[tuple[float, set]]]:
    """The trigrams of the opening, stopping where the purport starts (a verse quoted in the
    purport is not the verse of the class)."""
    segs = []
    for seg in transcript.segments:
        if seg.start > SEARCH_SECONDS or is_section_marker(seg.text):
            break
        segs.append((seg.start, _words(seg.text)))
    heard: set[tuple[str, ...]] = set()
    per_segment: list[tuple[float, set]] = []
    for i, (start, words) in enumerate(segs):
        grams = ngrams(words)
        if i:  # a sentence is often cut between two segments
            grams |= ngrams(segs[i - 1][1][-(N - 1) :] + words[: N - 1])
        per_segment.append((start, grams))
        heard |= grams
    return heard, per_segment


def find_verse(
    transcript: Transcript,
    verses: list[tuple[VerseRef, Verse]],
    book: str | None = None,
    prefix: tuple[int, ...] = (),
) -> Found | None:
    """The verse whose translation is heard (at least CONFIRM_SHARE of it, and clearly more
    than any other verse), or None. `prefix` narrows the search to the verses that begin with
    these numbers (the canto, or canto and chapter, a filename names without a verse)."""
    heard, per_segment = _heard(transcript)
    if not heard:
        return None
    scored: list[tuple[float, VerseRef, set]] = []
    for ref, verse in verses:
        if book and ref.book != book:
            continue
        if prefix and tuple(ref.numbers[: len(prefix)]) != prefix:
            continue
        wanted = ngrams(_words(verse.translation))
        if len(wanted) < MIN_GRAMS:
            continue
        hit = wanted & heard
        scored.append((len(hit) / len(wanted), ref, hit))
    scored.sort(key=lambda s: s[0], reverse=True)
    if not scored or scored[0][0] < CONFIRM_SHARE or len(scored[0][2]) < MIN_HITS:
        return None
    share, ref, hit = scored[0]
    runner = scored[1][0] if len(scored) > 1 else 0.0
    if share - runner < MARGIN:
        return None
    start = next((t for t, grams in per_segment if grams & hit), 0.0)
    return Found(ref, share, start, runner)


# ------------------------------------------------------------------ by the chanting
GRAM = 5  # consonants per sequence in the first pass
CANDIDATES = 12  # verses the first pass hands to the careful comparison
FIRST_PASS_SHARE = 0.12
CHANT_MARGIN = 0.10
HINT_LIKENESS = 0.60  # a verse this well heard in the first pass says where to listen closely
CHANT_NO_BOOK = 0.85  # without a book to narrow the search the chanting must be heard this well


@dataclass
class Chanted:
    ref: VerseRef
    share: float
    start: float
    runner_up: float


def _grams(sounds: str) -> set[str]:
    return {sounds[i : i + GRAM] for i in range(len(sounds) - GRAM + 1)}


def _ranked(
    heard,
    verses: list[tuple[VerseRef, Verse]],
    book: str | None,
    prefix: tuple[int, ...],
    close: bool = True,
) -> list[tuple[float, VerseRef, float | None]]:
    """(likeness, verse, seconds) of the verses chanted best, best first. `close` adds the
    closer listening of the opening to the pause-cut listening of the whole recording."""
    from mam.tools.class_discoverer import chant
    from mam.tools.class_discoverer.match import skeleton

    # the pauses listening and the closer one over the opening, which hears more of the chanting
    streams = [s for s in heard.whole if s.times and s.times[0] <= SEARCH_SECONDS]
    if close:
        streams += [s for s in heard.verse if s.times]
    heard_grams: set[str] = set()
    for stream in streams:
        heard_grams |= _grams(stream.sounds)
    if not heard_grams:
        return []
    first: list[tuple[float, VerseRef, Verse]] = []
    for ref, verse in verses:
        if book and ref.book != book:
            continue
        if prefix and tuple(ref.numbers[: len(prefix)]) != prefix:
            continue
        sounds = skeleton(" ".join(chant.verse_lines(verse)))
        if len(sounds) < chant.MIN_VERSE_SOUNDS:
            continue
        grams = _grams(sounds)
        if grams:
            first.append((len(grams & heard_grams) / len(grams), ref, verse))
    first.sort(key=lambda f: f[0], reverse=True)
    scored = []
    for share, ref, verse in first[:CANDIDATES]:
        if share < FIRST_PASS_SHARE:
            break
        likeness, at = chant.chant_score(verse, streams)
        scored.append((likeness, ref, at))
    scored.sort(key=lambda s: s[0], reverse=True)
    return scored


def chant_hint(
    heard,
    verses: list[tuple[VerseRef, Verse]],
    book: str | None = None,
    prefix: tuple[int, ...] = (),
) -> float | None:
    """Where in the recording a verse is probably chanted (60% heard in the pause-cut listening
    alone), so the closer listening can be done there (decided 2026-12-05: SB 1.19.31 is chanted
    at 12 minutes, SB 3.6.6 at 2:30, after the 200 s that are listened to closely at first)."""
    scored = _ranked(heard, verses, book, prefix, close=False)
    if scored and scored[0][0] >= HINT_LIKENESS and scored[0][2] is not None:
        return scored[0][2]
    return None


def find_verse_by_chant(
    heard,
    verses: list[tuple[VerseRef, Verse]],
    book: str | None = None,
    prefix: tuple[int, ...] = (),
) -> Chanted | None:
    """The verse whose Sanskrit is chanted in the first quarter of an hour (decided 2026-12-05,
    Edwin: find the verse in the Sanskrit as well as the translation). A first pass counts the
    consonant sequences every verse shares with what the Sanskrit model heard; the best few are
    then compared line by line (`chant.chant_score`). The best verse must be confirmed by its
    chanting and clearly beat the next one."""
    from mam.tools.class_discoverer import chant

    scored = _ranked(heard, verses, book, prefix)
    least = chant.CHANT_CONFIRM if book else max(chant.CHANT_CONFIRM, CHANT_NO_BOOK)
    if not scored or scored[0][0] < least or scored[0][2] is None:
        return None
    likeness, ref, at = scored[0]
    runner = scored[1][0] if len(scored) > 1 else 0.0
    if likeness - runner < CHANT_MARGIN:
        return None
    return Chanted(ref, likeness, at, runner)
