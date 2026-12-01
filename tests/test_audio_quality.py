"""Audio quality: a score and a poor audio mark from the certainty Whisper stored."""

from mam.config import Settings
from mam.helpers.audio_quality import assess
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
    assert q.score == 90 and q.unclear_share == 0 and not q.poor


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
