"""The Baserow `title` of a recording (tools/renamer/SPECS.md, "Baserow title").

The title is the type, then the content discoverer's title: `SB 3.6.6 - Why we need
institution and culture`. A recording without a title yet has only the type (`SB 3.6.6`).
A kirtan split off a class is `Jaya-radha-madhava - Class on SB 3.6.6` (decided 2026-11-29).
"""

from __future__ import annotations

import re
from typing import Any

from mam.tools.renamer.parse import find_verse

SEPARATOR = " - "
# Words that only describe the type of a recording; a title made of nothing else is still empty.
_FILLER = {"class", "lecture", "lekce", "lezing", "vortrag"}


def build_title(verse_readable: str | None, words: list[str] | str) -> str:
    """`SB 3.6.6 - Title words`, `SB 3.6.6` or `Title words`."""
    text = words if isinstance(words, str) else " ".join(words)
    text = text.strip()
    if verse_readable and text:
        return f"{verse_readable}{SEPARATOR}{text}"
    return verse_readable or text


def title_from_what(what: str | None) -> str | None:
    """The title that goes with a WHAT such as `SB-9-20-20-Dont-waste-time`."""
    if not what:
        return None
    verse = find_verse(what)
    if verse and verse.numbers:
        rest = what.replace(verse.code, "", 1).strip("-_ ")
        return build_title(verse.readable, rest.replace("-", " "))
    return what.replace("-", " ")


def kirtan_title(mantra: str, class_what: str | None) -> str:
    """`Jaya-radha-madhava - Class on SB 3.6.6`: the mantra alone would be the same title on
    every kirtan, so the title says which class it was sung before."""
    verse = find_verse(class_what or "")
    if verse and verse.numbers:
        return f"{mantra}{SEPARATOR}Class on {verse.readable}"
    return mantra


def strip_combination(what: str | None, matcher: Any) -> str | None:
    """`what` without a "with <kirtan>" phrase (`SB-1-19-31-with-Radha-Madhava` gives
    `SB-1-19-31`; `with-Radha-Madhava` alone gives an empty string). None: no such phrase."""
    from mam.tools.kirtan_splitter.phrases import strip_combination as strip

    return strip(what, matcher)


def is_generic_title(old: Any, matcher: Any) -> bool:
    """True when an existing Baserow title says only the type: nothing, a verse, a verse with
    `class`, or a verse with a "with <kirtan>" phrase. Such a title may be completed with the
    content discoverer's title; a title that says more is a person's and stays."""
    if not isinstance(old, str) or not old.strip():
        return True
    text = old.strip()
    verse = find_verse(text)
    if verse and verse.numbers:
        # `SB 3.6.6 ...` or `... SB 3.6.6`: look at what is left around the verse
        text = (text[: verse.start] + " " + text[verse.end :]).strip()
    words = [w for w in re.split(r"[\s\-_,/]+", text) if w]
    stripped = strip_combination("-".join(words), matcher)
    if stripped is not None:
        words = [w for w in stripped.split("-") if w]
    return all(w.lower() in _FILLER for w in words)
