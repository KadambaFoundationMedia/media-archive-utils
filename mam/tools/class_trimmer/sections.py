"""Find the sections of a class from its transcript (no side effects, no audio).

The sections follow docs/references/editing-standard.md. They are found from what the speaker
says: the announcement of the verse (already found by the class discoverer), the chanting of the
Sanskrit (compared with the verse on vedabase.io, consonants only, like the class discoverer),
the English translation, and the opening and closing mantras. Each boundary is a time in
seconds in the recording; the tool later moves it into a silence.

Decided with Edwin 2026-11-30 (see SPEC.md section 4, Class-trimmer): the first chanting of the
verse is kept, its repetitions are trimmed; a recording without a verse only loses its leading
and trailing ambience and the opening mantra.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from mam.helpers.transcriber import Segment
from mam.helpers.vedabase import Verse
from mam.tools.class_discoverer.match import N, ngrams, normalize_words, skeleton
from mam.tools.class_trimmer import phrases

PAD = 0.5  # seconds kept around speech, so no word is clipped by the transcript's timing
TAIL = 2.0  # room kept after the last word of a recording without a verse
MIN_TRIM = 3.0  # shorter stretches of ambience are left alone
MIN_REPEAT = 10.0  # shorter repetitions of the verse are left alone
CHANT_SHARE = 0.40  # share of a segment's consonant trigrams that are in the verse
TRANSLATION_SHARE = 0.50  # share of a segment's word trigrams that are in the translation
FIRST_PASS_COVERAGE = 0.60  # how much of the verse the first chanting must cover
MAX_TRIMMED_SHARE = 0.40  # more than this goes to review
MAX_SEARCH_S = 30 * 60  # the sections of the opening are found in this much after the verse
GAP_S = 4.0  # segments further apart than this are not one run

KEEP_LABELS = {
    "book-verse-intro": "Book and verse introduction",
    "sanskrit-verse-speaker": "Sanskrit verse by the speaker",
    "synonyms": "Synonyms",
    "translation": "English translation",
    "purport": "Purport",
    "class-and-questions": "Class and questions",
    "purport-and-class": "Purport and class",
    "recording": "Recording",
}
TRIM_LABELS = {
    "ambience": "Background ambience",
    "intro-mantra": "Opening mantra",
    "sanskrit-verse-repeated": "Sanskrit verse repeated",
    "oblations": "Oblations",
}
LABELS = {**KEEP_LABELS, **TRIM_LABELS}


@dataclass
class Section:
    start: float
    end: float
    label: str
    keep: bool

    @property
    def length(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "label": self.label,
            "keep": self.keep,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Section:
        return cls(float(d["start"]), float(d["end"]), d["label"], bool(d["keep"]))


@dataclass
class Detection:
    sections: list[Section]
    sure: bool
    reasons: list[str] = field(default_factory=list)
    found: dict[str, bool] = field(default_factory=dict)

    def keep_ranges(self) -> list[tuple[float, float]]:
        return keep_ranges(self.sections)

    def trimmed(self) -> float:
        return sum(s.length for s in self.sections if not s.keep)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sections": [s.to_dict() for s in self.sections],
            "sure": self.sure,
            "reasons": self.reasons,
            "found": self.found,
        }


def keep_ranges(sections: list[Section]) -> list[tuple[float, float]]:
    """The kept stretches in order, neighbours merged."""
    out: list[tuple[float, float]] = []
    for s in sorted(sections, key=lambda s: s.start):
        if not s.keep or s.length <= 0:
            continue
        if out and s.start - out[-1][1] < 0.001:
            out[-1] = (out[-1][0], s.end)
        else:
            out.append((s.start, s.end))
    return out


def validate(sections: list[Section], duration: float) -> list[str]:
    """Problems that stop a trim (used for what a person edits too)."""
    problems = []
    ordered = sorted(sections, key=lambda s: s.start)
    for s in ordered:
        if s.start < -0.001 or s.end > duration + 0.5:
            problems.append(f"A section lies outside the recording ({s.label})")
        if s.end <= s.start:
            problems.append(f"A section has no length ({s.label})")
    for a, b in zip(ordered, ordered[1:], strict=False):
        if b.start < a.end - 0.001:
            problems.append(f"Sections overlap ({a.label} and {b.label})")
    if not keep_ranges(sections):
        problems.append("Nothing is kept")
    return problems


# ------------------------------------------------------------------- helpers
def _gram_share(text_grams: set, wanted: set) -> float:
    return len(text_grams & wanted) / len(text_grams) if text_grams else 0.0


def chant_segments(
    segs: list[Segment], verses: list[Verse], wanted: set | None = None
) -> list[bool]:
    """Which segments sound like the verse being chanted (consonant trigrams, as Whisper hears
    Sanskrit by ear)."""
    wanted = wanted if wanted is not None else _chant_grams(verses)
    out = []
    for s in segs:
        sk = skeleton(s.text)
        out.append(len(sk) >= 6 and _gram_share(ngrams(list(sk)), wanted) >= CHANT_SHARE)
    return out


def _chant_grams(verses: list[Verse]) -> set:
    wanted: set = set()
    for v in verses:
        wanted |= ngrams(list(skeleton(v.transliteration)))
    return wanted


def translation_segments(segs: list[Segment], verses: list[Verse]) -> list[bool]:
    wanted: set = set()
    for v in verses:
        wanted |= ngrams(normalize_words(v.translation))
    out = []
    for s in segs:
        grams = ngrams(normalize_words(s.text))
        out.append(len(grams) >= 2 and _gram_share(grams, wanted) >= TRANSLATION_SHARE)
    return out


def _segment_at(segs: list[Segment], t: float) -> int | None:
    for i, s in enumerate(segs):
        if s.start - 1.0 <= t < s.end:
            return i
    later = [i for i, s in enumerate(segs) if s.start >= t]
    return later[0] if later else None


def _run_end(segs: list[Segment], flags: list[bool], first: int) -> int:
    """Index of the last segment of the run of flagged segments that starts at `first`
    (a single unflagged segment inside a run does not break it)."""
    last = first
    for i in range(first + 1, len(segs)):
        if segs[i].start - segs[last].end > GAP_S * 2:
            break
        if flags[i]:
            last = i
        elif not (
            i + 1 < len(segs) and flags[i + 1] and segs[i + 1].start - segs[last].end <= GAP_S * 2
        ):
            break
    return last


# ----------------------------------------------------------------- detection
def detect_sections(
    segs: list[Segment],
    duration: float,
    *,
    verses: list[Verse] | None,
    announce_at: float | None,
) -> Detection:
    """The sections of a class. `verses` are the verse pages (first and last verse of a range)
    and `announce_at` is when the speaker announced the verse (from the class discoverer)."""
    segs = [s for s in segs if s.text.strip() and s.end > s.start]
    if not segs:
        return Detection(
            [Section(0.0, duration, "recording", True)], False, ["The transcript has no speech."]
        )
    if verses and announce_at is not None:
        return _verse_class(segs, duration, verses, announce_at)
    result = _without_verse(segs, duration)
    if verses and announce_at is None:
        result.sure = False
        result.reasons.insert(
            0,
            "The speaker's announcement of the verse was not heard, so the sections of the "
            "verse cannot be found. Only the ambience and opening mantra are proposed.",
        )
    return result


def _without_verse(segs: list[Segment], duration: float) -> Detection:
    """Leading and trailing ambience and the opening mantra only (editing standard)."""
    sections: list[Section] = []
    found = {"intro-mantra": False}
    first, last = segs[0], segs[-1]
    start = 0.0
    if phrases.is_intro_mantra(first.text) or any(
        phrases.is_intro_mantra(s.text) for s in segs[:3] if s.start < 180
    ):
        flags = [phrases.is_intro_mantra(s.text) for s in segs]
        i = flags.index(True)
        j = _run_end(segs, flags, i)
        if segs[i].start < 180:
            found["intro-mantra"] = True
            lead_end = max(0.0, segs[i].start - PAD)
            if lead_end >= MIN_TRIM:
                sections.append(Section(0.0, lead_end, "ambience", False))
                start = lead_end
            end = min(segs[j].end + PAD, duration)
            sections.append(Section(start, end, "intro-mantra", False))
            start = end
    if not found["intro-mantra"]:
        lead_end = max(0.0, first.start - PAD)
        if lead_end >= MIN_TRIM:
            sections.append(Section(0.0, lead_end, "ambience", False))
            start = lead_end
    tail_start = min(duration, last.end + TAIL)
    body_end = duration
    trailing = None
    if duration - tail_start >= MIN_TRIM:
        trailing = Section(tail_start, duration, "ambience", False)
        body_end = tail_start
    sections.append(Section(start, body_end, "recording", True))
    if trailing:
        sections.append(trailing)
    reasons = ["No verse structure: only the ambience and the opening mantra are trimmed."]
    return Detection(sections, True, reasons, found)


def _verse_class(
    segs: list[Segment], duration: float, verses: list[Verse], announce_at: float
) -> Detection:
    found = {
        "book-verse-intro": False,
        "sanskrit-verse": False,
        "translation": False,
        "intro-mantra": False,
        "oblations": False,
    }
    reasons: list[str] = []
    ia = _segment_at(segs, announce_at)
    if ia is None:
        det = _without_verse(segs, duration)
        det.sure = False
        det.reasons.insert(0, "The verse announcement lies after the transcript.")
        return det
    # the announcement can run over a few short segments ("... chapter nine, / text thirty-one")
    ib = ia
    while (
        ib + 1 < len(segs)
        and segs[ib + 1].start - segs[ib].end <= 2.0
        and segs[ib + 1].end - segs[ib + 1].start <= 8.0
        and phrases.mentions_verse_numbers(segs[ib + 1].text)
    ):
        ib += 1
    ann_start, ann_end = segs[ia].start, segs[ib].end
    found["book-verse-intro"] = True

    chant = chant_segments(segs, verses)
    transl = translation_segments(segs, verses)
    limit = ann_end + MAX_SEARCH_S

    # the English translation: the first run of segments that read it after the announcement
    it = next((i for i in range(ib + 1, len(segs)) if transl[i] and segs[i].start < limit), None)
    # ... after the chanting that comes before it
    if it is not None:
        jt = _run_end(segs, transl, it)
        found["translation"] = True
        tr_start, tr_end = segs[it].start, segs[jt].end
        pre = range(ib + 1, it)
    else:
        jt = None
        tr_start = tr_end = None
        pre = range(ib + 1, min(len(segs), ib + 1 + 400))
        reasons.append("The English translation of the verse was not heard.")
    chant_idx = [i for i in pre if chant[i] and segs[i].start < limit]
    wanted = _chant_grams(verses)
    first_pass_end = repeats_end = chant_first = None
    if chant_idx:
        found["sanskrit-verse"] = True
        chant_first = segs[chant_idx[0]].start
        covered: set = set()
        for i in chant_idx:
            covered |= ngrams(list(skeleton(segs[i].text))) & wanted
            if first_pass_end is None and len(covered) / max(len(wanted), 1) >= FIRST_PASS_COVERAGE:
                first_pass_end = segs[i].end
        repeats_end = segs[chant_idx[-1]].end
        if first_pass_end is None:
            first_pass_end = repeats_end
    else:
        reasons.append("The chanting of the Sanskrit verse was not heard.")

    sections: list[Section] = []

    def add(start: float, end: float, label: str, keep: bool) -> None:
        start, end = max(start, sections[-1].end if sections else 0.0), min(end, duration)
        if end - start > 0.01:
            sections.append(Section(start, end, label, keep))

    # opening: ambience, then an opening mantra before the announcement
    first = segs[0]
    mantra_idx = [i for i in range(0, ia) if phrases.is_intro_mantra(segs[i].text)]
    if mantra_idx:
        found["intro-mantra"] = True
        m_start = max(0.0, segs[mantra_idx[0]].start - PAD)
        if m_start >= MIN_TRIM:
            add(0.0, m_start, "ambience", False)
        add(m_start, max(m_start, ann_start - PAD), "intro-mantra", False)
    else:
        lead = max(0.0, min(first.start, ann_start) - PAD)
        if lead >= MIN_TRIM:
            add(0.0, lead, "ambience", False)
        if ann_start - first.start > 90:
            reasons.append(
                "More than 90 seconds of speech comes before the announcement of the verse and "
                "none of it is the opening mantra, so it is kept."
            )
    add(ann_start - PAD, ann_end + PAD, "book-verse-intro", True)

    if chant_first is not None:
        gap_end = chant_first - PAD
        if gap_end - sections[-1].end >= MIN_TRIM:
            add(sections[-1].end, gap_end, "ambience", False)
        assert first_pass_end is not None and repeats_end is not None
        add(sections[-1].end, first_pass_end + PAD, "sanskrit-verse-speaker", True)
        if repeats_end - first_pass_end >= MIN_REPEAT:
            add(sections[-1].end, repeats_end + PAD, "sanskrit-verse-repeated", False)
    if tr_start is not None and tr_end is not None:
        add(sections[-1].end, tr_start - PAD, "synonyms", True)
        add(sections[-1].end, tr_end + PAD, "translation", True)
        # oblations: after the translation (and the purport), before the class
        ob = [
            i
            for i in range(jt + 1, len(segs))
            if segs[i].start < tr_end + MAX_SEARCH_S and phrases.is_oblation(segs[i].text)
        ]
        if ob:
            found["oblations"] = True
            flags = [phrases.is_oblation(s.text) for s in segs]
            jo = _run_end(segs, flags, ob[0])
            add(sections[-1].end, segs[ob[0]].start - PAD, "purport", True)
            add(sections[-1].end, segs[jo].end + PAD, "oblations", False)
            add(sections[-1].end, duration, "class-and-questions", True)
        else:
            add(sections[-1].end, duration, "purport-and-class", True)
    else:
        add(sections[-1].end, duration, "purport-and-class", True)

    sure = found["book-verse-intro"] and found["sanskrit-verse"] and found["translation"]
    problems = validate(sections, duration)
    if problems:
        sure = False
        reasons.extend(problems)
    det = Detection(sections, sure, reasons, found)
    share = det.trimmed() / duration if duration else 0.0
    if share > MAX_TRIMMED_SHARE:
        det.sure = False
        det.reasons.append(f"{share:.0%} of the recording would be trimmed, which is a lot.")
    if det.sure:
        det.reasons.append("All sections of the opening were found.")
    return det


def remap_segments(segs: list[Segment], keep: list[tuple[float, float]]) -> list[Segment]:
    """The transcript of the trimmed recording: segments inside the kept ranges, moved to the
    new timeline; a segment cut by a boundary is clipped."""
    out: list[Segment] = []
    offset = 0.0
    for start, end in keep:
        for s in segs:
            a, b = max(s.start, start), min(s.end, end)
            if b - a <= 0.05:
                continue
            out.append(
                Segment(a - start + offset, b - start + offset, s.text, s.language, s.confidence)
            )
        offset += end - start
    return out


__all__ = ["Section", "Detection", "detect_sections", "remap_segments", "keep_ranges", "N"]
