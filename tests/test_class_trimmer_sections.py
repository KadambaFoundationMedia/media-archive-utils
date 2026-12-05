"""Section detection on a synthetic transcript shaped like the golden example."""

import pytest

from mam.helpers.transcriber import Segment
from mam.helpers.vedabase import Verse
from mam.tools.class_trimmer import phrases
from mam.tools.class_trimmer.sections import detect_sections, keep_ranges, remap_segments, validate

VERSE = Verse(
    transliteration="sutah pratyaksa-vaktrenasya kimcid atmano grhe tasmad bhagavan svayam",
    translation=(
        "The great sage Maitreya said that the Supreme Lord is the father of all living beings "
        "and that He is unborn and always full"
    ),
)
CHANT = "sutah pratyaksa vaktrena asya kimcid atmano grhe tasmad bhagavan svayam"


def seg(start, end, text):
    return Segment(start, end, text)


def golden_like():
    return [
        seg(9.5, 32.0, "Om namo bhagavate vasudevaya"),
        seg(32.0, 40.0, "First canto, chapter nineteen, text thirty-one"),
        seg(70.0, 100.0, CHANT),
        seg(100.0, 130.0, CHANT),
        seg(130.0, 300.0, CHANT),
        seg(300.0, 340.0, CHANT),
        seg(540.0, 560.0, CHANT),
        seg(560.0, 600.0, "so we will go through the words one by one"),
        seg(600.0, 620.0, "The great sage Maitreya said that the Supreme Lord is the father"),
        seg(620.0, 640.0, "of all living beings and that He is unborn and always full"),
        seg(640.0, 700.0, "In this purport Srila Prabhupada explains many things about it"),
        seg(700.0, 740.0, "Om ajnana timirandhasya jnananjana salakaya"),
        seg(740.0, 750.0, "caksur unmilitam yena tasmai sri gurave namah"),
        seg(760.0, 3500.0, "Now let us discuss what this means for us today"),
        seg(3500.0, 4000.0, "Any questions? Yes, please."),
    ]


def test_golden_like_sections():
    det = detect_sections(golden_like(), 4010.0, verses=[VERSE], announce_at=32.5)
    labels = [(s.label, s.keep) for s in det.sections]
    assert ("intro-mantra", False) in labels
    assert ("book-verse-intro", True) in labels
    assert ("sanskrit-verse-speaker", True) in labels
    assert ("sanskrit-verse-repeated", False) in labels
    assert ("translation", True) in labels
    assert ("oblations", False) in labels
    assert det.sure, det.reasons
    assert not validate(det.sections, 4010.0)
    by = {s.label: s for s in det.sections}
    assert abs(by["intro-mantra"].end - 32.0) < 1.0
    assert abs(by["oblations"].start - 699.5) < 1.0
    assert abs(by["oblations"].end - 759.0) < 1.0  # a second before the class resumes
    ranges = keep_ranges(det.sections)
    assert ranges[-1][1] == 4010.0


def test_missing_translation_goes_to_review():
    segs = [s for s in golden_like() if "Maitreya" not in s.text and "beings" not in s.text]
    det = detect_sections(segs, 4010.0, verses=[VERSE], announce_at=32.5)
    assert not det.sure
    assert not det.found["translation"]


def test_no_verse_trims_only_ambience_and_mantra():
    segs = [
        seg(20.0, 40.0, "Om namo bhagavate vasudevaya"),
        seg(41.0, 900.0, "Today is a festival"),
    ]
    det = detect_sections(segs, 1000.0, verses=None, announce_at=None)
    assert det.sure
    labels = [s.label for s in det.sections]
    assert labels == ["ambience", "intro-mantra", "recording", "ambience"]
    assert det.sections[0].end == 19.5


def test_a_verse_the_class_discoverer_did_not_note_is_found_here():
    det = detect_sections(golden_like(), 4010.0, verses=[VERSE], announce_at=None)
    assert det.sure, det.reasons


def test_remap_segments_moves_to_new_timeline():
    keep = [(0.0, 10.0), (20.0, 30.0)]
    segs = [seg(2.0, 4.0, "a"), seg(12.0, 15.0, "b"), seg(22.0, 24.0, "c")]
    out = remap_segments(segs, keep)
    assert [(s.start, s.end, s.text) for s in out] == [(2.0, 4.0, "a"), (12.0, 14.0, "c")]


@pytest.mark.parametrize(
    "heard",
    ["Om namah bhagavate vasudevaya", "Om nama bhagvate vasudevaya", "Jaya jaya sri caitanya"],
)
def test_the_opening_mantra_as_whisper_spells_it(heard):
    assert phrases.is_intro_mantra(heard)


def test_the_oblation_is_not_the_opening_mantra():
    assert not phrases.is_intro_mantra("tasmai sri gurave namah")


def without_announcement(numbers: str | None):
    """The speaker names no book: only the numbers (or nothing) before the chanting."""
    segs = [s for s in golden_like() if "canto" not in s.text]
    if numbers:
        segs.insert(1, seg(62.0, 65.0, numbers))
    return segs


@pytest.mark.parametrize("numbers", ["Okay, one, thirty-one.", None])
def test_the_chanting_shows_the_start_when_no_book_is_named(numbers):
    det = detect_sections(without_announcement(numbers), 4010.0, verses=[VERSE], announce_at=None)
    assert det.found["sanskrit-verse"] and det.found["translation"]
    assert det.found["book-verse-intro"] == bool(numbers)
    assert det.sure == bool(numbers), det.reasons
    assert not any("announcement" in r for r in det.reasons)
    kept = det.keep_ranges()[0][0]
    assert abs(kept - (61.7 if numbers else 69.7)) < 0.5
    assert not validate(det.sections, 4010.0)


def test_a_verse_without_a_translation_keeps_everything_from_the_verse_on():
    segs = [s for s in without_announcement("Okay, one, thirty-one.") if "beings" not in s.text]
    segs = [s for s in segs if "Maitreya" not in s.text]
    det = detect_sections(segs, 4010.0, verses=[VERSE], announce_at=None)
    assert not det.sure and not det.found["translation"]
    assert any("No English translation" in r for r in det.reasons)
    assert det.keep_ranges()[-1][1] == 4010.0
    assert abs(det.keep_ranges()[0][0] - 61.7) < 0.5


def test_repeat_without_translation_stops_near_the_chanting():
    """Without a heard translation a line quoted much later is no repetition of the verse."""
    from mam.tools.class_trimmer import sections as s

    assert s.REPEAT_REACH_S <= 600.0


def test_repeat_times_limit_is_set():
    from mam.tools.class_trimmer import sections as sec

    assert sec.REPEAT_TIMES <= 4
