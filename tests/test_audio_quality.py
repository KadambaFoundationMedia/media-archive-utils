"""Audio quality: a score and a poor audio mark from the certainty Whisper stored."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from mam.config import Settings
from mam.helpers.audio_quality import assess, score_from_share
from mam.helpers.transcriber import Segment, Transcript

WORDS = [
    "we",
    "are",
    "reading",
    "from",
    "the",
    "first",
    "canto",
    "and",
    "this",
    "verse",
    "is",
    "about",
    "humility",
    "today",
]


def make(start: float, p: float, bad: float = 0.0) -> Segment:
    """A line of 14 words: the first `bad` share has certainty 0.1, the rest `p`."""
    cut = int(len(WORDS) * bad)
    words = [{"w": w, "p": 0.1 if i < cut else p} for i, w in enumerate(WORDS)]
    return Segment(start, start + 4, " ".join(WORDS), "en", words=words)


def transcript(segments: list[Segment]) -> Transcript:
    return Transcript(segments, "en", "mlx-whisper", None, "m", None, "mlx")


def stretch(first: float, lines: int, p: float, bad: float) -> list[Segment]:
    return [make(first + i * 5, p, bad) for i in range(lines)]


def test_a_clear_recording_scores_high_and_is_not_poor():
    t = transcript(stretch(0, 100, 0.9, 0.0) + stretch(700, 100, 0.9, 0.0))
    q = assess(t, Settings())
    assert q is not None
    assert q.score == 100 and q.unclear_share == 0 and not q.poor


def test_two_muddled_stretches_after_ten_minutes_mark_poor_audio():
    muddled = stretch(620, 30, 0.8, 0.5) + stretch(920, 30, 0.8, 0.5)
    q = assess(transcript(stretch(0, 30, 0.9, 0) + muddled), Settings())
    assert q.poor and q.poor_stretches == 2


def test_one_muddled_stretch_is_not_enough_and_the_first_ten_minutes_do_not_count():
    early = stretch(0, 30, 0.8, 0.5) + stretch(300, 30, 0.8, 0.5)
    one = stretch(620, 30, 0.8, 0.5) + stretch(920, 30, 0.9, 0)
    assert not assess(transcript(early + one), Settings()).poor
    assert assess(transcript(early + one), Settings(poor_audio_stretches=1)).poor


def test_the_limit_is_a_setting():
    t = transcript(stretch(620, 30, 0.9, 0.1) + stretch(920, 30, 0.9, 0.1))
    assert not assess(t, Settings(poor_audio_unclear_percent=50)).poor
    assert assess(t, Settings(poor_audio_unclear_percent=5)).poor


def test_a_transcript_without_certainty_has_no_score():
    seg = Segment(0, 2, "hare krishna", "en")
    assert assess(transcript([seg]), Settings()) is None


class RowClient:
    """A Baserow stand-in for the Renamer: one media table, with or without the column."""

    media_table = 1
    columns: dict = {}
    sent: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def fields(self, table_id):
        return self.columns

    def create_row(self, table, values, **kwargs):
        type(self).sent = {"values": values}
        return SimpleNamespace(row_id=7, dry_run=True, conflicts=None)

    def update_row(self, table, row_id, values, **kwargs):
        type(self).sent = {"values": values, "overwrite": kwargs["overwrite"]}
        return SimpleNamespace(row_id=row_id, dry_run=True, conflicts=None)


@pytest.mark.parametrize(
    "row,column,score,expected",
    [
        (None, "number", 91, 91),  # the row is created after the class discoverer ran
        (5, "number", 91, 91),
        (5, "text", 91, "91"),
        (None, "number", 0, 0),
        (None, None, 91, None),  # no such column: nothing is sent
        (None, "number", None, None),  # not transcribed yet
    ],
)
def test_the_renamer_writes_the_score_with_the_media_row(
    monkeypatch, reference, row, column, score, expected
):
    from mam.tools.renamer import tool as renamer

    RowClient.columns = {"audio_quality": SimpleNamespace(type=column)} if column else {}
    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", RowClient)
    monkeypatch.setattr(renamer, "baserow_values", lambda *a, **k: {"title": "T"})
    quality = None if score is None else {"score": score}
    record = SimpleNamespace(
        id=1, kind="audio", baserow_row_id=row, meta={"audio_quality": quality}
    )
    renamer.write_baserow(record, {}, Path("/x/a.mp3"), Settings(), dry_run=True)
    assert RowClient.sent["values"].get("audio_quality") == expected
    if row:
        assert "audio_quality" in RowClient.sent["overwrite"]


def test_the_score_follows_the_unclear_share_and_reproduces_the_by_ear_scores():
    # Edwin's by-ear scores (2026-12-01) against the measured unclear share of the whole file
    assert abs(score_from_share(0.0311) - 60) <= 3  # BG 2.51: 60
    assert abs(score_from_share(0.0192) - 100) <= 3  # Simhachalam and Sweden: 100
    assert abs(score_from_share(0.0254) - 70) <= 10  # Oslo (with kirtan): 70
    assert score_from_share(0) == 100 and score_from_share(0.2) == 0
