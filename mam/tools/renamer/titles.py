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


def _place_words(place: str | None) -> str:
    return re.sub(r"^ISKCON-", "", (place or "").strip()).replace("-", " ").strip()


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def kirtan_tail(
    when: str | None, place: str | None, event: str | None = None, day: bool = True
) -> str:
    """What tells two recordings of one kind apart: the event, year and place with the day
    (`Janmastami 2015, Ljubljana (6 Sep)`, decided 2026-12-03), without an event the full date
    (`2015-09-06, Ljubljana`). `day=False` is the earlier form without the day."""
    when = (when or "").strip()
    full = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", when)
    if event:
        year = when[:4] if when[:4].isdigit() else ""
        head = " ".join(p for p in (event.replace("-", " "), year) if p)
        text = ", ".join(p for p in (head, _place_words(place)) if p)
        if day and full and 1 <= int(full[2]) <= 12:
            text += f" ({int(full[3])} {_MONTHS[int(full[2]) - 1]})"
        return text
    head = when if re.fullmatch(r"\d{4}-\d\d-\d\d", when) else ""
    return ", ".join(p for p in (head, _place_words(place)) if p)


def is_dated_title(
    old: Any, category: str | None, when: str | None, place: str | None, cc: str | None = None
) -> bool:
    """`Kirtan - 2015-09-06 Ljubljana`: exactly the date-and-place title the portal writes for
    this recording when it knows no event, so a title with the event may replace it."""
    if not isinstance(old, str) or not category or not re.match(r"\d{4}-\d\d-\d\d$", when or ""):
        return False
    words = _place_words(place)
    places = [words, f"{words} {cc}"] if words and cc else [words]
    forms = {f"{category}{SEPARATOR}{when}{sep}{p}".strip() for p in places for sep in (" ", ", ")}
    return old.strip() in forms


def kirtan_title(mantra: str, class_what: str | None, fallback: str | None = None) -> str:
    """`Jaya-radha-madhava - Class on SB 3.6.6`: the mantra alone would be the same title on
    every kirtan, so the title says which class it was sung before. Without a verse the
    `fallback` (`kirtan_tail`) does it (decided 2026-12-03)."""
    verse = find_verse(class_what or "")
    if verse and verse.numbers:
        return f"{mantra}{SEPARATOR}Class on {verse.readable}"
    if fallback:
        return f"{mantra}{SEPARATOR}{fallback}"
    return mantra


def kirtan_recording_title(proposal: Any, ref: Any, event_hint: str | None = None) -> str | None:
    """`Kirtan - Janmastami 2015, Ljubljana`: the title of a kirtan recording without a verse
    (decided 2026-12-03). The type alone (`Kirtan`) would be the same title on every kirtan, so
    the event, the year and the place follow it. The event is the words of the WHAT that are not
    the type (`Radhastami-Bhajanas`), else the event a parent folder names (`JANMASTAMI
    LJUBLJANA 2015`), else `event_hint` (the category a kirtan recording had before it was
    filed under Kirtan); without an event the date is used. None when the recording is not a
    kirtan recording, has a verse, or has a title of its own (a matched row's title counts,
    unless it is only the type, or the date title the portal wrote)."""
    category = getattr(proposal, "category", None)
    if not ref.matcher.is_kirtan(category) or getattr(proposal, "verse_tag", None):
        return None
    what = getattr(proposal, "what", None) or ""
    title = getattr(proposal, "title", None)
    when = str(getattr(proposal, "when", "") or "")
    place = getattr(proposal, "place_name", None) or getattr(proposal, "place", None)
    if find_verse(what):
        return None
    words = []
    for word in [w for w in re.split(r"[-_\s]+", what) if w]:
        hit = ref.matcher.match(word)
        if hit and hit.category.kind == "kirtan":
            continue
        words.append(word)
    event = " ".join(words) or getattr(proposal, "event", None)
    if not event and event_hint and not ref.matcher.is_kirtan(event_hint):
        event = event_hint
    tail = kirtan_tail(when, place, event)
    if not (
        is_placeholder_title(title, getattr(proposal, "original_path", None), ref.matcher)
        or (title or "").strip() == (title_from_what(what) or "")
        or is_dated_title(title, category, when, place, getattr(proposal, "cc", None))
        or (title or "").strip() == f"{category}{SEPARATOR}{kirtan_tail(when, place, event, False)}"
    ):
        return None  # a person's title stands
    return f"{category}{SEPARATOR}{tail}" if tail else None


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
    if matcher is not None and matcher.is_kirtan("-".join(words)) and not verse:
        return True  # only the kirtan type (`Kirtan`, `Jaya-radha-madhava`): says nothing yet
    stripped = strip_combination("-".join(words), matcher)
    if stripped is not None:
        words = [w for w in stripped.split("-") if w]
    return all(w.lower() in _FILLER for w in words)


def is_placeholder_title(old: Any, original_path: str | None, matcher: Any) -> bool:
    """A title nobody wrote: empty, only the type (`is_generic_title`), or the original file's
    name without extension, which the Renamer uses while the name has no WHAT
    (`2008-01-04-2`). Such a title is never treated as a person's choice (decided 2026-11-29)."""
    return is_generic_title(old, matcher) or is_stem_title(old, original_path)


def differs_only_in_separator(old: Any, new: Any) -> bool:
    """`SB 3.6.6 Why we need culture` and `SB 3.6.6 - Why we need culture`: the same words with
    another (or no) separator. Such an old title is a spelling of ours, so it is corrected."""
    if not isinstance(old, str) or not isinstance(new, str) or old.strip() == new.strip():
        return False

    def words(text: str) -> list[str]:
        return [w for w in re.split(r"[\s\-_,:;/]+", text.lower()) if w]

    return bool(words(new)) and words(old) == words(new)


def is_stem_title(old: Any, original_path: str | None) -> bool:
    """The title is the original file's name without extension (the Renamer's fallback while
    the name has no WHAT): nobody chose it, even when a person approved the form it was in."""
    if not original_path or not isinstance(old, str):
        return False
    stem = original_path.replace("\\", "/").rsplit("/", 1)[-1].rpartition(".")[0]
    return bool(stem) and old.strip() == stem
