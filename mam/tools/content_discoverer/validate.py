"""Checks on what the model wrote: the rules of tools/content-discoverer/SPECS.md."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

MAX_TOPICS = 5
MAX_TOPIC_WORDS = 2
MAX_TITLE_WORDS = 6  # content words (nouns, verbs, adjectives); small words do not count
MAX_TITLE_TOTAL = 9  # all words, small words included (decided 2026-11-30)
MAX_TITLE_CHARS = 56  # the whole filename stays between 25 and 128 characters


@dataclass
class Content:
    topics: list[str]
    title: str  # as written, for people
    title_words: str  # for the filename: Dont-waste-time
    description: str
    problems: list[str] = field(default_factory=list)  # needs a person: shown on review
    dropped: list[str] = field(default_factory=list)  # topics left out; no review (2026-11-29)


def clean_topic(raw: object) -> str:
    text = re.sub(r"[^\w\s'\-]", " ", str(raw or ""), flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip(" -'")


def broad_set(raw: str | None) -> frozenset[str]:
    """The themes that are too general (Settings: "Broad themes"), compared ignoring case and
    hyphens."""
    return frozenset(_fold(w) for w in (raw or "").split(",") if w.strip())


def _fold(text: str) -> str:
    return re.sub(r"[\s\-]+", " ", text.lower()).strip()


def check_topics(
    raw: object,
    problems: list[str],
    broad: frozenset[str] = frozenset(),
    dropped: list[str] | None = None,
) -> list[str]:
    """The usable topics. A topic that is left out (too long, too broad, too many) is written to
    `dropped` and needs no review; without `dropped` it is a problem (a person's edit)."""
    left_out = problems if dropped is None else dropped
    if not isinstance(raw, list):
        problems.append("The model gave no list of topics")
        return []
    topics: list[str] = []
    for item in raw:
        topic = clean_topic(item)
        if not topic:
            continue
        if len(topic.split()) > MAX_TOPIC_WORDS:
            left_out.append(
                f"Topic '{topic}' has more than {MAX_TOPIC_WORDS} words and was dropped"
            )
            continue
        if _fold(topic) in broad:
            left_out.append(f"Topic '{topic}' is on the broad themes list and was dropped")
            continue
        if topic.lower() not in {t.lower() for t in topics}:
            topics.append(topic)
    if len(topics) > MAX_TOPICS:
        left_out.append(f"{len(topics)} topics were given; the first {MAX_TOPICS} are kept")
        topics = topics[:MAX_TOPICS]
    return topics


# Title case (Chicago style, decided 2026-11-30): every word is capitalised except articles,
# coordinating conjunctions and prepositions; the first and the last word are always
# capitalised. Words that are often an adverb in a phrasal verb (up, off, out, over) are
# capitalised, so "Puffed Up with Pride" reads right.
SMALL_WORDS = frozenset(
    {
        *("a", "an", "the", "and", "but", "or", "nor", "for", "so", "yet"),
        *("as", "at", "by", "in", "of", "on", "to", "per", "via", "with", "from"),
        *("into", "onto", "upon", "about", "between", "through", "under", "after", "before"),
    }
)


def title_case(title: str) -> str:
    """`swollen ego clouds the mind` -> `Swollen Ego Clouds the Mind`. A word that already has a
    capital inside it (`ISKCON`, `McDonald`) is left as written."""
    words = title.split(" ")
    last = len(words) - 1
    out: list[str] = []
    for i, word in enumerate(words):
        if not word or any(c.isupper() for c in word[1:]):
            out.append(word)
            continue
        parts = word.split("-")
        fixed = []
        for part in parts:
            small = part.lower() in SMALL_WORDS and 0 < i < last and len(parts) == 1
            fixed.append(part.lower() if small else part[:1].upper() + part[1:])
        out.append("-".join(fixed))
    return " ".join(out)


def filename_words(title: str) -> str:
    """Title as it goes in a filename: ASCII words joined by hyphens (`Dont-waste-time`)."""
    ascii_title = (
        unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    ).replace("'", "")
    words = re.findall(r"[A-Za-z0-9]+", ascii_title)
    if words:  # the first word always starts with a capital
        words[0] = words[0][:1].upper() + words[0][1:]
    return "-".join(words)


def content_words(title: str) -> int:
    """Words that count towards the length: not articles, conjunctions and prepositions."""
    return sum(1 for w in title.split() if w.lower().strip(".,!?") not in SMALL_WORDS)


def too_long(title: str) -> bool:
    return (
        content_words(title) > MAX_TITLE_WORDS
        or len(title.split()) > MAX_TITLE_TOTAL
        or len(filename_words(title)) > MAX_TITLE_CHARS
    )


def title_fits(raw: object) -> bool:
    """The title is short enough for a filename: at most 6 content words (small words such as
    "the", "a", "for" are free), 9 words in all and 56 characters."""
    title = re.sub(r"\s+", " ", str(raw or "")).strip().strip("\"'“”")
    return not too_long(title)


def check_title(raw: object, problems: list[str]) -> tuple[str, str]:
    title = re.sub(r"\s+", " ", str(raw or "")).strip().strip("\"'“”")
    if not title:
        problems.append("The model gave no title")
        return "", ""
    title = title_case(title)
    words = filename_words(title)
    if too_long(title):
        problems.append(f"The title '{title}' is too long for a filename")
        kept = words.split("-")[:MAX_TITLE_TOTAL]
        while kept and len("-".join(kept)) > MAX_TITLE_CHARS:
            kept.pop()
        words = "-".join(kept)
    return title, words


def check_description(raw: object, problems: list[str]) -> str:
    text = str(raw or "").replace("\r\n", "\n").strip()
    paragraphs = [
        re.sub(r"[ \t]+", " ", p).strip() for p in re.split(r"\n\s*\n", text) if p.strip()
    ]
    if not paragraphs:
        problems.append("The model gave no description")
        return ""
    if not 2 <= len(paragraphs) <= 3:
        problems.append(f"The description has {len(paragraphs)} paragraph(s); 2 or 3 are wanted")
    return "\n\n".join(paragraphs)


def _place_key(text: str) -> str:
    """A place spelling reduced for comparing: no diacritics, no case, `ri` as `r` (Vṛndāvana
    and Vrindavan both give `vrndavan`), hyphens as spaces."""
    plain = "".join(
        c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c)
    )
    plain = re.sub(r"[\s\-_.,]+", " ", plain).strip()
    plain = re.sub(r"ri(?=[^aeiou ]|\b)", "r", plain)
    return plain.rstrip("aeiou") if len(plain) > 4 else plain


def place_mentioned(description: str, place: str, aliases: list[str] | None = None) -> bool:
    """The description names the place, its aliases or a spelling variant of them, ignoring
    diacritics (vedabase writes `Vṛndāvana` for `Vrindavan`)."""
    text = _place_key(description)
    for name in [place, *(aliases or [])]:
        key = _place_key(name)
        if key and key in text:
            return True
    return False


def check_facts(description: str, facts: dict[str, str], problems: list[str]) -> None:
    """The description names the recording's place and year when they are known."""
    place = facts.get("place")
    aliases = [a for a in (facts.get("place_aliases") or "").split("|") if a]
    if place and not place_mentioned(description, place, aliases):
        problems.append(f"The description does not mention the place ({place})")
    year = facts.get("year")
    if year and year not in description:
        problems.append(f"The description does not mention the year ({year})")


def check(
    data: dict, broad: frozenset[str] = frozenset(), facts: dict[str, str] | None = None
) -> Content:
    problems: list[str] = []
    dropped: list[str] = []
    topics = check_topics(data.get("topics"), problems, broad, dropped)
    if not topics:
        problems.append("No usable topic")
    title, words = check_title(data.get("title"), problems)
    description = check_description(data.get("description"), problems)
    if description and facts:
        check_facts(description, facts, problems)
    return Content(topics, title, words, description, problems, dropped)


def footer(path: Path, today: date | None = None, custom: str = "") -> str:
    """The footer typed on the Settings page, else the text file; `{year}` (or `<current year>`,
    as the tool spec writes it) is the current year."""
    year = str((today or date.today()).year)
    text = custom.strip() or path.read_text(encoding="utf-8").strip()
    return text.replace("{year}", year).replace("<current year>", year)


def youtube_description(
    description: str, footer_path: Path, today: date | None = None, custom_footer: str = ""
) -> str:
    """The description followed by the footer (SPEC.md section 4: always, current year)."""
    return f"{description.strip()}\n\n{footer(footer_path, today, custom_footer)}"


def usable(content: Content) -> bool:
    """Enough to write: topics, a title and a description."""
    return bool(content.topics and content.title_words and content.description)
