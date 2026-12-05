import pytest

from mam.helpers.transcriber import Segment, Transcript
from mam.helpers.vedabase import VerseRef
from mam.tools.class_discoverer.announce import (
    bare_numbers,
    best_announcement,
    find_announcements,
    read_window,
)
from mam.tools.class_discoverer.numbers import parse_number, tokenize


def num(text):
    got = parse_number(tokenize(text), 0)
    return got[0] if got else None


@pytest.mark.parametrize(
    "text,value",
    [
        ("fifty-one", 51), ("fifty one", 51), ("thirty one", 31), ("two", 2), ("nineteen", 19),
        ("twenty", 20), ("one hundred and fifty four", 154), ("hundred", None), ("154", 154),
        ("first", 1), ("twenty first", 21), ("nine", 9), ("ninety", 90), ("hello", None),
    ],
)  # fmt: skip
def test_spoken_numbers(text, value):
    assert num(text) == value


def tr(*texts):
    return Transcript(
        [Segment(i * 10.0, i * 10.0 + 9, t) for i, t in enumerate(texts)],
        "en", "test", None, "test", None, "cpu",
    )  # fmt: skip


@pytest.mark.parametrize(
    "text,what",
    [
        ("We are reading from Bhagavad-gita as it is, chapter two, text fifty-one", "BG-2-51"),
        ("Bhagavad-gita as it is, Chapter 2, Text 51.", "BG-2-51"),
        ("Srimad-Bhagavatam, first canto, chapter nineteen, text thirty-one", "SB-1-19-31"),
        ("Reading from Srimad Bhagavatam canto 9 chapter 20 text 20 to 27", "SB-9-20-20-27"),
        ("Caitanya-caritamrta, Madhya lila, chapter twenty, text one hundred fifty-four",
         "CC-Madhya-20-154"),
        ("Srimad Bhagavatam 3.6.6", "SB-3-6-6"),
        # 2008-04 Czech sample: 'first chapter' after 'canto' is not the canto
        ("We are reading from Srimad Bhagavatam from the third canto, first chapter, entitled "
         "Questions by Vidura, text number 21.", "SB-3-1-21"),
    ],
)  # fmt: skip
def test_read_window(text, what):
    book = "BG" if "gita" in text.lower() else "CC" if "ait" in text else "SB"
    ref, _, issue = read_window(book, text)
    assert ref is not None, issue
    assert ref.what == what


def test_incomplete_announcement_is_not_a_verse():
    ref, heard, issue = read_window("SB", "It's thirty one, first canto")
    assert ref is None and issue and heard["canto"] == 1


def test_best_announcement_takes_most_repeated():
    t = tr(
        "Bhagavad-gita as it is chapter two text fifty one",
        "um",
        "so in Bhagavad-gita chapter two text 51 Krishna says",
    )
    found = find_announcements(t)
    best, votes = best_announcement(found)
    assert best.ref.what == "BG-2-51" and votes["BG-2-51"] >= 2


def real_segments(*lines):
    """(start seconds, text) lines copied from a real transcript."""
    return Transcript(
        [Segment(t, t + 4, text) for t, text in lines],
        "en", "test", None, "test", None, "cpu",
    )  # fmt: skip


def test_a_verse_quoted_in_the_purport_is_not_the_class_verse():
    """2008-01-04-2.mp3 on the Mac: the class verse (BG 2.51) was not announced in words, its
    translation was read after 'Translation', and the purport quotes 'Bhagavatam 10.14.58 says'."""
    t = real_segments(
        (1745, "Paranga Chantyana Amajan Kayaan"),
        (1780, "Translation"),
        (1782, "By thus engaging in devotional service to the Lord,"),
        (1809, "Bhagavatam 10.14.58 says,"),
        (1812, "Samasri-tāya-pade-palāva-pāvam, ahat-pādham-punyūvya-sau-murga-ave,"),
    )
    found = find_announcements(t)
    assert found and all(a.quoted for a in found if a.ref)
    best, _ = best_announcement(found)
    assert best is None


def test_a_mention_late_in_the_recording_is_not_the_class_verse():
    t = real_segments((1500, "Krishna tells in Srimad Bhagavatam canto 3 chapter 6 text 6"))
    assert best_announcement(find_announcements(t))[0] is None


def test_announcement_before_the_translation_still_counts():
    t = real_segments(
        (5, "Reading from Bhagavad-gita as it is, chapter two, text fifty-one"),
        (30, "Translation"),
        (31, "By thus engaging in devotional service to the Lord,"),
        (90, "Bhagavatam 10.14.58 says,"),
    )
    best, _ = best_announcement(find_announcements(t))
    assert best.ref.what == "BG-2-51"


def test_real_sweden_announcement_with_kanto_and_a_chapter_title():
    """The SB 3.6.6 class on the Mac: Whisper wrote 'Kanto', '3rd', and a chapter title."""
    t = real_segments(
        (25, "Srimad Bhagavatam, 3rd Kanto, Chapter 6, Untitled, Creation of the Universal "
             "Form, Text No. 6."),
    )  # fmt: skip
    best, _ = best_announcement(find_announcements(t))
    assert best is not None and best.ref.what == "SB-3-6-6"


def test_other_spellings_of_canto():
    for spoken in ("third Kanchu chapter six text six", "3rd kantam chapter 6 verse 6"):
        t = real_segments((10, f"Srimad Bhagavatam {spoken}"))
        best, _ = best_announcement(find_announcements(t))
        assert best is not None and best.ref.what == "SB-3-6-6", spoken


def test_a_correction_wins_and_the_first_reading_is_the_alternative():
    """Oslo sample: 'First Canto, Chapter 9, ... text 31. Huh? No? 31? Yeah. Chapter 19.'"""
    t = real_segments(
        (0, "It's 31. First Canto, Chapter 9, the appearance of Sukadeva Goswami, text 31."),
        (7, "Huh? No? 31? Yeah. Chapter 19."),
        (15, "19."),
    )
    best, _ = best_announcement(find_announcements(t))
    assert best.ref.what == "SB-1-19-31"
    assert best.partial["alternatives"] == ["SB-1-9-31"]


def test_extra_words_for_other_languages():
    from mam.tools.class_discoverer import announce

    assert read_window("BG", "Bhagavad-gita hoofdstuk 2 vers 51")[0] is None
    try:
        announce.set_extra_words(chapter="hoofdstuk", verse="vers")
        ref, _, _ = read_window("BG", "Bhagavad-gita hoofdstuk 2 vers 51")
        assert ref is not None and ref.what == "BG-2-51"
        ref, _, _ = read_window("BG", "Bhagavad-gita capítulo 2 texto 51")
        assert ref is None
    finally:
        announce.set_extra_words()


def test_bare_numbers_are_read_in_the_filenames_book():
    """BG 6.5 announced as 'Ok, six five.' on a file named BG 14.6 (2008-04, Czech class)."""
    t = tr("Hare Krishna", "Ok, six five.", "Today we speak about the mind")
    got = bare_numbers(t, VerseRef.from_what("BG-14-6"))
    assert [a.ref.what for a in got] == ["BG-6-5"]
    got = bare_numbers(tr("Ok 6.5"), VerseRef.from_what("BG-14-6"))
    assert [a.ref.what for a in got] == []  # one dotted token is not two numbers
    # talk that merely contains numbers is no announcement
    assert not bare_numbers(
        tr("We were six people and five came late"), VerseRef.from_what("BG-14-6")
    )
    # an SB filename needs three numbers
    got = bare_numbers(
        tr("third canto, first chapter, twenty one"), VerseRef.from_what("SB-3-1-20")
    )
    assert [a.ref.what for a in got] == []


def test_find_verse_by_what_is_read():
    from mam.helpers.vedabase import Verse
    from mam.tools.class_discoverer.search import find_verse

    verses = [
        (
            VerseRef("BG", (6, 5)),
            Verse(translation="A man must elevate himself by his own mind, not degrade himself."),
        ),
        (
            VerseRef("BG", (14, 6)),
            Verse(translation="O sinless one, the mode of goodness, being purer than the others."),
        ),
    ]
    t = tr(
        "Hare Krishna",
        "Ok, we read: a man must elevate himself by his own mind, not degrade himself.",
        "Purport",
        "o sinless one, the mode of goodness, being purer than the others",
    )
    got = find_verse(t, verses, "BG")
    assert got and got.ref.what == "BG-6-5"  # the quotation after 'Purport' does not count
    assert find_verse(tr("Nothing about a verse here"), verses) is None


def _t(segments):
    return Transcript(segments, "en", "test", None, "m", None, "cpu")


def test_search_ignores_the_maha_mantra_and_narrows_by_prefix():
    from mam.helpers.vedabase import Verse, VerseRef
    from mam.tools.class_discoverer.search import find_verse

    mantra = "Hare Krishna Hare Krishna Krishna Krishna Hare Hare Hare Rama Hare Rama Rama Rama"
    verses = [
        (VerseRef("CC", (9, 56), "Antya"), Verse(translation=mantra)),
        (
            VerseRef("SB", (3, 1, 21)),
            Verse(
                translation="the great sage heard of the death of his "
                "relatives at the place of pilgrimage and went away"
            ),
        ),
    ]
    t = _t([Segment(0.0, 9.0, mantra), Segment(10.0, 20.0, mantra)])
    assert find_verse(t, verses) is None
    said = verses[1][1].translation
    t = _t([Segment(0.0, 9.0, said)])
    assert find_verse(t, verses).ref.what == "SB-3-1-21"
    assert find_verse(t, verses, "SB", (3,)).ref.what == "SB-3-1-21"
    assert find_verse(t, verses, "SB", (4,)) is None


def test_find_verse_by_chant():
    from mam.helpers.vedabase import Verse
    from mam.tools.class_discoverer.chant import Heard, Stream
    from mam.tools.class_discoverer.match import skeleton
    from mam.tools.class_discoverer.search import find_verse_by_chant

    one = (
        "uddhared ātmanātmānaṁ\nnātmānam avasādayet\n"
        "ātmaiva hy ātmano bandhur\nātmaiva ripur ātmanaḥ"
    )
    two = (
        "tatrātha śuśrāva suhṛd-vinaṣṭiṁ\nvanaṁ yathā veṇuja-vahni-saṁśrayam\n"
        "snātvā prabhāse tam avāpya sāgaram"
    )
    verses = [
        (VerseRef("BG", (6, 5)), Verse(transliteration=one)),
        (VerseRef("SB", (3, 1, 21)), Verse(transliteration=two)),
    ]
    sounds = skeleton(two)
    heard = Heard([Stream(sounds, [100.0 + i for i in range(len(sounds))])], [], 0.0)
    got = find_verse_by_chant(heard, verses)
    assert got is not None and got.ref.what == "SB-3-1-21" and got.start >= 99
    assert find_verse_by_chant(heard, verses, "BG") is None
    # the closer listening of the opening counts too
    close = Heard([], [Stream(sounds, [30.0 + i for i in range(len(sounds))])], 0.0)
    assert find_verse_by_chant(close, verses, "SB").ref.what == "SB-3-1-21"
    assert find_verse_by_chant(Heard([], [], 0.0), verses) is None


def test_chant_hint_says_where_a_late_verse_is_chanted():
    from mam.helpers.vedabase import Verse
    from mam.tools.class_discoverer.chant import Heard, Stream
    from mam.tools.class_discoverer.match import skeleton
    from mam.tools.class_discoverer.search import chant_hint

    two = (
        "tatrātha śuśrāva suhṛd-vinaṣṭiṁ\nvanaṁ yathā veṇuja-vahni-saṁśrayam\n"
        "snātvā prabhāse tam avāpya sāgaram"
    )
    verses = [(VerseRef("SB", (3, 1, 21)), Verse(transliteration=two))]
    sounds = skeleton(two)
    late = Heard([Stream(sounds, [740.0 + i for i in range(len(sounds))])], [], 0.0)
    assert 730 <= chant_hint(late, verses) <= 760
    assert chant_hint(Heard([], [], 0.0), verses) is None
