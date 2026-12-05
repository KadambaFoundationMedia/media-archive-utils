"""Times a person types (review forms): a mistyped format must never become another time."""

from __future__ import annotations

import pytest

from mam.errors import MamError
from mam.helpers.timecode import parse_time


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("00:01:31.575", 91.575),
        ("00:01:31:575", 91.575),  # a colon before the milliseconds (2026-12-03)
        ("00:01:31:576", 91.576),
        ("00:01:31,575", 91.575),
        ("28:19:891", 1699.891),  # minutes:seconds:milliseconds, as in the spec examples
        ("28:13.048", 1693.048),
        ("1:02:03", 3723.0),
        ("01:56:50.992", 7010.992),
        ("90.5", 90.5),
        (" 575 ", 575.0),
    ],
)
def test_reads_a_time(text, seconds):
    assert parse_time(text) == pytest.approx(seconds)


@pytest.mark.parametrize(
    "text",
    ["", "soon", "-5", "1:2:3:4", "00:01:31:57", "00:75:00", "00:01:99", "14:523:715", "nan",
     "inf", "1e3", "00::31"],
)  # fmt: skip
def test_refuses_anything_else(text):
    with pytest.raises(MamError, match="is not a time"):
        parse_time(text)
