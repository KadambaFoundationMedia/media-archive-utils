"""All the verses of a book, fetched once from vedabase.io into the cache, so a recording can be
matched to a verse by what is said (decided 2026-12-05, after a class on BG 6.5 with no
announcement of the book).

Fetching is as polite as for single verses (one page per `vedabase_delay_s`, 3 s by default), so
Bhagavad-gita (700 verses) takes about 35 minutes once. The command is `mam vedabase-corpus bg`;
it can be stopped and run again, pages already cached are skipped.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from sqlalchemy import select

from mam.helpers.local_db import models as m
from mam.helpers.local_db.db import session_scope
from mam.helpers.vedabase.client import VedabaseClient
from mam.helpers.vedabase.parse import Verse
from mam.helpers.vedabase.refs import VerseRef

# verses per chapter (the numbers of the pages on vedabase.io; a verse inside a range such as
# 1.16-18 may have no page of its own and is then stored as missing)
BG_VERSES = [47, 72, 43, 42, 29, 47, 30, 28, 34, 42, 55, 20, 35, 27, 20, 24, 28, 78]
PATH_RE = re.compile(r"/library/(?P<book>bg|sb|cc)/(?P<rest>(?:[a-z]+/)?\d+(?:/\d+)*)/?$")


def book_refs(book: str) -> list[VerseRef]:
    """Every verse reference of a book we know the size of (only BG)."""
    if book.upper() != "BG":
        raise ValueError("Only Bhagavad-gita (BG) has a verse list; other books use what is cached")
    return [
        VerseRef("BG", (chapter, verse))
        for chapter, count in enumerate(BG_VERSES, start=1)
        for verse in range(1, count + 1)
    ]


def fetch_book(
    client: VedabaseClient,
    book: str,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    """Fetch (or find cached) every verse page of the book; returns how many pages exist."""
    refs = book_refs(book)
    found = 0
    for i, ref in enumerate(refs, start=1):
        if client.fetch(ref) is not None:
            found += 1
        if progress:
            progress(i, len(refs))
    return found


def _ref_from_url(url: str) -> VerseRef | None:
    match = PATH_RE.search(url)
    if not match:
        return None
    parts = match.group("rest").split("/")
    lila = None
    if parts and parts[0] in ("adi", "madhya", "antya"):
        lila, parts = parts[0].capitalize(), parts[1:]
    try:
        return VerseRef(match.group("book").upper(), tuple(int(p) for p in parts), lila)
    except ValueError:
        return None


def cached_verses(book: str | None = None) -> list[tuple[VerseRef, Verse]]:
    """Every verse page that is in the cache (optionally of one book)."""
    out: list[tuple[VerseRef, Verse]] = []
    with session_scope() as session:
        stmt = select(m.VedabaseCache).where(m.VedabaseCache.status == 200)
        if book:
            stmt = stmt.where(m.VedabaseCache.url.like(f"%/library/{book.lower()}/%"))
        for row in session.scalars(stmt):
            ref = _ref_from_url(row.url)
            if ref is not None and row.data:
                out.append((ref, Verse.from_dict(row.data)))
    return out
