"""Does a description name the recording's place, however it is spelled? (2026-12-05)"""

from __future__ import annotations

import pytest

from mam.config import get_settings
from mam.helpers.transcriber import glossary as G
from mam.tools.content_discoverer.places import mentions, spellings
from mam.tools.content_discoverer.validate import check_facts


@pytest.fixture
def glossary(settings):
    return G.load(get_settings().sanskrit_glossary_path)


@pytest.mark.parametrize(
    "place,written",
    [
        ("Vrindavan", "Vṛndāvana"),  # the BG 14.22-25 class that was flagged
        ("Vrindavan", "Vrndavana"),
        ("Vrindavan", "Vrindaban"),  # a variant of the glossary
        ("Vrindavan", "Vṛndāvana's holy ground"),
        ("Mayapur", "Māyāpur"),
        ("Radhadesh", "Rādhādeśa"),
        ("ISKCON Ljubljana", "Ljubljana"),
        ("Zurich", "Zürich"),
        ("New Vrindavan", "New Vṛndāvana"),
    ],
)
def test_other_spellings_of_the_place_count(glossary, place, written):
    text = f"In this class, given in {written} in 2013, he explains the verse."
    assert mentions(text, spellings(place, glossary, None))


@pytest.mark.parametrize(
    "place,text",
    [
        ("Vrindavan", "Given in Mayapur in 2013."),
        ("Oslo", "A class about the soul."),
        ("Goa", "The goal of life."),
    ],
)
def test_another_or_no_place_is_not_a_match(glossary, place, text):
    assert not mentions(text, spellings(place, glossary, None))


def test_the_baserow_aliases_of_a_place_count(glossary, reference):
    # "Praha" is a spelling of Prague in the place_country table of the test data
    assert mentions("A class in Praha.", spellings("Prague", glossary, reference))


def test_the_review_reason_is_gone_for_a_diacritic_spelling(glossary):
    problems: list[str] = []
    facts = {"place": "Vrindavan", "year": "2013"}
    facts["place_spellings"] = spellings("Vrindavan", glossary, None)
    check_facts("Given in Vṛndāvana on 2 July 2013.", facts, problems)
    assert not problems
    check_facts("Given in Mumbai on 2 July 2013.", facts, problems)
    assert problems == ["The description does not mention the place (Vrindavan)"]
