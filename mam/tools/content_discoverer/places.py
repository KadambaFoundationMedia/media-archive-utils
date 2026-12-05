"""Does a text name the recording's place, however it is spelled?

The filename says `Vrindavan`; the description, following vedabase.io, writes `Vṛndāvana`.
Both are compared as they sound (diacritics and the common transliteration differences
ignored), and the other spellings of the place count too: those of the Sanskrit glossary and
the aliases of the Baserow `place_country` table.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from mam.helpers.transcriber.glossary import Glossary, split_source

# IAST letters that are written with two letters in ordinary English
_IAST = str.maketrans({"ṛ": "ri", "ṝ": "ri", "ś": "sh", "ṣ": "sh"})
MAX_PARTS = 3  # `Maya pur` and `Mayapur` are the same place


def _word_key(word: str) -> str:
    key = word.replace("sh", "s").replace("w", "v").replace("ri", "r")
    key = re.sub(r"(.)\1", r"\1", key)  # doubled letters
    return key[:-1] if len(key) > 4 and key.endswith("a") else key  # Vrindavana, Vrindavan


def sound_words(text: str) -> list[str]:
    """The words of `text` as they sound: lower case, no diacritics."""
    text = unicodedata.normalize("NFC", text.lower()).translate(_IAST)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return [_word_key(w) for w in re.findall(r"[a-z0-9]+", text)]


def _key(text: str) -> str:
    return "".join(w for w in sound_words(text) if w != "iskcon")


def spellings(place: str, glossary: Glossary | None, reference: Any) -> list[str]:
    """The place itself and its other spellings."""
    found = [place]
    wanted = _key(place)
    if glossary is not None:
        for entry in glossary.entries:
            names = [*split_source(entry.get("source") or ""), *(entry.get("variants") or [])]
            if any(_key(name) == wanted for name in names):
                found.extend(names)
    if reference is not None:
        for alias, known in reference.places.items():
            if _key(known.name) == wanted:
                found.append(alias)
    return list(dict.fromkeys(found))


def mentions(text: str, names: list[str]) -> bool:
    """True when one of the spellings stands in the text as a word or words of its own."""
    words = sound_words(text)
    wanted = {_key(name) for name in names} - {""}
    longest = max((len(sound_words(n)) for n in names), default=1) + MAX_PARTS - 1
    return any(
        "".join(words[start : start + size]) in wanted
        for size in range(1, longest + 1)
        for start in range(len(words) - size + 1)
    )
