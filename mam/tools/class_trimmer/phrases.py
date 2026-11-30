"""Phrases the speaker says at the edges of the sections (recording-common-phrases.md).

Whisper spells Sanskrit by ear, so the phrases are matched on normalised text (no case,
diacritics or punctuation) and on word stems, never on exact wording.
"""

from __future__ import annotations

import re

from mam.tools.class_discoverer.match import normalize_words

# "Om namo bhagavate vasudevaya" before an SB/BG class, "Jaya jaya sri caitanya" before a CC class
_INTRO = [
    re.compile(r"\bnamo\s+bhagavate\b"),
    re.compile(r"\bom\s+nam[oa]h?a?\b"),
    re.compile(r"\bnam[oa]h?a?\s+bh"),
    re.compile(r"\bjaya\s+jaya\s+s[hr]?[ri]+\s+[ck]h?[ae]?i?tanya\b"),
    re.compile(r"\bjaya\s+jaya\s+sri\b"),
]
# "Om ajnana timirandhasya jnananjana salakaya caksur unmilitam yena tasmai sri gurave namah"
_OBLATION_STRONG = ("timir", "timr", "unmil", "jnananjana", "salak", "andhasya", "tasmai sri")
_OBLATION_WEAK = (
    "ajnan",
    "agnan",
    "gurave",
    "caksu",
    "chaksu",
    "chakshu",
    "shaksu",
    "tasmay",
    "kasmai",
    "kasmay",
    "mano bhistam",
    "rupa kadam",
)
# the speaker says which verse it is: "first canto, chapter nine, text thirty-one"
_VERSE_WORDS = re.compile(r"\b(canto|chapter|text|verse|lila|lila)\b|\d")


def _joined(text: str) -> str:
    return " ".join(normalize_words(text))


def is_intro_mantra(text: str) -> bool:
    joined = _joined(text)
    return any(p.search(joined) for p in _INTRO)


def is_oblation(text: str) -> bool:
    joined = _joined(text)
    if any(stem in joined for stem in _OBLATION_STRONG):
        return True
    return sum(stem in joined for stem in _OBLATION_WEAK) >= 2


def mentions_verse_numbers(text: str) -> bool:
    return bool(_VERSE_WORDS.search(_joined(text)))


def says_translation(text: str) -> bool:
    """The speaker announcing the English translation (the word on its own or first)."""
    words = normalize_words(text)
    return bool(words) and words[0] == "translation"
