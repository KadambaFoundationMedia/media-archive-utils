"""Find the sections of a class (no side effects, no audio).

The sections follow docs/references/editing-standard.md. `anchors.py` finds where each begins:
the announcement of the verse, the chanting of the Sanskrit, the synonyms, translation and
purport, the oblations and the closing "ki jaya". Times are seconds in the recording; the tool
later moves a cut into a silence nearby.

Decided 2026-11-30 (see SPEC.md section 4, Class-trimmer): the speaker's first chanting of the
verse is kept and ends when its first line is heard again; the repetitions are trimmed; a
recording without a verse only loses its leading and trailing ambience and the opening mantra.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from mam.helpers.transcriber import Segment
from mam.helpers.vedabase import Verse
from mam.tools.class_trimmer import anchors
from mam.tools.class_trimmer.listen import Heard

LEAD = 0.3  # kept before the first word of a section
PAD = 0.5  # kept after the last word, so nothing is clipped
TAIL = 2.0  # room kept after the last word of a recording without a verse
KI_JAYA_TAIL = 1.0  # kept after the closing "ki jaya"
LONG_END_S = 120.0  # more sound than this after the last talk: a person looks first
MIN_TRIM = 3.0  # shorter stretches of ambience are left alone
# Between the main sections (a guide, decided 2026-11-30): a second or two does not bother a
# listener; a longer wait is trimmed to about a second.
GAP_KEEP_S = 2.0
BEFORE_CLASS_S = 1.0  # the trim after the oblations ends this long before the class
MIN_END_TRIM = 0.5
MIN_REPEAT = 10.0  # shorter repetitions of the verse are left alone
LONG_VERSE_S = 100.0  # a chanting this long without a recognised repeat is looked at
REPEAT_REACH_S = 300.0  # without a translation, repeats later than this after the first chanting
# are lines quoted in the class, not the verse repeated (BG 6.5 trimmed 29 min, 2026-12-05)
MAX_TRIMMED_SHARE = 0.40  # more than this goes to review
MANTRA_REACH_S = 180.0  # the opening mantra is this close to the announcement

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
AFTER_A_GAP = ("synonyms", "translation", "purport", "oblations")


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


# ----------------------------------------------------------------- detection
def detect_sections(
    segs: list[Segment],
    duration: float,
    *,
    verses: list[Verse] | None,
    announce_at: float | None,
    heard: list[Heard] | None = None,
    voice: anchors.Voice | None = None,
) -> Detection:
    """The sections of a class. `verses` are the verse pages (first and last verse of a range),
    `announce_at` is when the speaker announced the verse (from the class discoverer) and
    `heard` the short-piece listening at the edges of the recording. `voice` (the voice model
    over the end of the recording) keeps made-up lines from counting as talk."""
    segs = [s for s in segs if s.text.strip() and s.end > s.start]
    if not segs:
        return Detection(
            [Section(0.0, duration, "recording", True)], False, ["The transcript has no speech."]
        )
    text = anchors.timeline(segs, heard)
    if verses:
        result = _verse_class(segs, text, duration, verses, announce_at, bool(heard), voice)
        if result is not None:
            return result
    result = _without_verse(segs, text, duration, bool(heard), voice)
    if verses:
        result.sure = False
        result.reasons.insert(
            0,
            "The speaker's announcement of the verse was not heard, so the sections of the "
            "verse cannot be found. Only the ambience and opening mantra are proposed.",
        )
    return result


def _without_verse(
    segs: list[Segment],
    text: anchors.Text,
    duration: float,
    listened: bool,
    voice: anchors.Voice | None = None,
) -> Detection:
    """Leading and trailing ambience and the opening mantra only (editing standard)."""
    sections: list[Section] = []
    found = {"intro-mantra": False}
    opening = anchors.mantra(text, 180.0, 180.0)
    first = anchors.first_speech(text) if listened else None
    if first is None:
        first = segs[0].start
    start = 0.0
    if opening:
        found["intro-mantra"] = True
        lead_end = max(0.0, opening[0] - PAD)
        if lead_end >= MIN_TRIM:
            sections.append(Section(0.0, lead_end, "ambience", False))
            start = lead_end
        end = min(opening[1] + PAD, duration)
        sections.append(Section(start, end, "intro-mantra", False))
        start = end
    else:
        lead_end = max(0.0, first - PAD)
        if lead_end >= MIN_TRIM:
            sections.append(Section(0.0, lead_end, "ambience", False))
            start = lead_end
    reasons = ["No verse structure: only the ambience and the opening mantra are trimmed."]
    sure = True
    ends_at, room = segs[-1].end, TAIL
    if voice is not None:
        spoken = anchors.last_talk(text, voice)
        if spoken is None:
            ends_at, sure = duration, False
            reasons.append("No speech was heard at the end: nothing is trimmed there.")
        else:
            ends_at, words = spoken
            if ends_at >= duration - anchors.END_S and anchors.is_closing_call(words):
                room = KI_JAYA_TAIL
    tail_start = min(duration, ends_at + room)
    body_end = duration
    trailing = None
    if duration - tail_start >= MIN_TRIM:
        trailing = Section(tail_start, duration, "ambience", False)
        body_end = tail_start
    sections.append(Section(start, body_end, "recording", True))
    if trailing:
        sections.append(trailing)
    if voice is not None and trailing and trailing.length > LONG_END_S:
        sure = False
        reasons.append(
            f"{trailing.length / 60:.0f} minutes of sound after the last talk would be trimmed "
            "(applause or singing?): please check."
        )
    return Detection(sections, sure, reasons, found)


def _verse_class(
    segs: list[Segment],
    text: anchors.Text,
    duration: float,
    verses: list[Verse],
    announce_at: float | None,
    heard_pauses: bool,
    voice: anchors.Voice | None = None,
) -> Detection | None:
    """None when neither an announcement of the verse nor its chanting is heard."""
    announced = anchors.announcement(segs, text, announce_at)
    sources = [text, anchors.Text(anchors.from_segments(segs))]
    # not every speaker says 'Reading from ...' (decided 2026-12-05): then the chanting of the
    # verse shows where the class starts, with the numbers said just before it when there are
    chanted = anchors.chant_without_book(sources, verses, announce_at)
    introduced = True
    if chanted is not None and (announced is None or announced[0] > chanted):
        numbers = anchors.spoken_numbers(text, chanted)
        introduced = numbers is not None
        announced = numbers or (text.piece_start(chanted, 0.0), text.piece_start(chanted, 0.0))
    if announced is None:
        return None
    ann_start, ann_end = announced
    found = {
        "book-verse-intro": introduced,
        "sanskrit-verse": False,
        "synonyms": False,
        "translation": False,
        "intro-mantra": False,
        "oblations": False,
    }
    reasons: list[str] = []
    unsure = False
    if not introduced:
        reasons.append(
            "No introduction was heard before the verse: the class starts with its chanting."
        )

    # the translation (spoken "translation", else its text), then what comes before and after
    limit = ann_end + anchors.SEARCH_S
    spoken, marker = None, None
    for v in verses:
        marker = anchors.find_translation(sources, v, ann_end, limit)
        if marker is not None:
            spoken = v
            break
    # the chanting: of several verses the one whose meaning is explained is the class verse
    options = anchors.find_chants(sources, verses, ann_end - 1.0, marker or limit)
    picked = None
    for chant in options or [None]:
        verse = chant.verse if chant else spoken or verses[0]
        if chant is None:
            after = ann_end
        else:
            after = chant.restart or chant.start + 2.0
        translation = anchors.find_translation(sources, verse, after, limit)
        synonym_start = None
        if translation is not None:
            i = anchors.find_synonyms(text, verse, after + 2.0, translation)
            synonym_start = None if i is None else text.section_start(i)
        option = (chant, verse, translation, synonym_start)
        picked = picked or option
        if synonym_start is not None:
            picked = option
            break
    chant, verse, translation, synonym_start = picked

    chant_start = repeat_start = repeat_end = None
    if chant:
        found["sanskrit-verse"] = True
        chant_start = text.piece_start(chant.start, ann_end - 0.5)
        repeat_start = chant.restart
    else:
        unsure = True
        reasons.append("The chanting of the Sanskrit verse was not heard.")
        if announce_at is None:
            reasons.append("Check where the introduction starts.")
    if translation is not None:
        found["translation"] = True
        found["synonyms"] = synonym_start is not None
    else:
        unsure = True
        reasons.append(
            "No English translation of the verse was heard (not read, or only in another "
            "language): everything after the verse is kept."
        )
    if (
        repeat_start is None
        and chant_start is not None
        and synonym_start is not None
        and synonym_start - chant_start > LONG_VERSE_S
    ):
        unsure = True
        reasons.append(
            "No repetition of the verse was recognised although the chanting lasts a while. "
            "Check whether part of it should be trimmed."
        )

    if repeat_start is not None:
        if synonym_start is not None:
            repeat_end = synonym_start
        else:  # never trim what may be the synonyms: stop after the last line of the verse
            before = [
                x
                for x in chant.heard
                if (
                    x < translation
                    if translation is not None
                    else x <= chant.start + REPEAT_REACH_S
                )
            ]
            last = max(before, default=None)
            repeat_end = repeat_start if last is None else _piece_end(text, last)
            if translation is None:
                # no English translation (a translator speaks instead): nothing marks where the
                # repetitions end, so nothing is trimmed and a person looks (BG 6.5, 2026-12-05)
                repeat_end = repeat_start
                unsure = True
                reasons.append(
                    "No synonyms or English translation were heard after the verse, so no "
                    "repetition is trimmed. Listen to the stretch after the verse (a translator "
                    "may speak there) and trim it by hand."
                )
            if verse.synonyms:
                unsure = True
                reasons.append(
                    "The start of the synonyms was not found: only the verse repetitions that "
                    "were recognised are trimmed. Check where the synonyms start."
                )

    sections: list[Section] = []

    def add(start: float, end: float, label: str, keep: bool) -> None:
        start, end = max(start, sections[-1].end if sections else 0.0), min(end, duration)
        if end - start > 0.01:
            sections.append(Section(start, end, label, keep))

    # opening: ambience, the mantra, the book and verse introduction
    intro_start = max(0.0, ann_start - LEAD)
    opening = anchors.mantra(text, ann_start, MANTRA_REACH_S)
    if opening:
        found["intro-mantra"] = True
        mantra_start = min(max(0.0, opening[0] - LEAD), intro_start)
        mantra_end = max(mantra_start, min(opening[1] + LEAD, intro_start))
        if intro_start - mantra_end < MIN_TRIM:
            mantra_end = intro_start
        if mantra_start >= MIN_TRIM:
            add(0.0, mantra_start, "ambience", False)
        add(sections[-1].end if sections else 0.0, mantra_end, "intro-mantra", False)
        add(mantra_end, intro_start, "ambience", False)
    elif intro_start >= MIN_TRIM:
        add(0.0, intro_start, "ambience", False)
        if ann_start - segs[0].start > 90:
            reasons.append(
                "More than 90 seconds comes before the announcement of the verse and no "
                "opening mantra was recognised in it. Check the first trim."
            )
    intro_end = ann_end + PAD
    if chant_start is not None:
        wait = chant_start - ann_end
        if wait <= GAP_KEEP_S or anchors.is_reading(text, verses, ann_end, chant_start):
            intro_end = chant_start - LEAD
        add(intro_start, intro_end, "book-verse-intro", True)
        add(sections[-1].end, chant_start - LEAD, "ambience", False)
    else:
        add(intro_start, intro_end, "book-verse-intro", True)

    # the verse: the speaker's chanting, its repetitions, the synonyms
    tr_start = None if translation is None else translation - LEAD
    syn_start = None if synonym_start is None else synonym_start - LEAD
    if repeat_start is not None and repeat_end - repeat_start >= MIN_REPEAT:
        add(sections[-1].end, repeat_start - LEAD, "sanskrit-verse-speaker", True)
        add(sections[-1].end, repeat_end - LEAD, "sanskrit-verse-repeated", False)
    elif chant_start is not None and tr_start is not None:
        add(sections[-1].end, syn_start or tr_start, "sanskrit-verse-speaker", True)
    if tr_start is None:
        if chant and sections and sections[-1].label != "sanskrit-verse-repeated":
            last = max(x for x in chant.heard if x <= chant.start + LONG_VERSE_S)
            add(sections[-1].end, _piece_end(text, last), "sanskrit-verse-speaker", True)
        add(sections[-1].end if sections else 0.0, duration, "purport-and-class", True)
    else:
        add(sections[-1].end, tr_start, "synonyms", True)
        purport = anchors.find_purport(sources, verse, translation)
        oblations = anchors.find_oblations(text, translation)
        body = "purport-and-class"
        if purport is not None:
            add(sections[-1].end, purport - LEAD, "translation", True)
        if oblations:
            found["oblations"] = True
            before = "purport" if purport is not None else "translation"
            add(sections[-1].end, oblations[0] - LEAD, before, True)
            add(sections[-1].end, _oblations_cut(text, oblations[1]), "oblations", False)
            body = "class-and-questions"
        add(sections[-1].end, duration, body, True)

    if heard_pauses:
        sections = _trim_gaps(sections, text)

    # the end: straight after the closing "ki jaya"
    ending = anchors.closing(segs, text, duration, voice)
    if ending is not None and sections[-1].keep:
        cut = ending + KI_JAYA_TAIL
        if duration - cut >= MIN_END_TRIM and cut > sections[-1].start:
            sections[-1].end = cut
            sections.append(Section(cut, duration, "ambience", False))

    sure = found["book-verse-intro"] and found["sanskrit-verse"] and found["translation"]
    sure = sure and not unsure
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


def _oblations_cut(text: anchors.Text, end: float) -> float:
    """Where the trim of the oblations ends: about a second before the class is spoken again,
    so the end of the singing and the wait after it go too. Without a clear sentence soon
    after the last prayer, half a second after that prayer."""
    resumes = anchors.class_resumes(text, end)
    if resumes is None:
        return end + PAD
    return max(resumes - BEFORE_CLASS_S, min(end + PAD, resumes - 0.1))


def _trim_gaps(sections: list[Section], text: anchors.Text) -> list[Section]:
    """Propose to trim long waits between the main sections; pauses inside one stay."""
    out: list[Section] = []
    for section in sections:
        before = out[-1] if out else None
        if before and before.keep and section.label in AFTER_A_GAP:
            pause = anchors.pause_before(text, section.start + LEAD)
            if pause and pause[1] - pause[0] > GAP_KEEP_S:
                a, b = pause[0] + GAP_KEEP_S / 4, pause[1] - GAP_KEEP_S / 4
                if section.keep and before.start < a < b < section.end:
                    before.end, section.start = a, b
                    out.append(Section(a, b, "ambience", False))
                elif not section.keep and before.start < a < section.start:
                    before.end = a
                    out.append(Section(a, section.start, "ambience", False))
        out.append(section)
    return out


def _piece_end(text: anchors.Text, at: float) -> float:
    return text.pieces[text.piece_at(at)].end + LEAD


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
            # the certainty of the words moves along; their old times would be wrong
            words = [
                {k: v for k, v in w.items() if k not in ("s", "e")}
                for w in s.words or []
                if w.get("p") is not None
            ]
            moved = (a - start + offset, b - start + offset)
            out.append(Segment(*moved, s.text, s.language, s.confidence, words or None))
        offset += end - start
    return out


__all__ = ["Section", "Detection", "detect_sections", "remap_segments", "keep_ranges"]
