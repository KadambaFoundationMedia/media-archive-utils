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
