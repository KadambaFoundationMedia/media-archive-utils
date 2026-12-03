"""Times as a person types them in the review forms (shown as `hh:mm:ss.mmm`)."""

from __future__ import annotations

import re

from mam.errors import MamError

# `mm:ss:mmm` or `hh:mm:ss:mmm`: three digits after the last colon are milliseconds, since
# seconds never have three
_COLON_MS = re.compile(r"(\d+(?::\d{1,2}){1,2}):(\d{3})")
_TIME = re.compile(r"\d+(?::\d{1,2}){0,2}(?:\.\d+)?")


def parse_time(text: str) -> float:
    """`hh:mm:ss.mmm`, `mm:ss.mmm` or seconds, to seconds. A colon or comma before the
    milliseconds is accepted. Anything else is refused rather than guessed at: reading
    `00:01:31:575` as 1 h 40 min once cut away most of a class (2026-12-03)."""
    cleaned = text.strip().replace(",", ".")
    colon = _COLON_MS.fullmatch(cleaned)
    if colon:
        cleaned = f"{colon[1]}.{colon[2]}"
    if _TIME.fullmatch(cleaned):
        parts = [float(p) for p in cleaned.split(":")]
        if all(p < 60 for p in parts[1:]):  # only the first unit may run past 59
            seconds = 0.0
            for part in parts:
                seconds = seconds * 60 + part
            return seconds
    raise MamError(f"'{text.strip()}' is not a time. Use hh:mm:ss.mmm, e.g. 00:28:13.048")
