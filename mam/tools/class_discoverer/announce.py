"""Find the verse the speaker announces: 'Srimad-Bhagavatam, first canto, chapter nineteen,
text thirty-one' or 'Bhagavad-gita as it is, chapter 2, text 51'.

Rules only (decided 2026-11-21): the transcript is searched for a book name and the numbers
around it. Every announcement found is a candidate with its time and an excerpt; vedabase.io
confirms the best one (`match.py`).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any

from mam.helpers.transcriber import Transcript
from mam.helpers.vedabase import VerseRef
from mam.tools.class_discoverer.numbers import ORDINALS, parse_number, tokenize

BOOKS = {
    "BG": re.compile(r"bh?agavad[\s\-]?g[iī]t[aā]|\bgita\b|\bb\.?\s?g\b"),
    "SB": re.compile(
        r"bh[aā]gavatam|bh[aā]gavata\b|bhagavatham|\bs\.?\s?b\b|\bcanto\b|\bkant[ao]m?\b"
    ),
    "CC": re.compile(
        r"cait?anya[\s\-]?carit[aā]m[rṛ]?ta|chaitanya[\s\-]?charit|\bc\.?\s?c\b"
        r"|\b(?:adi|madhya|antya)[\s\-]?l[iī]l[aā]"
    ),
}
# Whisper writes the canto as 'canto', 'kanto', 'kanchu', 'kantam'...
CANTO_WORDS = {"canto", "cantos", "kanto", "kanta", "kantam", "kanchu", "cantu", "kandha"}
# Extra words for chapter and text in other languages (Settings page, Advanced block).
EXTRA_WORDS: dict[str, set[str]] = {"chapter": set(), "verse": set()}


def set_extra_words(chapter: str = "", verse: str = "") -> None:
    """Words (comma separated, lower-cased) that count like 'chapter' and 'text'."""
    for key, text in (("chapter", chapter), ("verse", verse)):
        EXTRA_WORDS[key] = {w.strip().lower() for w in text.split(",") if w.strip()}


LILA_RE = re.compile(r"\b(adi|madhya|antya)\b")
# 'the 14th chapter, ... text 22' is read as 'chapter 14, ... text 22'
ORDINAL_PART_RE = re.compile(r"\b(\d{1,3})(?:st|nd|rd|th)[\s\-]+(chapter|canto|kanto)\b", re.I)
NOISE = {"number", "no", "the", "is", "it", "its", "of", "in"}


ANNOUNCE_WINDOW_S = 600.0  # the verse is announced at the beginning of the class
MARKER_RE = re.compile(r"^\W*(translation|purport|synonyms)\W*$", re.IGNORECASE)


def is_section_marker(text: str) -> bool:
    """The speaker announcing a part of the verse ('Translation', 'Purport', 'Synonyms')."""
    return bool(MARKER_RE.match(text.strip()))


@dataclass
class Announcement:
    book: str
    ref: VerseRef | None  # complete reference, else None
    partial: dict[str, Any]
    start: float  # seconds of the segment where it was heard
    excerpt: str
    issue: str | None = None  # why it is not usable (e.g. an incomplete reference)
    quoted: bool = False  # a verse quoted in the purport, not the verse of the class

    def to_dict(self) -> dict[str, Any]:
        return {
            "book": self.book,
            "what": self.ref.what if self.ref else None,
            "tag": self.ref.tag if self.ref else None,
            "partial": self.partial,
            "start": self.start,
            "excerpt": self.excerpt,
            "issue": self.issue,
            "quoted": self.quoted,
        }


def _numbers_after(tokens: list[str], keywords: set[str]) -> list[tuple[str, int, int]]:
    """(keyword, value, position) for each 'chapter 2', 'text fifty one', 'first canto'."""
    found = []
    for i, tok in enumerate(tokens):
        if tok not in keywords:
            continue
        j = i + 1
        while j < len(tokens) and tokens[j] in NOISE:
            j += 1
        # 'the third canto, first chapter': the ordinal before a keyword is its number, unless
        # that word follows another keyword ('chapter first text ...')
        before = tokens[i - 1] if i > 0 else ""
        after_keyword = i > 1 and tokens[i - 2] in keywords
        if before in ORDINALS and not after_keyword:
            found.append((tok, ORDINALS[before], i))
            continue
        number = parse_number(tokens, j)
        if number is not None:
            found.append((tok, number[0], i))
        elif before in ORDINALS:  # 'first canto'
            found.append((tok, ORDINALS[before], i))
        elif i > 0 and tok in CANTO_WORDS and tokens[i - 1].isdigit():  # '3rd kanto'
            found.append((tok, int(tokens[i - 1]), i))
    return found


def _range_end(tokens: list[str], keyword_pos: int, first: int) -> int | None:
    j = keyword_pos + 1
    while j < len(tokens) and tokens[j] in NOISE:
        j += 1
    number = parse_number(tokens, j)
    if number is None:
        return None
    k = number[1]
    if k < len(tokens) and tokens[k] in ("to", "through", "thru", "till", "until", "and"):
        end = parse_number(tokens, k + 1)
        if end and end[0] > first:
            return end[0]
    return None


def read_window(book: str, text: str) -> tuple[VerseRef | None, dict[str, Any], str | None]:
    """The verse numbers spoken around a book name: (complete ref, what was heard, issue)."""
    tokens = tokenize(ORDINAL_PART_RE.sub(r"\2 \1", text))
    lower = text.lower()
    heard: dict[str, Any] = {}
    # 'Bhagavad-gita 2.51' / 'SB 3.6.6' written as digits
    dotted = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){1,3})\b", lower)
    if dotted:
        heard["dotted"] = dotted.group(1)
    canto_words = CANTO_WORDS
    chapter_words = {"chapter"} | EXTRA_WORDS["chapter"]
    keywords = (
        canto_words | chapter_words | {"text", "texts", "verse", "verses"} | EXTRA_WORDS["verse"]
    )
    kw = _numbers_after(tokens, keywords)
    values: dict[str, int] = {}  # the last number said for each part: a correction wins
    firsts: dict[str, int] = {}  # the first number said, kept as the alternative
    ends: dict[str, int | None] = {}
    for word, value, pos in kw:
        key = "canto" if word in canto_words else "chapter" if word in chapter_words else "verse"
        firsts.setdefault(key, value)
        values[key] = value
        if key == "verse":
            ends[key] = _range_end(tokens, pos, value)
    heard.update(values)
    lila = LILA_RE.search(lower)
    if lila:
        heard["lila"] = lila.group(1).capitalize()

    def numbers(parts: dict[str, int]) -> list[int]:
        if book == "BG":
            if "chapter" in parts and "verse" in parts:
                return [parts["chapter"], parts["verse"]]
            if dotted and dotted.group(1).count(".") == 1:
                return [int(n) for n in dotted.group(1).split(".")]
        elif book == "SB":
            if {"canto", "chapter", "verse"} <= parts.keys():
                return [parts["canto"], parts["chapter"], parts["verse"]]
            if dotted and dotted.group(1).count(".") == 2:
                return [int(n) for n in dotted.group(1).split(".")]
        else:
            lila_name = heard.get("lila")
            if lila_name and "chapter" in parts and "verse" in parts:
                return [parts["chapter"], parts["verse"]]
            if lila_name and dotted and dotted.group(1).count(".") == 1:
                return [int(n) for n in dotted.group(1).split(".")]
        return []

    nums = numbers(values)
    if not nums:
        return None, heard, "The announcement names no complete verse"
    end = ends.get("verse")
    lila_name = heard.get("lila") if book == "CC" else None
    ref = VerseRef(book, tuple(nums), lila_name, end)
    first = numbers(firsts)
    if first and first != nums:  # 'chapter 9 ... no, chapter 19': try the first reading too
        heard["alternatives"] = [VerseRef(book, tuple(first), lila_name, end).what]
    return ref, heard, None


def find_announcements(
    transcript: Transcript, *, max_seconds: float | None = None
) -> list[Announcement]:
    """Every place where the speaker names a book with verse numbers.

    A verse named after the speaker has started reading the translation or purport, or later
    than the first ten minutes, is a quotation inside the purport, not the verse of the class
    (seen on the 2008-01-04-2 sample): it is marked `quoted`.
    """
    segs = transcript.segments
    out: list[Announcement] = []
    marker_seen = False
    for i, seg in enumerate(segs):
        if max_seconds is not None and seg.start > max_seconds:
            break
        if is_section_marker(seg.text):
            marker_seen = True
            continue
        text = seg.text.lower()
        for book, pattern in BOOKS.items():
            match = pattern.search(text)
            if not match:
                continue
            # the numbers are spoken in the same segment or in the next 20 seconds, which also
            # holds a spoken correction ('Huh? No. ... Chapter 19')
            end = i + 1
            while end < len(segs) and end <= i + 8 and segs[end].start <= seg.start + 20:
                end += 1
            window = " ".join(s.text for s in segs[max(0, i - 1) : max(end, i + 3)])
            ref, heard, issue = read_window(book, window)
            quoted = ref is not None and (marker_seen or seg.start > ANNOUNCE_WINDOW_S)
            out.append(Announcement(book, ref, heard, seg.start, window[:300], issue, quoted))
    return out


BARE_SECONDS = 360.0  # a bare 'six five' is only believed near the start
BARE_FILLERS = {
    "ok", "okay", "so", "yes", "text", "texts", "verse", "chapter", "number", "and", "is", "it",
    "its", "the", "now", "then", "um", "uh", "yeah", "right", "alright", "again",
}  # fmt: skip


def bare_numbers(
    transcript: Transcript, file_ref: VerseRef, *, max_seconds: float = BARE_SECONDS
) -> list[Announcement]:
    """Verses the speaker names with the numbers only ('Ok, six five.'), in the book of the
    filename. Some speakers never say 'reading from ...' (decided 2026-12-05, after BG 6.5 was
    announced as 'six five' on a file named BG 14.6). The result is only a candidate: it
    counts when vedabase.io confirms it."""
    need = len(file_ref.numbers)
    out: list[Announcement] = []
    for seg in transcript.segments:
        if seg.start > max_seconds:
            break
        tokens = [t for t in tokenize(seg.text) if t not in BARE_FILLERS]
        values: list[int] = []
        i = 0
        while i < len(tokens):
            number = parse_number(tokens, i)
            if number is None:
                values = []
                break
            values.append(number[0])
            i = number[1]
        if len(values) != need or not all(0 < v < 1000 for v in values):
            continue
        ref = VerseRef(file_ref.book, tuple(values), file_ref.lila)
        out.append(
            Announcement(
                file_ref.book, ref, {"bare": True}, seg.start, seg.text.strip()[:300], None, False
            )
        )
    return out


def best_announcement(found: list[Announcement]) -> tuple[Announcement | None, Counter]:
    """The complete announcement heard most often (the earliest on a tie)."""
    complete = [a for a in found if a.ref is not None and not a.quoted]
    if not complete:
        return None, Counter()
    votes: Counter = Counter(a.ref.what for a in complete)  # type: ignore[union-attr]
    # a range and its first verse are the same verse: their mentions count together, and the
    # range is what the class is about ('22 to 25', afterwards 'text 22')
    ranges = [a for a in complete if a.ref.range_end is not None]  # type: ignore[union-attr]
    for r in {a.ref.what: a.ref for a in ranges}.values():  # type: ignore[union-attr]
        single = replace(r, range_end=None).what  # type: ignore[type-var]
        votes[r.what] += votes.pop(single, 0)  # type: ignore[union-attr]
    top = max(votes.values())
    for a in complete:
        if votes[a.ref.what] == top:  # type: ignore[union-attr]
            return a, votes
    return None, votes
