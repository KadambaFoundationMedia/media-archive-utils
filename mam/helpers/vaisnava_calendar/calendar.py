"""Parse the Vaisnava calendar export and look up events by date."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

# Entries of the export that are not festivals or events: fasting notes and break-fast times.
NOISE = re.compile(
    r"^(break fast|\(|fast(ing)? (today|till|for)|fasting|trisprsa|return ratha)", re.IGNORECASE
)


@dataclass(frozen=True)
class Event:
    day: date
    name: str


def _unescape(text: str) -> str:
    return text.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ").replace("\\\\", "\\")


def parse_ics(text: str) -> list[Event]:
    """The all-day events of an iCalendar file, without the fasting and break-fast notes."""
    text = re.sub(r"\r?\n[ \t]", "", text)  # unfold continuation lines
    events: list[Event] = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        start = re.search(r"^DTSTART[^:\n]*:(\d{4})(\d{2})(\d{2})", block, re.M)
        summary = re.search(r"^SUMMARY[^:\n]*:(.*)$", block, re.M)
        if not start or not summary:
            continue
        name = _unescape(summary.group(1)).strip()
        if not name or NOISE.match(name):
            continue
        try:
            events.append(Event(date(*(int(g) for g in start.groups())), name))
        except ValueError:
            log.warning("Vaisnava calendar: bad date in %r", block[:80])
    return events


class VaisnavaCalendar:
    def __init__(self, events: list[Event]) -> None:
        self._by_day: dict[date, list[Event]] = defaultdict(list)
        for event in events:
            if event not in self._by_day[event.day]:
                self._by_day[event.day].append(event)
        days = sorted(self._by_day)
        self.first = days[0] if days else None
        self.last = days[-1] if days else None

    def __len__(self) -> int:
        return sum(len(v) for v in self._by_day.values())

    def covers(self, day: date) -> bool:
        """True when the calendar spans this date (earlier recordings have no data)."""
        return bool(self.first and self.last and self.first <= day <= self.last)

    def all_events(self) -> list[tuple[date, Event]]:
        return [(day, e) for day, events in self._by_day.items() for e in events]

    def events_on(self, day: date) -> list[Event]:
        return list(self._by_day.get(day, ()))


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> VaisnavaCalendar:
    return VaisnavaCalendar(parse_ics(Path(path).read_text(encoding="utf-8")))


def load_calendar(path: Path) -> VaisnavaCalendar:
    """The calendar from `path` (cached until the file changes); empty when it is missing."""
    try:
        return _load(str(path), path.stat().st_mtime)
    except OSError:
        log.warning("Vaisnava calendar not found: %s", path)
        return VaisnavaCalendar([])
