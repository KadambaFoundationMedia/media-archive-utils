"""Audience-question gain: detection from a scripted transcript and a real ffmpeg gain."""

from __future__ import annotations

import subprocess
import wave

import numpy as np
import pytest

from mam.errors import MamError
from mam.helpers.audio_optimizer import measure, probe, verify_decode
from mam.helpers.audio_optimizer.intervals import (
    Interval,
    active_level,
    apply_gains,
    check_intervals,
    decode_mono,
    gain_expression,
    window_levels,
)
from mam.helpers.transcriber import Segment
from mam.tools.class_trimmer.audience import plan_gain

RATE = 16000
MAIN_DB, QUIET_DB = -20.0, -30.0
# (start, end, level_db or None for silence, text)
LAYOUT = [(1 + 5 * i, 5.5 + 5 * i, MAIN_DB, f"the purport continues {i}") for i in range(9)]
LAYOUT += [
    (47.0, 49.0, MAIN_DB, "Any questions?"),
    (52.0, 57.0, QUIET_DB, "Maharaj, why is that so?"),
    (60.0, 66.0, MAIN_DB, "Because the soul is eternal"),
    (70.0, 75.0, QUIET_DB, "Can you explain more?"),
    (78.0, 84.0, MAIN_DB, "Yes, of course"),
]
DURATION = 90.0


@pytest.fixture
def recording(tmp_path):
    samples = np.zeros(int(DURATION * RATE), dtype=np.float32)
    t = np.arange(samples.size) / RATE
    tone = np.sin(2 * np.pi * 220 * t) * (1 + 0.5 * np.sin(2 * np.pi * 3 * t)) / 1.5
    for a, b, db, _ in LAYOUT:
        i, j = int(a * RATE), int(b * RATE)
        samples[i:j] = tone[i:j] * 10 ** ((db + 3) / 20)
    wav = tmp_path / "q.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes((samples * 32767).astype(np.int16).tobytes())
    mp3 = tmp_path / "q.mp3"
    try:
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(wav), "-b:a", "128k", str(mp3)],
            check=True,
        )
    except FileNotFoundError:
        pytest.skip("ffmpeg not installed")
    return mp3


def segments():
    return [Segment(a, b, text) for a, b, _, text in LAYOUT]


def test_plan_finds_the_quiet_questions_only(recording):
    plan = plan_gain(segments(), decode_mono(recording), DURATION)
    assert plan.cue_at == 49.0
    assert plan.reference is not None and abs(plan.reference - (MAIN_DB + 3 - 3)) < 4
    assert [(round(t.start), round(t.end)) for t in plan.applied] == [(52, 57), (70, 75)]
    for turn in plan.applied:
        assert 8 <= turn.gain_db <= 12  # about the 10 dB between the two levels
    assert not [t for t in plan.turns if not t.applied]


def test_quiet_speech_before_question_time_gets_no_gain(recording):
    quiet = [Segment(a, b, t) for a, b, _, t in LAYOUT if "questions" not in t.lower()]
    plan = plan_gain(quiet, decode_mono(recording), DURATION)
    assert plan.cue_at is None and not plan.turns


def test_a_quiet_turn_that_is_not_a_question_is_ignored(recording):
    """Quiet speech with no question words and no answer after it gets no gain."""
    texts = [
        Segment(a, b, "and so on" if db == QUIET_DB else t)
        for a, b, db, t in LAYOUT
        if not t.startswith(("Because", "Yes, of"))
    ]
    plan = plan_gain(texts, decode_mono(recording), DURATION)
    assert plan.cue_at is not None and not plan.turns


def test_gain_is_applied_in_one_encode_without_touching_the_rest(recording, tmp_path):
    plan = plan_gain(segments(), decode_mono(recording), DURATION)
    out = tmp_path / "out.mp3"
    apply_gains(recording, out, plan.intervals(), dry_run=False)
    assert verify_decode(out) == []
    assert abs(probe(out).duration - probe(recording).duration) < 0.2
    before, after = (window_levels(decode_mono(p)) for p in (recording, out))
    for a, b in [(53, 56), (71, 74)]:
        raised = active_level(after, a, b) - active_level(before, a, b)
        assert 8 <= raised <= 12
    for a, b in [(10, 20), (61, 65), (79, 83)]:
        assert abs(active_level(after, a, b) - active_level(before, a, b)) < 0.7
    assert measure(out).true_peak < -1.0


def test_dry_run_writes_nothing(recording, tmp_path):
    out = tmp_path / "none.mp3"
    apply_gains(recording, out, [Interval(52, 57, 10)], dry_run=True)
    assert not out.exists()


def test_overlapping_intervals_are_refused():
    with pytest.raises(MamError):
        check_intervals([Interval(10, 20, 6), Interval(20.1, 30, 6)], 60)
    assert "clip(" in gain_expression([Interval(10, 20, 6)])
