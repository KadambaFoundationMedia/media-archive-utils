"""The Baserow title: type, then the content discoverer's title (decided 2026-11-29)."""

import pytest

from mam.tools.renamer.titles import (
    build_title,
    is_generic_title,
    kirtan_title,
    title_from_what,
)


def test_build_title():
    assert build_title("SB 3.6.6", "Why we need culture") == "SB 3.6.6 - Why we need culture"
    assert build_title("SB 3.6.6", []) == "SB 3.6.6"
    assert build_title(None, ["Vyasa", "puja"]) == "Vyasa puja"


def test_title_from_what():
    assert title_from_what("SB-9-20-20-Dont-waste-time") == "SB 9.20.20 - Dont waste time"
    assert title_from_what("BG-2-51") == "BG 2.51"
    assert title_from_what("Vyasa-puja") == "Vyasa puja"


def test_kirtan_title_says_which_class():
    assert (
        kirtan_title("Jaya-radha-madhava", "SB-3-6-6") == "Jaya-radha-madhava - Class on SB 3.6.6"
    )
    assert kirtan_title("Kirtan", None) == "Kirtan"


@pytest.mark.parametrize(
    ("old", "generic"),
    [
        (None, True),
        ("", True),
        ("SB 3.6.6", True),
        ("SB 3.6.6 class", True),
        ("SB 1.19.31 with Radha Madhava", True),
        ("SB 3.6.6 - Why we need culture", False),
        ("Home program Gita", False),
    ],
)
def test_generic_titles(reference, old, generic):
    assert is_generic_title(old, reference.matcher) is generic


def test_the_filename_stem_is_a_placeholder_title(reference):
    from mam.tools.renamer.titles import is_placeholder_title

    path = "/x/trimming-samples/2008-01-04-2.mp3"
    assert is_placeholder_title("2008-01-04-2", path, reference.matcher)
    assert is_placeholder_title("BG 2.51", path, reference.matcher)
    assert not is_placeholder_title("BG 2.51 - The swollen ego", path, reference.matcher)
    assert not is_placeholder_title("My own title", path, reference.matcher)


def _proposal():
    from mam.tools.renamer.resolve import Proposal

    return Proposal(
        original_path="/x/2008-01-04-2.mp3", ext="mp3", when="2008-01-04", what=None,
        place=None, place_name=None, cc=None, where="", category=None, verse_tag=None,
        title="2008-01-04-2", languages=["English"], new_name="2008-01-04_KKS.mp3",
    )  # fmt: skip


def test_a_placeholder_title_is_not_a_confirmed_value(reference):
    """Edwin's 2008-01-04-2: the stem used as a title was stored as confirmed by his Mac's
    name, so the content discoverer's title was flagged instead of used."""
    from mam.tools.renamer.tool import apply_tool_evidence, merge_confirmed

    proposal = _proposal()
    evidence = {
        "what": "BG-2-51-The-swollen-ego",
        "title": "BG 2.51 - The swollen ego",
        "source": "content-discoverer",
    }
    apply_tool_evidence(proposal, evidence, reference)
    confirmed = {"title": "2008-01-04-2", "when": "2008-01-04", "by": "maced"}
    enriched = merge_confirmed(proposal, confirmed, evidence, reference.matcher)
    assert proposal.title == "BG 2.51 - The swollen ego"
    assert "title" in enriched and not proposal.flags
    # a title a person really wrote still wins
    proposal2 = _proposal()
    apply_tool_evidence(proposal2, evidence, reference)
    merge_confirmed(
        proposal2, {"title": "My own title", "by": "maced"}, evidence, reference.matcher
    )
    assert proposal2.title == "My own title" and proposal2.flags


def test_a_title_that_only_lacks_the_separator_is_corrected():
    from mam.tools.renamer.titles import differs_only_in_separator as same

    new = "SB 3.6.6 - Why we need institution and culture"
    assert same("SB 3.6.6 Why we need institution and culture", new)
    assert same("SB 3.6.6: Why we need institution and culture", new)
    assert not same(new, new)
    assert not same("SB 3.6.6 My own words", new)
    assert not same("SB 3.6.6", new)
    assert not same("anything", None)


def test_kirtan_recording_title_is_distinctive(reference):
    from mam.tools.renamer.titles import kirtan_recording_title

    p = _proposal()
    p.category, p.what, p.title = "Kirtan", "Kirtan", "Kirtan"
    p.when, p.place_name = "2015-09-05", "ISKCON-Ljubljana"
    # no event known: date and place
    assert kirtan_recording_title(p, reference) == "Kirtan - 2015-09-05, Ljubljana"
    # event from the category the recording had before
    assert (
        kirtan_recording_title(p, reference, "Janmastami")
        == "Kirtan - Janmastami 2015, Ljubljana (5 Sep)"
    )
    # event from the WHAT words
    p.what, p.title = "Janmastami-Bhajanas", "Janmastami Bhajanas"
    assert kirtan_recording_title(p, reference).startswith("Kirtan - Janmastami 2015, Ljubljana (")
    # a person's title and a verse are left alone
    p.title = "My own title"
    assert kirtan_recording_title(p, reference) is None
    p.title, p.verse_tag = "Kirtan", "3.6.6"
    assert kirtan_recording_title(p, reference) is None


def test_a_bare_kirtan_type_title_is_replaceable(reference):
    assert is_generic_title("Kirtan", reference.matcher)
    assert is_generic_title("Jaya-radha-madhava", reference.matcher)
    assert not is_generic_title("Kirtan - Janmastami 2015 Ljubljana", reference.matcher)


def test_row_with_bare_kirtan_title_gets_the_distinctive_one(reference):
    from mam.tools.renamer.titles import kirtan_recording_title

    p = _proposal()
    p.category, p.what, p.title, p.baserow_row_id = "Kirtan", "Kirtan", "Kirtan", 5
    p.when, p.place_name = "2015-09-05", "ISKCON-Ljubljana"
    assert kirtan_recording_title(p, reference) == "Kirtan - 2015-09-05, Ljubljana"


def test_the_folder_event_beats_the_date(reference, settings):
    """Edwin, 2026-12-03: recordings in `JANMASTAMI LJUBLJANA 2015` are from around that
    festival, so the title names it, also for the day after."""
    from mam.tools.renamer.resolve import Resolver

    folder = settings.media_sample_files_path / "JANMASTAMI  LJUBLANA 2015"
    folder.mkdir(parents=True)
    path = folder / "150906_kirtan.mp3"
    path.write_bytes(b"x")
    p = Resolver(reference, [settings.media_sample_files_path]).propose(path)
    assert p.event == "Janmastami"
    assert p.title.startswith("Kirtan - Janmastami 2015")


def test_a_general_folder_is_no_event(reference, settings):
    from mam.tools.renamer.resolve import Resolver

    folder = settings.media_sample_files_path / "Lectures"
    folder.mkdir(parents=True)
    path = folder / "150906_kirtan.mp3"
    path.write_bytes(b"x")
    assert Resolver(reference, [settings.media_sample_files_path]).propose(path).event is None


@pytest.mark.parametrize(
    "old",
    [
        "Kirtan - 2015-09-06 Ljubljana",
        "Kirtan - 2015-09-06, Ljubljana",
        "Kirtan - 2015-09-06 Ljubljana si",
    ],
)
def test_a_date_title_the_portal_wrote_gets_the_event(reference, old):
    from mam.tools.renamer.titles import kirtan_recording_title

    p = _proposal()
    p.category, p.what, p.title, p.event = "Kirtan", "Kirtan", old, "Janmastami"
    p.when, p.place_name, p.cc = "2015-09-06", "ISKCON-Ljubljana", "si"
    assert kirtan_recording_title(p, reference).startswith("Kirtan - Janmastami 2015, Ljubljana (")
    p.title = "Kirtan - 2015-09-06 evening by the lake"  # a person's
    assert kirtan_recording_title(p, reference) is None


def test_kirtan_tail():
    from mam.tools.renamer.titles import kirtan_tail

    assert kirtan_tail("2015-09-06", "ISKCON-Ljubljana", "Vyasa-puja") == (
        "Vyasa puja 2015, Ljubljana (6 Sep)"
    )
    assert kirtan_tail("2015-09-06", "ISKCON-Ljubljana", "Vyasa-puja", day=False) == (
        "Vyasa puja 2015, Ljubljana"
    )
    assert kirtan_tail("2015-09-06", "ISKCON-Ljubljana") == "2015-09-06, Ljubljana"
    assert kirtan_tail("YYYY-MM-DD", None, "Janmastami") == "Janmastami"
    assert kirtan_tail("2015-MM-DD", "Ljubljana") == "Ljubljana"


def test_split_kirtan_without_verse_has_date_and_place():
    assert kirtan_title("Jaya-radha-madhava", None, "2015-09-05 Ljubljana") == (
        "Jaya-radha-madhava - 2015-09-05 Ljubljana"
    )
    assert kirtan_title("Jaya-radha-madhava", "SB-3-6-6", "x") == (
        "Jaya-radha-madhava - Class on SB 3.6.6"
    )


def test_the_earlier_event_title_without_the_day_gets_the_day(reference):
    from mam.tools.renamer.titles import kirtan_recording_title

    p = _proposal()
    p.category, p.what = "Kirtan", "Kirtan"
    p.title = "Kirtan - Janmastami 2015, Ljubljana"
    p.when, p.place_name = "2015-09-06", "ISKCON-Ljubljana"
    assert kirtan_recording_title(p, reference, "Janmastami") == (
        "Kirtan - Janmastami 2015, Ljubljana (6 Sep)"
    )
