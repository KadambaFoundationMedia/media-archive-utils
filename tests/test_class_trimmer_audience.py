"""Audience speech told apart by the voice: passages, gain plan and a real ffmpeg gain.

The voices are two tones; a fake embedder tells them apart by their pitch, so no model is
needed (tests never download one)."""

from __future__ import annotations

import subprocess
import wave

import numpy as np
import pytest

from mam.config import get_settings
from mam.errors import MamError
from mam.helpers.audio_optimizer import measure, probe, verify_decode
from mam.helpers.audio_optimizer.blocks import read_blocks
from mam.helpers.audio_optimizer.intervals import (
    Interval,
    active_level,
    apply_gains,
    check_intervals,
    decode_mono,
    gain_expression,
    window_levels,
)
from mam.helpers.local_db import session_scope
from mam.helpers.speaker_profile import features, model
from mam.helpers.speaker_profile import passages as who
from mam.helpers.speaker_profile import profile as voices
from mam.helpers.transcriber import Segment
from mam.tools.class_trimmer import speakers
from mam.tools.class_trimmer.audience import (
    CEILING_DB,
    AudiencePlan,
    Turn,
    apply_choices,
    fit_intervals,
    plan_gain,
)
from mam.tools.class_trimmer.sections import Section

RATE = 16000
SPEAKER_DB, AUDIENCE_DB = -20.0, -30.0
MAIN_HZ, OTHER_HZ = 220, 900
# (start, end, pitch, level_db)
LAYOUT = [
    (0.0, 60.0, MAIN_HZ, SPEAKER_DB),
    (61.0, 71.0, OTHER_HZ, AUDIENCE_DB),
    (72.0, 90.0, MAIN_HZ, SPEAKER_DB),
    (91.0, 99.0, MAIN_HZ, AUDIENCE_DB),  # the speaker, speaking softly
    (100.0, 108.0, OTHER_HZ, SPEAKER_DB),  # another voice, loud enough
    (109.0, 120.0, MAIN_HZ, SPEAKER_DB),
]
DURATION = 120.0


def _write(path, samples):
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())
    mp3 = path.with_suffix(".mp3")
    try:
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(path), "-b:a", "128k", str(mp3)],
            check=True,
        )
    except FileNotFoundError:
        pytest.skip("ffmpeg not installed")
    return mp3


def _signal(layout, duration=DURATION):
    samples = np.zeros(int(duration * RATE), dtype=np.float32)
    t = np.arange(samples.size) / RATE
    for a, b, hz, db in layout:
        i, j = int(a * RATE), int(b * RATE)
        samples[i:j] = np.sin(2 * np.pi * hz * t[i:j]) * 10 ** ((db + 3) / 20)
    return samples


@pytest.fixture
def recording(tmp_path):
    return _write(tmp_path / "q.wav", _signal(LAYOUT))


class PitchEmbedder:
    name = "pitch"

    def embed(self, clips, progress=None):
        out = []
        for clip in clips:
            spectrum = np.abs(np.fft.rfft(clip))
            hz = np.argmax(spectrum) * RATE / len(clip)
            out.append([1.0, 0.0] if hz < 500 else [0.0, 1.0])
        return np.array(out, dtype=np.float32)


@pytest.fixture
def voiced(monkeypatch):
    def loud_seconds(samples):
        n = len(samples) // RATE
        return [float(np.abs(samples[i * RATE : (i + 1) * RATE]).max() > 0.01) for i in range(n)]

    monkeypatch.setattr(speakers, "load_embedder", lambda *a, **k: PitchEmbedder())
    monkeypatch.setattr(speakers, "profile_from_samples", loud_seconds)
    monkeypatch.setattr(voices, "MIN_WINDOWS", 20)


def analyse(recording, sha="a" * 64):
    with session_scope() as s:
        return speakers.analyse_audience(
            s, recording, sha, [Segment(61, 71, "Maharaj, why is that so?")],
            [Section(0, DURATION, "recording", True)], DURATION, get_settings(),
        )  # fmt: skip


def _at(plan, second):
    return next(t for t in plan.turns if t.start <= second <= t.end)


def test_the_voice_decides_who_is_raised(recording, voiced):
    plan = analyse(recording)
    quiet = _at(plan, 66)
    assert quiet.label == "audience" and quiet.applied and 8.5 <= quiet.gain_db <= 11.5
    assert abs(quiet.start - 61) < 1.0 and abs(quiet.end - 71) < 1.0
    assert "why is that so" in quiet.text
    soft = _at(plan, 95)
    assert soft.label == "speaker" and not soft.applied and soft.gain_db == 0
    loud = _at(plan, 104)
    assert loud.label == "audience" and not loud.applied and loud.gain_db == 0
    assert [t for t in plan.applied] == [quiet]
    assert plan.profile["trusted"] and plan.profile["model"] == "pitch"
    again = analyse(recording)  # from the kept voice vectors
    assert again.to_dict()["turns"] == plan.to_dict()["turns"]


def test_a_voice_that_is_not_the_stored_one_raises_nothing(recording, voiced):
    with session_scope() as s:
        voices.add_source(s, "pitch", "earlier", "earlier", np.array([0.0, 1.0]), 500)
    plan = analyse(recording)
    assert not plan.applied and plan.reasons


def test_without_the_model_the_trim_goes_on_and_says_why(recording):
    plan = analyse(recording)  # conftest: no model
    assert not plan.turns and "no speaker model" in plan.reasons[0]


def test_switched_off_in_the_settings(recording, monkeypatch):
    monkeypatch.setenv("CLASS_AUDIENCE_GAIN", "false")
    get_settings.cache_clear()
    assert "is off" in analyse(recording).reasons[0]


def test_big_boosts_unsure_voices_and_calls_wait_for_a_person(tmp_path):
    layout = [
        (0, 40, MAIN_HZ, -14.0),
        (41, 46, OTHER_HZ, -32.0),  # 18 dB under
        (47, 52, OTHER_HZ, -22.0),  # unsure
        (53, 56, OTHER_HZ, -22.0),  # a call
    ]
    audio = _write(tmp_path / "b.wav", _signal(layout, 60))
    found = [
        who.Passage(0, 40, "speaker", 0.8),
        who.Passage(41, 46, "audience", 0.1),
        who.Passage(47, 52, "unsure", 0.35),
        who.Passage(53, 56, "audience", 0.1),
    ]
    plan = plan_gain(found, read_blocks(audio), [Segment(53, 56, "Haribol!")], [(0, 60)])
    big, unsure, call = plan.turns[1:]
    assert (big.applied, big.gain_db) == (False, 12.0) and "you decide" in big.note
    assert not unsure.applied and unsure.gain_db == pytest.approx(8, abs=0.5)
    assert "unsure" in unsure.note
    assert not call.applied and "chanting" in call.note
    assert plan.undecided == [big, unsure, call]
    assert abs(big.below - 18) < 1


def test_a_long_passage_gets_a_gain_per_level(tmp_path):
    layout = [
        (0, 40, MAIN_HZ, -16.0),
        (41, 48, OTHER_HZ, -24.0),
        (48.5, 56, OTHER_HZ, -17.0),  # another person, near the microphone
        (56.5, 62, OTHER_HZ, -26.0),
    ]
    audio = _write(tmp_path / "l.wav", _signal(layout, 70))
    found = [who.Passage(0, 40, "speaker", 0.8), who.Passage(41, 62, "audience", 0.1)]
    plan = plan_gain(found, read_blocks(audio), [], [(0, 70)])
    gains = [(round(t.start), t.gain_db) for t in plan.turns if t.label == "audience"]
    assert [g[0] for g in gains] == [41, 48, 56]
    assert gains[0][1] == pytest.approx(8, abs=1) and gains[1][1] == 0
    assert gains[2][1] == pytest.approx(10, abs=1)
    check_intervals(plan.intervals(), 70)


def test_unsure_stretches_take_the_voice_around_them():
    centres = np.arange(0.75, 60, 0.5)
    vectors = np.tile(np.array([1.0, 0.0], dtype=np.float32), (len(centres), 1))
    weak = np.array([0.36, 0.933], dtype=np.float32)  # between speaker and audience
    other = np.array([0.0, 1.0], dtype=np.float32)
    vectors[(centres > 10) & (centres < 20)] = other
    vectors[(centres > 20) & (centres < 23)] = weak  # between two audience stretches
    vectors[(centres > 23) & (centres < 33)] = other
    vectors[(centres > 45) & (centres < 48)] = weak  # inside the speaker's talk
    found = who.passages(who.Scored(centres, vectors), np.array([1.0, 0.0]), 0.42, 0.3)
    assert [p.label for p in found] == ["speaker", "audience", "speaker"]


def test_the_persons_choice():
    plan = AudiencePlan(turns=[Turn(1, 5, -30, 8.0), Turn(10, 15, -30, 8.0, applied=False)])
    assert not apply_choices(plan, {0: (True, 8.0)})
    assert apply_choices(plan, {0: (False, 8.0), 1: (True, 5.5)})
    assert [(t.start, t.gain_db) for t in plan.applied] == [(10, 5.5)]
    assert plan.turns[0].note == "switched off by you"
    back = AudiencePlan.from_dict(plan.to_dict())
    assert back.turns == plan.turns


def test_neighbouring_gains_never_overlap():
    intervals = fit_intervals([(10, 20, 6), (20.1, 30, 9), (30.2, 31, 9), (0.0, 5, 3)])
    check_intervals(intervals, 60)
    assert [i.gain_db for i in intervals] == [3, 6, 9]


def test_loudness_per_passage_agrees_with_ffmpeg(recording):
    whole = read_blocks(recording).loudness((0, DURATION))
    assert whole == pytest.approx(measure(recording).integrated, abs=0.5)


def test_gain_is_applied_in_one_encode_without_touching_the_rest(recording, tmp_path):
    out = tmp_path / "out.mp3"
    apply_gains(recording, out, [Interval(61, 71, 10, 0.15)], dry_run=False)
    assert verify_decode(out) == []
    assert abs(probe(out).duration - probe(recording).duration) < 0.2
    before, after = (window_levels(decode_mono(p)) for p in (recording, out))
    assert active_level(after, 62, 70) - active_level(before, 62, 70) == pytest.approx(10, abs=1)
    for a, b in [(10, 20), (92, 98), (110, 119)]:
        assert abs(active_level(after, a, b) - active_level(before, a, b)) < 0.7


def test_raised_speech_is_limited_under_the_ceiling(tmp_path):
    samples = _signal([(0, 30, MAIN_HZ, -20.0)], 30)
    samples[15 * RATE : 15 * RATE + 160] = 0.6  # a knock inside the quiet passage
    audio = _write(tmp_path / "k.wav", samples)
    out = tmp_path / "k-out.mp3"
    apply_gains(audio, out, [Interval(10, 20, 12, 0.15)], dry_run=False, ceiling_db=CEILING_DB)
    assert measure(out).true_peak < -0.5


def test_a_long_discussion_fits_in_one_ffmpeg_expression(recording, tmp_path):
    many = [Interval(1 + i * 0.7, 1.4 + i * 0.7, 3, 0.1) for i in range(160)]
    apply_gains(recording, tmp_path / "many.mp3", many, dry_run=False)
    assert verify_decode(tmp_path / "many.mp3") == []


def test_dry_run_writes_nothing(recording, tmp_path):
    out = tmp_path / "none.mp3"
    apply_gains(recording, out, [Interval(52, 57, 10)], dry_run=True)
    assert not out.exists()


def test_overlapping_intervals_are_refused():
    with pytest.raises(MamError):
        check_intervals([Interval(10, 20, 6), Interval(20.1, 30, 6)], 60)
    assert "clip(" in gain_expression([Interval(10, 20, 6)])


def test_passages_join_blips_and_keep_clear_turns():
    centres = np.arange(0.75, 40, 0.5)
    vectors = np.tile(np.array([1.0, 0.0], dtype=np.float32), (len(centres), 1))
    vectors[(centres > 10) & (centres < 18)] = [0.0, 1.0]
    vectors[(centres > 30) & (centres < 30.8)] = [0.0, 1.0]  # too short to judge
    found = who.passages(who.Scored(centres, vectors), np.array([1.0, 0.0]), 0.42, 0.3)
    assert [p.label for p in found] == ["speaker", "audience", "speaker"]


def test_the_stored_voice_grows_with_approved_classes():
    with session_scope() as s:
        voices.add_source(s, "pitch", "a", "a", np.array([1.0, 0.0]), 100)
        voices.add_source(s, "pitch", "b", "b", np.array([0.0, 1.0]), 100)
        voices.add_source(s, "pitch", "a", "a", np.array([1.0, 0.0]), 100)  # again: replaced
        stored = voices.stored_vector(s, "pitch")
        assert stored == pytest.approx([0.7071, 0.7071], abs=1e-3)
        assert len(voices.active(s, "pitch").sources) == 2
        assert voices.stored_vector(s, "other-model") is None


def test_the_features_have_the_shape_the_model_expects():
    assert features.log_mel(np.zeros(RATE, dtype=np.float32) + 0.01).shape[0] == 80


def test_a_missing_or_damaged_model_is_said_plainly(tmp_path):
    assert "missing" in model.problem(tmp_path / model.FILE)
    assert "mam speaker-model" in model.MISSING
    (tmp_path / model.FILE).write_bytes(b"half")
    assert model.problem(tmp_path / model.FILE)
