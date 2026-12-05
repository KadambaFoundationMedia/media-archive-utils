"""Verses from Prabhupada's books as EPUB files, read once into the verse cache (decided
2026-12-05, Edwin: "I downloaded all the books from Srila Prabhupada as epub"), so a recording
can be matched to a verse by what is said without crawling vedabase.io.

The books folder is private (never committed). Every verse page of an EPUB is an `.xhtml`
section `verse-page` with a heading `6.5` (BG), `3.1.1` (SB) or `madhya.1.1` (CC), the Sanskrit
verse, the synonyms, the translation and the purport. A range (`1.16-18`) is stored under its
first verse. Verses already in the cache (fetched from vedabase.io) are kept.
"""

from __future__ import annotations

import logging
import re
import zipfile
from collections.abc import Callable, Iterator
from html.parser import HTMLParser
from pathlib import Path

from mam.helpers.local_db import models as m
from mam.helpers.local_db.db import session_scope
from mam.helpers.vedabase.parse import Verse
from mam.helpers.vedabase.refs import LENGTH, LILAS, VerseRef

log = logging.getLogger(__name__)
SECTIONS = {
    "sanskrit-verse": "verse",
    "synonyms-section": "synonyms",
    "translation-section": "translation",
    "purport-section": "purport",
    "verse-heading": "heading",
}
HEADING_RE = re.compile(
    r"^\s*(?:(?P<lila>adi|madhya|antya)[.\s-]+)?(?P<nums>\d+(?:\.\d+)+)(?:\s*[-–]\s*(?P<end>\d+))?\s*$",
    re.I,
)
LABEL_RE = re.compile(r"^\s*translation\s*[:.\-—]*\s*", re.I)  # the section label
VOID = {"br", "hr", "img", "meta", "link", "input"}


class _Page(HTMLParser):
    """Collects the text of each verse page, by section."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pages: list[dict[str, list]] = []
        self._stack: list[tuple[str, set[str]]] = []

    def _bucket(self) -> str | None:
        for _, classes in reversed(self._stack):
            for name, bucket in SECTIONS.items():
                if name in classes:
                    return bucket
        return None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        classes = set((dict(attrs).get("class") or "").split())
        if tag == "br":
            self._text("\n")
            return
        if tag in VOID:
            return
        if "verse-page" in classes:
            self.pages.append(
                {"heading": [], "verse": [], "synonyms": [], "translation": [], "purport": []}
            )
        self._stack.append((tag, classes))
        if tag in ("blockquote", "p") and self._bucket() == "verse":
            self.pages[-1]["verse"].append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                del self._stack[i:]
                break
        if tag in ("p", "blockquote", "div") and self._bucket() in ("translation", "purport"):
            self._text("\n")

    def handle_data(self, data: str) -> None:
        self._text(data, emphasis=any(t == "em" for t, _ in self._stack))

    def _text(self, text: str, emphasis: bool = False) -> None:
        bucket = self._bucket()
        if not self.pages or bucket is None:
            return
        if bucket == "synonyms":
            self.pages[-1]["synonyms"].append((emphasis, text))
        else:
            self.pages[-1][bucket].append(text)


def _clean(text: str) -> str:
    return re.sub(r"[ \t]+", " ", text.replace("\\", "")).strip()


def _synonyms(parts: list[tuple[bool, str]]) -> list[list[str]]:
    """[[sanskrit, english], ...] from `<em>word</em>—meaning;` runs."""
    out: list[list[str]] = []
    word: list[str] = []
    meaning: list[str] = []
    for emphasis, text in parts:
        if emphasis:
            if meaning and word:
                out.append([_clean("".join(word)), _clean("".join(meaning)).strip("—-;, ")])
                word, meaning = [], []
            word.append(text)
        elif word:
            meaning.append(text)
    if word:
        out.append([_clean("".join(word)), _clean("".join(meaning)).strip("—-;, ")])
    return [pair for pair in out if pair[0]]


def parse_heading(book: str, heading: str) -> VerseRef | None:
    """'6.5' (BG), '3.1.1' (SB), 'madhya.1.1' (CC), with a range end '1.16-18'."""
    match = HEADING_RE.match(heading.replace("\n", " "))
    if not match:
        return None
    nums = tuple(int(n) for n in match.group("nums").split("."))
    lila = match.group("lila")
    if book == "CC":
        if lila is None:
            return None
        lila = lila.capitalize()
    elif lila is not None:
        return None
    if len(nums) != LENGTH[book]:
        return None
    return VerseRef(book, nums, lila)


def book_of(path: Path) -> str | None:
    name = path.name.lower()
    if name == "bg.epub":
        return "BG"
    if name.startswith("sb-canto-") and name.endswith(".epub"):
        return "SB"
    if name.startswith("cc-") and name.endswith(".epub"):
        return "CC"
    return None


def read_verses(epub: Path, book: str) -> Iterator[tuple[VerseRef, Verse]]:
    with zipfile.ZipFile(epub) as zf:
        names = sorted(n for n in zf.namelist() if n.lower().endswith((".xhtml", ".html")))
        for name in names:
            page = _Page()
            page.feed(zf.read(name).decode("utf-8", "replace"))
            for raw in page.pages:
                heading = _clean("".join(raw["heading"]))
                ref = parse_heading(book, heading)
                if ref is None:
                    continue
                groups = [g for g in "".join(raw["verse"]).split("\n\n") if g.strip()]
                deva = [g for g in groups if re.search(r"[ऀ-ॿ]", g)]
                roman = [g for g in groups if g not in deva]
                translation = LABEL_RE.sub("", _clean(" ".join(raw["translation"]))).strip()
                if not translation:
                    continue
                yield (
                    ref,
                    Verse(
                        heading=heading,
                        devanagari="\n".join(_clean(g) for g in deva),
                        transliteration="\n".join(
                            _clean(line) for g in roman for line in g.splitlines() if line.strip()
                        ),
                        synonyms=_synonyms(raw["synonyms"]),
                        translation=translation,
                        purport=_clean("".join(raw["purport"])),
                    ),
                )


def import_books(
    folder: Path,
    base_url: str = "https://vedabase.io",
    progress: Callable[[str, int], None] | None = None,
) -> dict[str, int]:
    """Read bg.epub, sb-canto-*.epub and cc-*.epub of the folder into the verse cache; returns
    the verses stored per book. Verses that are already cached are left as they are."""
    counts: dict[str, int] = {"BG": 0, "SB": 0, "CC": 0}
    for epub in sorted(folder.glob("*.epub")):
        book = book_of(epub)
        if book is None:
            continue
        stored = 0
        with session_scope() as session:
            for ref, verse in read_verses(epub, book):
                url = base_url.rstrip("/") + ref.path
                row = session.get(m.VedabaseCache, url)
                if row is None:
                    session.add(m.VedabaseCache(url=url, status=200, data=verse.to_dict()))
                    stored += 1
                elif row.status != 200:  # a range has no page of its own: vedabase.io said 404
                    row.status, row.data = 200, verse.to_dict()
                    stored += 1
        counts[book] += stored
        log.info("%s: %d verses stored", epub.name, stored)
        if progress:
            progress(epub.name, stored)
    return counts


__all__ = ["LILAS", "import_books", "read_verses", "parse_heading", "book_of"]
