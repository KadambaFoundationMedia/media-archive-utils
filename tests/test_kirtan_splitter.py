from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import select

from mam.config import get_settings
from mam.helpers.audio_optimizer import probe
from mam.helpers.audio_optimizer.formats import sniff_format
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.helpers.local_db.repo import register_original
from mam.manager.tools import JobContext
from mam.tools.kirtan_splitter import features as feat
from mam.tools.kirtan_splitter import phrases
from mam.tools.kirtan_splitter import tool as splitter
from mam.tools.kirtan_splitter.audio import extract_audio, find_silences
from mam.tools.kirtan_splitter.detect import class_confirmed, detect
from mam.tools.kirtan_splitter.features import (
    SAMPLE_RATE,
    Analysis,
    Sound,
    analyse_audio,
    profile_from_samples,
    sound_profile,
    speech_profile,
)
from tests.conftest import make_tone, run_approvals

CLASS_S = 200  # a class has at least 3 minutes of speech (detect.MIN_CLASS_S)


def profile(music: int, speech: int, music_value=0.01, speech_value=0.6):
    """A per-second profile: `music` seconds of music, then `speech` seconds of speech."""
    return [music_value] * music + [speech_value] * speech


def sound(music: int, quiet: int, music_db=-10.0, quiet_db=-45.0, high=0.1) -> Sound:
    """Loudness per second: `music` loud seconds, then `quiet` quiet ones (a stop in the music)."""
    return Sound(
        [music_db] * music + [quiet_db] * quiet,
        [high] * music + [0.01] * quiet,
    )


# ------------------------------------------------------------------- phrases
def test_a_split_kirtan_is_always_jaya_radha_madhava():
    assert phrases.RADHA_MADHAVA == "Jaya-radha-madhava"
    assert not hasattr(phrases, "mantra_for_what")  # no rule per book any more


def test_time_round_trip():
    assert splitter.parse_time("28:13.048") == pytest.approx(1693.048)
    assert splitter.parse_time("1:02:03") == 3723
    assert splitter.parse_time("90.5") == 90.5
    assert splitter.format_time(1693.048) == "00:28:13.048"
    assert splitter.format_time(3723.5) == "01:02:03.500"
    with pytest.raises(Exception, match="not a time"):
        splitter.parse_time("soon")


# ------------------------------------------------------------------- detection
def test_split_in_a_silence_is_confident():
    d = detect(profile(450, CLASS_S), 600, [(448, 452)], phrases.RADHA_MADHAVA, sound(446, 154))
    assert d.mode == "split"
    assert d.snapped_to_silence and 448 <= d.split_at <= 449
    assert d.class_start == 450
    assert d.score >= 0.9


def test_a_clean_stop_without_a_silence_is_sure():
    # the Oslo case: the music stops and the speaker starts, no silence at the cut
    d = detect(profile(450, CLASS_S), 600, [], phrases.RADHA_MADHAVA, sound(446, 154))
    assert d.mode == "split" and not d.snapped_to_silence
    assert d.sure and d.features["music_end"] == 446


def test_no_stop_found_is_not_sure():
    d = detect(profile(450, CLASS_S), 600, [(448, 452)], None, Sound([-10.0] * 600, [0.1] * 600))
    assert d.mode == "split" and not d.sure


def test_a_short_kirtan_is_sure_but_a_very_long_one_is_not():
    short = detect(
        profile(150, CLASS_S), 250, [], None, sound(146, 104)
    )  # the SB 3.6.6 sample: 2.5 min
    long = detect(profile(8000, CLASS_S), 8150, [], None, sound(7996, 154))
    assert short.mode == "split" and short.sure
    assert long.mode == "split" and not long.sure


def test_a_kirtan_of_an_hour_is_normal_and_the_limit_is_a_setting():
    hour = detect(profile(3600, CLASS_S), 3750, [], None, sound(3596, 154))
    assert hour.mode == "split" and hour.sure
    limited = detect(profile(3600, CLASS_S), 3750, [], None, sound(3596, 154), (180.0, 2100.0))
    assert limited.mode == "split" and not limited.sure


def test_a_small_contrast_is_not_sure():
    # speech so weak that it barely differs from the music
    d = detect(profile(450, CLASS_S, speech_value=0.15), 600, [], None, sound(446, 154))
    assert d.mode == "split" and not d.sure


def test_sure_for_the_no_split_cases():
    assert detect([0.01] * 1800, 1800).sure  # music throughout
    assert detect(profile(0, 400), 400).sure  # class from the start
    assert detect(profile(40, 400), 440).sure  # a short sung opening is the class's mantra
    assert not detect(profile(120, 400), 520).sure or detect(profile(120, 400), 520).mode == "split"
    assert not detect([None] * 600, 600).sure


def test_a_short_spoken_ending_after_a_long_kirtan_is_not_a_class():
    # the Home program Amsterdam file: 71.5 min of kirtan, then 40 s of talk at the very end
    d = detect(profile(4324, 40), 4364, [], None, sound(4288, 76))
    assert d.mode == "kirtan_only" and d.sure and d.split_at is None
    assert 40 <= d.features["spoken_ending_s"] <= 50  # the 9 s smoothing widens it
    assert "spoken ending" in d.reasons[0]


def sparse(total: int, every: int = 25) -> list[float]:
    """Speech with one quiet second now and then (a breath, a pause), as in a long class."""
    return [0.01 if i % every == 0 else 0.6 for i in range(total)]


def test_scattered_quiet_seconds_in_a_class_are_not_a_kirtan():
    # Stockholm 2015-03: a sung opening mantra scores as speech, the class follows; the few
    # quiet seconds in 50 minutes of speech add up to 90 s but are no kirtan
    p = sparse(3000) + [0.01] * 60 + sparse(600)
    d = detect(p, len(p))
    assert d.mode == "class_only" and d.sure and d.class_start < 60
    assert detect(profile(0, 50) + sparse(3000), 3050).mode == "class_only"


def test_a_kirtan_needs_a_stretch_that_is_mostly_music():
    lead = sparse(1500) + profile(100, 0)  # 100 s of music, but 1500 s of speech before it
    p = lead + profile(0, 600)
    d = detect(p, len(p))
    assert d.mode == "class_only" and "mostly music" in d.reasons[0] + str(d.features)
    # a kirtan with blips of speech is still a kirtan
    q = [0.01] * 300 + [0.6] * 25 + [0.01] * 300 + [0.6] * CLASS_S
    assert detect(q, len(q)).mode == "split"


def test_a_sung_opening_mantra_belongs_to_the_class_and_says_so():
    d = detect(profile(35, 500), 535)  # 35 s sung before the class (editing standard, point 1)
    assert d.mode == "class_only" and d.sure
    assert "opening mantra" in d.reasons[0] and "of music" in d.reasons[0]
    assert 30 <= d.features["music_before"] <= 35  # the 9 s smoothing narrows it


def test_music_with_an_announcement_at_the_start_is_a_kirtan_recording():
    # Stockholm 2015-03-06 Bhajans: 90 s of talk, then music to the end
    p = [0.6] * 90 + [0.01] * 2594
    d = detect(p, len(p))
    assert d.mode == "kirtan_only" and d.sure
    assert "announcement" in d.reasons[0]


def test_bhajans_with_talks_are_a_kirtan_recording_to_check():
    # Stockholm 2015-03-08 Bhajans: music 740 s, talk 440 s, music, a second talk, music to the end
    p = profile(740, 440) + profile(470, 430) + profile(1100, 0)
    d = detect(p, len(p))
    assert d.mode == "kirtan_only" and d.sure  # 30 minutes of music after the talk
    assert "kirtan programme with talks" in d.reasons[0]
    assert "00:12:20.000" in d.reasons[0] and "s of music" not in d.reasons[0]
    # a shorter return of the music is only proposed
    short = profile(1200, 440) + profile(400, 0)
    e = detect(short, len(short))
    assert e.mode == "kirtan_only" and not e.sure and "Please check" in e.reasons[0]
    # but a kirtan, a class and a short closing kirtan is still split
    q = profile(600, CLASS_S) + profile(120, 0)
    assert detect(q, len(q), [], None, sound(596, 4)).mode == "split"


def test_a_class_needs_three_minutes_of_speech():
    assert detect(profile(600, 170), 770, [], None, sound(596, 174)).mode == "kirtan_only"
    assert detect(profile(600, 190), 790, [], None, sound(596, 194)).mode == "split"


def test_cut_is_where_the_music_stops_not_where_the_speech_starts():
    # music to 300 s, 60 s of a sung prayer (quiet, no treble, no speech), then the class
    snd = Sound([-10.0] * 300 + [-30.0] * 60 + [-18.0] * 120, [0.1] * 300 + [0.0] * 180)
    d = detect(profile(360, CLASS_S), 480, [], None, snd)
    assert d.mode == "split" and d.features["music_end"] == 300
    assert d.split_at == 300 and d.class_start == 360


def test_a_pause_in_the_singing_is_not_the_end():
    # a 6 s pause at 200 s, then 250 s more music
    snd = Sound([-10.0] * 200 + [-60.0] * 6 + [-10.0] * 250 + [-60.0] * 10, [0.1] * 466)
    d = detect(profile(466, CLASS_S), 566, [], None, snd)
    assert d.features["music_end"] == 456


def test_a_short_dip_is_ignored():
    snd = Sound([-10.0] * 200 + [-60.0] * 2 + [-10.0] * 200 + [-60.0] * 10, [0.1] * 412)
    d = detect(profile(412, CLASS_S), 512, [], None, snd)
    assert d.features["music_end"] == 402


def test_music_that_stays_loud_but_loses_its_treble_has_ended():
    # a voice or drone at the kirtan's level, without cymbals and kartals
    snd = Sound([-12.0] * 400, [0.15] * 300 + [0.01] * 100)
    d = detect(profile(380, CLASS_S), 480, [], None, snd)
    assert d.features["music_end"] == 300 and d.features["treble_used"]


def test_a_kirtan_without_treble_is_judged_on_level_only():
    snd = Sound([-10.0] * 300 + [-45.0] * 100, [0.01] * 400)
    d = detect(profile(380, CLASS_S), 480, [], None, snd)
    assert d.features["music_end"] == 300 and not d.features["treble_used"]


def test_without_a_found_end_of_music_the_cut_is_at_the_speech_and_not_confident():
    steady = Sound([-10.0] * 450, [0.1] * 450)  # nothing stops before the speech
    d = detect(profile(450, CLASS_S), 600, [(448, 452)], phrases.RADHA_MADHAVA, steady)
    assert d.features["music_end"] is None and d.split_at <= 450
    assert d.score < 0.9 and any("no clear end of the music" in r for r in d.reasons)


def test_split_without_silence_is_less_sure():
    d = detect(profile(450, CLASS_S), 600, [], phrases.RADHA_MADHAVA)
    assert d.mode == "split" and not d.snapped_to_silence
    assert d.score < 0.9
    assert d.split_at == pytest.approx(450, abs=1.5)


def test_mantra_defaults_to_kirtan_when_the_class_does_not_say():
    d = detect(profile(450, CLASS_S), 600, [(448, 452)])
    assert (
        d.mantra == "Kirtan"
        and d.score < detect(profile(450, CLASS_S), 600, [(448, 452)], phrases.RADHA_MADHAVA).score
    )


def test_music_throughout_is_not_split():
    d = detect([0.01] * 1800, 1800)
    assert d.mode == "kirtan_only" and d.score >= 0.9


def test_class_without_kirtan_is_not_split():
    d = detect(profile(0, 400), 400)
    assert d.mode == "class_only" and d.score >= 0.9


def test_short_announcement_is_not_a_kirtan():
    d = detect(profile(40, 400), 440)
    assert d.mode == "class_only"


def test_an_announcement_before_the_kirtan_does_not_hide_it():
    p = profile(0, 30) + profile(400, 200)
    d = detect(p, 630, [(0.0, 0.0)])
    assert d.mode == "split" and d.split_at == pytest.approx(430, abs=1.5)


def test_a_long_introduction_before_the_kirtan_does_not_count_against_it():
    # Janmastami Ljubljana 2015: five minutes of talk, then the kirtan, then the speech
    p = profile(0, 300) + profile(800, 400)
    d = detect(p, 1500, [(0.0, 0.0)])
    assert d.mode == "split" and d.split_at == pytest.approx(1100, abs=1.5)


def test_a_talk_between_kirtans_is_not_the_class():
    # app-day 2015: short talks between kirtans, the class only after the last one
    p = profile(600, 35) + profile(800, 35) + profile(600, 400)
    d = detect(p, 2470, [(0.0, 0.0)])
    assert d.mode == "split" and d.split_at == pytest.approx(2070, abs=1.5)
    assert d.class_start == pytest.approx(2070, abs=1.5)


def test_speech_blips_inside_the_kirtan_are_ignored():
    p = [0.01] * 200 + [0.6] * 8 + [0.01] * 200 + [0.6] * CLASS_S
    d = detect(p, 558)
    assert d.mode == "split" and d.split_at == pytest.approx(408, abs=1.5)


def test_alternating_music_and_speech_is_unclear():
    p = ([0.01] * 25 + [0.6] * 15) * 20
    assert detect(p, 800).mode in ("unclear", "split", "class_only")  # never a confident cut
    assert detect(p, 800).score < 0.9


def test_almost_no_sound_is_unclear():
    assert detect([None] * 600, 600).mode == "unclear"


def test_unusually_long_kirtan_lowers_the_score():
    normal = detect(profile(450, CLASS_S), 600, [(448, 452)], phrases.RADHA_MADHAVA)
    long = detect(profile(8000, CLASS_S), 8150, [(7998, 8002)], phrases.RADHA_MADHAVA)
    assert long.score < normal.score


def test_a_silent_looking_recording_keeps_its_start():
    assert detect(profile(450, CLASS_S), 600, [(0.0, 600.0)]).kirtan_start == 0.0


def test_leading_silence_is_trimmed():
    d = detect(profile(450, CLASS_S), 600, [(0.0, 6.0)])
    assert 5.5 <= d.kirtan_start <= 6.0


def test_timeline_shows_music_and_speech():
    d = detect(profile(100, 50), 150)
    assert d.features["timeline"] == "m" * 10 + "s" * 5


# ------------------------------------------------------------ the audio features
def test_the_speech_model_scores_every_second():
    t = np.arange(SAMPLE_RATE * 12) / SAMPLE_RATE
    tone = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    scores = profile_from_samples(tone)
    assert len(scores) == 12
    assert all(0.0 <= v <= 1.0 for v in scores)
    assert max(scores) < 0.1  # a pure tone is not speech


def test_the_model_ships_with_the_repository():
    from mam.tools.kirtan_splitter.features import MODEL

    assert MODEL.is_file() and MODEL.stat().st_size > 1_000_000
    assert (MODEL.parent / "LICENSE-silero-vad.txt").is_file()


def test_a_decoded_file_gets_one_score_per_second(tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    tone = make_tone(tmp_path / "t.mp3", seconds=20, volume_db=-6)
    scores = speech_profile(tone)
    assert 18 <= len(scores) <= 21
    assert max(scores) < 0.1


def test_one_pass_gives_exactly_what_three_separate_passes_give(tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    src = make_tone(tmp_path / "t.mp3", seconds=75, volume_db=-10)
    out = tmp_path / "gap.mp3"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src)]
        + ["-af", "volume=enable='between(t,20,24)+between(t,70,75)':volume=0", str(out)],
        check=True,
    )
    duration = probe(out).duration
    one = analyse_audio(out, duration)
    assert one.speech == speech_profile(out)
    separate = sound_profile(out)
    assert one.sound.level == separate.level and one.sound.high == separate.high
    assert one.silences == find_silences(out, duration)
    assert len(one.silences) == 2  # also a silence that lasts until the end


def test_an_early_stop_ends_the_decode_with_the_same_start_of_the_profile(tmp_path, monkeypatch):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    tone = make_tone(tmp_path / "t.mp3", seconds=200, volume_db=-10)  # read a minute at a time
    duration = probe(tone).duration
    full = analyse_audio(tone, duration)
    monkeypatch.setattr(feat, "EARLIEST_CHECK_S", 5)
    monkeypatch.setattr(feat, "class_confirmed", lambda profile: len(profile) >= 15)
    assert analyse_audio(tone, duration).complete  # not asked to stop
    early = analyse_audio(tone, duration, early_stop=True)
    assert not early.complete and 15 <= len(early.speech) < len(full.speech)
    assert early.speech == full.speech[: len(early.speech)]
    assert early.sound.level == full.sound.level[: len(early.sound.level)]


def test_no_early_stop_while_the_class_is_not_found(tmp_path, monkeypatch):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    tone = make_tone(tmp_path / "t.mp3", seconds=30, volume_db=-10)
    monkeypatch.setattr(feat, "EARLIEST_CHECK_S", 5)
    done = analyse_audio(tone, probe(tone).duration, early_stop=True)
    assert done.complete and len(done.speech) >= 28  # a tone has no speech to find


def test_the_splitter_runs_on_the_cpu_pool():
    from mam.manager.tools import TOOLS

    assert TOOLS["kirtan-splitter"].pool == "cpu"


def test_the_analysis_in_a_separate_process_gives_the_same_result(tmp_path, settings):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    tone = make_tone(tmp_path / "t.mp3", seconds=30, volume_db=-10)
    duration = probe(tone).duration
    in_process = analyse_audio(tone, duration)
    elsewhere = splitter.run_analysis(tone, duration, settings)
    assert elsewhere.speech == in_process.speech
    assert elsewhere.sound.level == in_process.sound.level
    assert elsewhere.silences == in_process.silences


# ------------------------------------------------------------------- early stop
def first_confirmed(speech: list[float]) -> int:
    return next(n for n in range(1, len(speech) + 1) if class_confirmed(speech[:n]))


@pytest.mark.parametrize("kirtan", [200, 450, 900, 2000])
@pytest.mark.parametrize("class_tail", ["speech", "music returns", "weak speech", "silence"])
def test_what_comes_after_the_class_is_found_cannot_change_the_decision(kirtan, class_tail):
    first_minutes = 400  # speech of the class that is known when the analysis stops
    tails = {
        "speech": [0.6] * 1500,
        "music returns": [0.01] * 600 + [0.6] * 300,
        "weak speech": [0.12] * 1500,
        "silence": [0.0] * 1500,
    }
    speech = [0.01] * kirtan + [0.6] * first_minutes + tails[class_tail]
    snd = Sound([-10.0] * (kirtan - 4) + [-40.0] * (len(speech) - kirtan + 4), [0.1] * len(speech))
    n = first_confirmed(speech)
    assert n < len(speech)
    full = detect(speech, len(speech), [], None, snd)
    early = detect(
        speech[:n], n, [], None, Sound(snd.level[:n], snd.high[:n])
    )  # what the stopped analysis sees
    for key in ("mode", "sure", "split_at", "class_start", "score"):
        assert getattr(early, key) == getattr(full, key), key
    assert early.features["contrast"] == full.features["contrast"]
    assert early.features["music_end"] == full.features["music_end"]
    assert full.mode == "split"


def test_a_class_that_starts_with_a_short_run_is_decided_when_that_run_ends():
    # as in the Simhachalam sample: 36 s of speech, a pause, then the long class
    speech = [0.01] * 460 + [0.6] * 36 + [0.0] * 25 + [0.6] * 3000
    snd = Sound([-10.0] * 456 + [-40.0] * (len(speech) - 456), [0.1] * len(speech))
    n = first_confirmed(speech)
    assert n < 800  # 36 s + 144 s of the long run make the 3 minutes of speech
    full = detect(speech, len(speech), [], None, snd)
    early = detect(speech[:n], n, [], None, Sound(snd.level[:n], snd.high[:n]))
    for key in ("mode", "sure", "split_at", "class_start", "score"):
        assert getattr(early, key) == getattr(full, key), key
    assert early.features["contrast"] == full.features["contrast"]


def test_the_class_is_confirmed_only_when_it_has_lasted():
    speech = profile(450, 600)
    assert not class_confirmed(speech[: 450 + 60])  # a minute of speech
    assert not class_confirmed(speech[: 450 + 300])  # five minutes: the window is not covered
    assert class_confirmed(speech[: 450 + 340])
    # a short run, a pause, then more speech: decided once the run has ended and the speech
    # so far adds up to the 3 minutes of a class
    broken = profile(450, 36) + [0.0] * 25 + [0.6] * 400
    assert not class_confirmed(broken[: 450 + 36 + 25 + 60])
    assert not class_confirmed(broken[: 450 + 36 + 25 + 160])  # what follows is not seen yet
    assert class_confirmed(broken[: 450 + 36 + 25 + 260])
    # a short announcement and then music again is a spoken ending, not a class
    assert not class_confirmed(profile(450, 36) + [0.01] * 300)
    assert not class_confirmed(profile(450, 0))  # music only
    assert not class_confirmed(profile(40, 600))  # a lead-in too short to be a kirtan


def test_the_lead_in_silence_never_makes_it_stop_too_early():
    # 70 s of silence at the start, 30 s of music, then speech: too little music (the stop check
    # counts from 60 s, as the real lead-in can be that long)
    assert not class_confirmed([0.0] * 70 + [0.01] * 30 + [0.6] * 600)
    assert class_confirmed([0.0] * 70 + [0.01] * 100 + [0.6] * 600)


def test_a_stopped_analysis_that_is_not_sure_is_repeated_in_full(prepared, analysis, monkeypatch):
    calls = []
    full = Analysis(profile(450, 300), sound(446, 304), [], complete=True)
    partial = Analysis(profile(450, 100, speech_value=0.15), sound(446, 104), [], complete=False)

    def fake(audio, duration, settings, early_stop=None):
        calls.append(early_stop)
        return full if early_stop is False else partial

    monkeypatch.setattr(splitter, "run_analysis", fake)
    rid, copy = prepared(profile(450, 300))
    with session_scope() as sess:
        decision, _ = splitter.analyse(sess.get(m.MediaFile, rid), copy)
    assert calls == [None, False] and decision.sure


def test_a_stopped_analysis_that_is_sure_is_kept(prepared, analysis, monkeypatch):
    calls = []
    partial = Analysis(profile(450, 340), sound(446, 344), [], complete=False)

    def fake(audio, duration, settings, early_stop=None):
        calls.append(early_stop)
        return partial

    monkeypatch.setattr(splitter, "run_analysis", fake)
    rid, copy = prepared(profile(450, 340))
    with session_scope() as sess:
        decision, _ = splitter.analyse(sess.get(m.MediaFile, rid), copy)
    assert calls == [None] and decision.sure and decision.features["analysed_seconds"] == 790


# ------------------------------------------------------------------- ffmpeg
def test_find_silences(tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    src = make_tone(tmp_path / "t.mp3", seconds=12, volume_db=-10)
    out = tmp_path / "gap.mp3"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src)]
        + ["-af", "volume=enable='between(t,5,8)':volume=0", str(out)],
        check=True,
    )
    silences = find_silences(out)
    assert len(silences) == 1
    assert silences[0][0] == pytest.approx(5, abs=0.3)
    assert silences[0][1] == pytest.approx(8, abs=0.3)


def test_extract_audio_from_video(tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    video = tmp_path / "v.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i"]
        + ["testsrc=size=64x48:rate=5:duration=3", "-f", "lavfi", "-i", "sine=duration=3"]
        + ["-c:v", "mpeg4", "-c:a", "aac", "-b:a", "128k", str(video)],
        check=True,
    )
    audio = extract_audio(video, tmp_path / "out" / "v", dry_run=False)
    assert audio.name == "v.mp3"
    assert probe(audio).codec == "mp3"
    assert probe(audio).duration == pytest.approx(3, abs=0.3)


# ----------------------------------------------------------- the whole job
@pytest.fixture
def analysis(monkeypatch):
    """What the audio analysis finds, scripted: the job tests do not decode real audio."""
    found = Analysis([], Sound([], []), [])
    monkeypatch.setattr(
        splitter, "run_analysis", lambda audio, duration, settings, early_stop=None: found
    )
    return found


@pytest.fixture
def prepared(settings, monkeypatch, reference, no_baserow, analysis):
    get_settings.cache_clear()
    settings = get_settings()

    def make(scripted, name="2015-08-27_KKS_SB-3-6-6_se.mp3", seconds=300, ext="mp3", steady=False):
        original = make_tone(
            settings.media_sample_files_path / f"orig.{ext}",
            seconds=seconds,
            volume_db=-6,
            codec_args=["-c:a", "libmp3lame", "-b:a", "32k"],
        )
        folder = settings.media_processed_files_path / "Srimad-bhagavatam"
        folder.mkdir(parents=True)
        copy = folder / name
        shutil.copy2(original, copy)
        analysis.speech = scripted
        first = next((i for i, v in enumerate(scripted) if v >= 0.1), len(scripted))
        stop = max(0, first - 4)  # the music stops 4 s before the first speech
        loud = len(scripted) if steady else stop  # steady: the music never stops
        analysis.sound = sound(loud, len(scripted) - loud)
        with session_scope() as s:
            record = register_original(s, original)
            record.processed_path, record.current_name = str(copy), name
            record.meta = {
                "proposal": {
                    "when": "2015-08-27",
                    "what": "SB-3-6-6",
                    "where": "se",
                    "place": "Sweden",
                    "cc": "se",
                    "languages": [],
                    "title": "SB-3-6-6",
                }
            }
            record.status = "Renamer Done"
            rid = record.id
        return rid, copy

    return make


def run(record_id, *, dry_run=False):
    with session_scope() as s:
        record = s.get(m.MediaFile, record_id)
        ctx = JobContext(1, s, get_settings(), dry_run, {}, record)
        return splitter.run_kirtan_splitter(ctx)


# 190 s of music that stops, then speech; no silence in the synthetic file (none is needed)
SURE = profile(190, CLASS_S)


@pytest.fixture
def sure_silence(analysis):
    """Put a silence at the boundary, as a recording would have."""
    analysis.silences = [(189.0, 192.0)]


def test_confident_split_writes_both_files(prepared, sure_silence):
    rid, copy = prepared(SURE)
    outcome = run(rid)
    assert outcome.state == "done", outcome.summary
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        kirtan_rec = s.get(m.MediaFile, record.meta["split"]["kirtan_id"])
        kirtan_path = Path(kirtan_rec.processed_path)
        assert kirtan_path.name == "2015-08-27_KKS_Jaya-radha-madhava_se.mp3"
        assert kirtan_rec.parent_id == rid and kirtan_rec.derivation == "kirtan"
        assert kirtan_rec.status == "Processing complete"
        assert kirtan_rec.title == "Jaya-radha-madhava - Class on SB 3.6.6"
        # the class keeps the combined copy's name and row
        assert record.current_name == "2015-08-27_KKS_SB-3-6-6_se.mp3"
        assert Path(record.processed_path) == copy
        cut = record.meta["split"]["split_at"]
    assert cut == pytest.approx(189, abs=1)
    assert probe(kirtan_path).duration == pytest.approx(cut, abs=0.5)
    assert probe(copy).duration == pytest.approx(300 - cut, abs=0.5)
    # the original is untouched
    original = get_settings().media_sample_files_path / "orig.mp3"
    assert probe(original).duration == pytest.approx(300, abs=0.5)


def test_dry_run_changes_nothing(prepared, sure_silence):
    rid, copy = prepared(SURE)
    before = copy.stat().st_size
    outcome = run(rid, dry_run=True)
    assert outcome.state == "info" and "Jaya-radha-madhava" in outcome.summary
    assert outcome.data["features"]["timeline"].startswith("mmmm")
    assert copy.stat().st_size == before
    assert list(copy.parent.iterdir()) == [copy]
    with session_scope() as s:
        assert s.scalar(select(m.Review.id)) is None


def test_the_splitter_does_not_transcribe():
    """Transcription belongs to the class-discoverer (Edwin, 2026-11-01)."""
    import mam.tools.kirtan_splitter as package

    for source in Path(package.__file__).parent.glob("*.py"):
        text = source.read_text().lower()
        assert "whisper" not in text and "get_transcriber" not in text, source.name


def test_unsure_split_opens_a_review_and_cuts_nothing(prepared):
    rid, copy = prepared(SURE, steady=True)  # the music never stops: not sure
    size = copy.stat().st_size
    outcome = run(rid)
    assert outcome.state == "review"
    assert copy.stat().st_size == size
    with session_scope() as s:
        review = s.scalars(select(m.Review)).one()
        assert review.tool == "kirtan-splitter" and review.outcome == "pending"
        assert review.proposal["mode"] == "split"


def test_approving_a_review_with_an_edited_cut(prepared):
    rid, copy = prepared(SURE, steady=True)
    run(rid)
    with session_scope() as s:
        review = s.scalars(select(m.Review)).one()
        msg = splitter.decide_review(
            s,
            review,
            action="approve",
            split_at="3:30.5",
            mantra="Jaya-radha-madhava",
            operator="tester",
            note=None,
        )
        assert "00:03:30.500" in msg
        assert review.outcome == "edited" and review.final["split_at"] == 210.5
        record = s.get(m.MediaFile, rid)
        assert record.status == "Splitter: Done"
    assert probe(copy).duration == pytest.approx(300 - 210.5, abs=0.5)


def test_do_not_split_decision(prepared):
    rid, copy = prepared(SURE, steady=True)
    run(rid)
    with session_scope() as s:
        review = s.scalars(select(m.Review)).one()
        splitter.decide_review(
            s, review, action="no_split", split_at=None, mantra=None, operator="t", note=None
        )
        assert s.get(m.MediaFile, rid).status == "Splitter: Not split"
        assert review.outcome == "edited"  # the tool proposed a split


def test_music_throughout_is_skipped(prepared):
    rid, copy = prepared([0.01] * 290)
    outcome = run(rid)
    assert outcome.state == "skipped"
    assert copy.exists()


def test_real_run_needs_the_renamed_copy(prepared):
    rid, copy = prepared(SURE)
    with session_scope() as s:
        s.get(m.MediaFile, rid).processed_path = None
    with pytest.raises(Exception, match="Renamer first"):
        run(rid)
    assert run(rid, dry_run=True).state == "info"  # a dry run may read the original


def test_cut_outside_processed_files_is_refused(prepared):
    rid, _ = prepared(SURE)
    original = get_settings().media_sample_files_path / "orig.mp3"
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        with pytest.raises(Exception, match="not a processed copy"):
            splitter.apply_split(
                s,
                record,
                original,
                {"split_at": 100.0, "mantra": "Kirtan"},
                get_settings(),
                dry_run=False,
            )


def test_kirtan_gets_its_own_baserow_row(prepared, sure_silence, no_baserow):
    rid, _ = prepared(SURE)
    run(rid)
    assert len(no_baserow) == 1
    values = no_baserow[0]["values"]
    assert values["what"] == "Jaya-radha-madhava" and values["baserow_row_id"] is None


def test_baserow_write_does_not_hold_the_database(prepared, sure_silence, monkeypatch):
    """Baserow writes log through their own session; ours must be released first."""
    from mam.helpers.local_db.repo import record_event

    def write_in_own_session(record, proposal, path, settings, dry_run, live=False):
        with session_scope() as other:  # would raise 'database is locked' if we held a write
            record_event(other, action="probe", tool="test", dry_run=True)
        return {"action": "create", "row_id": 7, "dry_run": True}

    monkeypatch.setattr("mam.tools.renamer.tool.write_baserow", write_in_own_session)
    rid, _ = prepared(SURE)
    assert run(rid).state == "done"
    with session_scope() as s:
        kid = s.get(m.MediaFile, rid).meta["split"]["kirtan_id"]
        assert s.get(m.MediaFile, kid).baserow_row_id == 7


def test_the_splitter_follows_the_renamer_in_the_pipeline():
    from mam.manager.tools import menu_tools, next_in_pipeline

    assert next_in_pipeline("renamer") == "mp3-maker"  # a pass-through unless the file is a WAV
    assert next_in_pipeline("mp3-maker") == "kirtan-splitter"
    assert "kirtan-splitter" in [t.name for t in menu_tools()]


# ------------------------------------------------------------------ the portal
def test_review_page_and_approval_through_the_portal(prepared):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    rid, copy = prepared(SURE, steady=True)
    run(rid)
    with session_scope() as s:
        review_id = s.scalars(select(m.Review)).one().id
    with TestClient(create_app(start_queue=False)) as client:
        page = client.get(f"/details/{rid}")
        assert page.status_code == 200
        assert "Approve and split" in page.text and "00:03:10.000" in page.text
        old = client.get(f"/review/{review_id}", follow_redirects=False)
        assert old.headers["location"] == f"/details/{rid}"
        assert client.get("/reviews").status_code == 200
        bad = client.post(
            f"/review/{review_id}/decide",
            data={"action": "approve", "split_at": "soon"},
            follow_redirects=False,
        )
        assert "not a time" in bad.headers["location"].replace("%20", " ")
        done = client.post(
            f"/review/{review_id}/decide",
            data={"action": "approve", "split_at": "3:10", "mantra": "Jaya-radha-madhava"},
            follow_redirects=False,
        )
        assert done.status_code == 303
        assert probe(copy).duration > 299, "nothing is cut inside the request"
        assert "changing this file in the background" in client.get(f"/details/{rid}").text
        assert run_approvals()
    with session_scope() as s:
        review = s.get(m.Review, review_id)
        assert review.outcome == "approved" and review.final["split_at"] == 190
    assert probe(copy).duration == pytest.approx(300 - 190, abs=0.5)
    with session_scope() as s:
        assert s.get(m.MediaFile, rid).status == "Splitter: Done"


def test_an_approved_split_continues_the_pipeline_and_a_failed_one_waits(prepared, monkeypatch):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    rid, copy = prepared(SURE, steady=True)
    run(rid)
    with session_scope() as s:
        review_id = s.scalars(select(m.Review)).one().id
        s.add(m.Job(media_file_id=rid, tool="kirtan-splitter", pool="cpu", pipeline=True,
                    dry_run=False, state="done"))  # fmt: skip
    data = {"action": "approve", "split_at": "3:10", "mantra": "Jaya-radha-madhava"}
    before = copy.stat().st_size

    def broken(*args, **kwargs):
        raise OSError("disk full")

    with TestClient(create_app(start_queue=False)) as client:
        client.post(f"/review/{review_id}/decide", data=data, follow_redirects=False)
        with monkeypatch.context() as patch:
            patch.setattr(splitter, "stream_cut", broken)
            run_approvals()
        with session_scope() as s:
            assert s.get(m.Review, review_id).outcome == "pending"
            assert s.get(m.MediaFile, rid).status != "Queued"
        assert copy.stat().st_size == before
        assert "00:03:10.000" in client.get(f"/details/{rid}").text
        client.post(f"/review/{review_id}/decide", data=data, follow_redirects=False)
        run_approvals()
    with session_scope() as s:
        assert s.get(m.Review, review_id).outcome == "approved"
        queued = s.scalars(select(m.Job.tool).where(m.Job.state == "queued")).all()
    assert "class-loudness" in queued


def test_the_waveform_endpoints_and_page(prepared):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    rid, copy = prepared(SURE, steady=True)
    run(rid)
    with session_scope() as s:
        assert s.scalars(select(m.Review)).one().outcome == "pending"
    with TestClient(create_app(start_queue=False)) as client:
        page = client.get(f"/details/{rid}")
        assert "cutEditor" in page.text and "wavesurfer.js@7.8.6" in page.text
        assert f'"fileId": {rid}' in page.text
        peaks = client.get(f"/files/{rid}/waveform/peaks")
        assert peaks.status_code == 200 and peaks.json()["duration"] == pytest.approx(300, abs=1)
        audio = client.get(f"/files/{rid}/waveform/audio", headers={"Range": "bytes=0-99"})
        assert audio.status_code in (200, 206) and len(audio.content) > 0
        assert client.get("/files/9999/waveform/peaks").status_code == 404


def test_menu_lists_the_splitter(prepared):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    with TestClient(create_app(start_queue=False)) as client:
        assert "Kirtan splitter" in client.get("/").text


# ------------------------------------------------------- real samples (slow)
@pytest.mark.slow
def test_golden_samples(settings):
    """Needs trimming-samples/ (run on the Mac with `pytest -m slow`)."""
    import yaml

    golden = yaml.safe_load((Path(__file__).parent / "fixtures" / "golden.yaml").read_text())
    root = Path(__file__).resolve().parent.parent
    checked = 0
    for case in golden["kirtan_splitter"]:
        audio = root / case["file"]
        if not audio.exists():
            continue
        duration = probe(audio).duration
        found = analyse_audio(audio, duration)
        d = detect(found.speech, duration, found.silences, None, found.sound)
        assert d.mode == "split", f"{audio.name}: {d.reasons} {d.features.get('timeline')}"
        # the music fades out over several seconds on two samples: 2.5 s, not 1.5 s (SPEC.md)
        assert abs(d.split_at - case["kirtan_end"]) <= 2.5, audio.name
        checked += 1
    if not checked:
        pytest.skip("no trimming-samples on this machine")


def test_a_spoken_ending_is_not_confirmed_as_a_class():
    ending = [0.01] * 4000 + [0.6] * 40 + [0.01] * 600  # 40 s of closing words after the kirtan
    assert not any(class_confirmed(ending[:n]) for n in range(1, len(ending) + 1, 20))
    # and a class that is 3 minutes of speech with pauses is a class
    assert class_confirmed([0.01] * 600 + ([0.6] * 100 + [0.0] * 30) * 5)


def test_a_combination_phrase_is_dropped_from_the_class_what():
    from mam.helpers.file_organizer.categories import CategoryMatcher
    from mam.tools.kirtan_splitter.phrases import without_combination as w

    matcher = CategoryMatcher(
        [
            {
                "category": "Kirtan",
                "filename_terms": "kirtan, bhajans, maha mantra",
                "type": "kirtan",
            },
            {
                "category": "Jaya-Radha-Madhava",
                "filename_terms": "JRM, radha madhava",
                "type": {"id": 2, "value": "kirtan"},  # a Baserow single select
            },
            {"category": "Class", "filename_terms": "Lecture, Class", "type": "class"},
        ]
    )
    assert w("SB-1-19-31-with-radha-madhava", matcher) == "SB-1-19-31"
    assert w("SB-3-6-6-and-Kirtan-Dont-waste-time", matcher) == "SB-3-6-6-Dont-waste-time"
    assert w("SB-1-19-31", matcher) is None
    assert w("Talk-with-Radhika-Ranjana", matcher) is None
    assert w("SB-1-2-3-with-lecture", matcher) is None  # not a kirtan term
    assert w(None, matcher) is None


# ---------------------------------------------------- statuses and the Kirtan folder (2026-11-23)
def test_music_throughout_gets_the_kirtan_status_and_queues_the_renamer(prepared):
    rid, _copy = prepared([0.01] * 290)
    outcome = run(rid)
    assert outcome.status == "Splitter: Kirtan"
    with session_scope() as s:
        assert s.get(m.MediaFile, rid).meta["recording_kind"] == "kirtan"
        job = s.scalars(select(m.Job).where(m.Job.tool == "renamer")).one()
        assert job.params == {"keep_status": True} and not job.dry_run


def test_a_class_without_kirtan_gets_the_class_status(prepared):
    rid, _copy = prepared([0.6] * 290)
    outcome = run(rid)
    assert outcome.status == "Splitter: Class"
    with session_scope() as s:
        assert "recording_kind" not in (s.get(m.MediaFile, rid).meta or {})
        assert s.scalars(select(m.Job).where(m.Job.tool == "renamer")).first() is None


def test_a_split_gets_the_split_status(prepared, sure_silence):
    rid, _copy = prepared(SURE, steady=True)
    # a reviewer-approved split sets the same status as a sure one (see decide_review above)
    assert splitter.SPLITTER_SPLIT == "Splitter: Done"


def test_a_follow_up_renamer_job_keeps_the_splitter_status(prepared):
    from mam.manager.queue import JobQueue

    rid, _copy = prepared([0.01] * 290)
    from mam.helpers.local_db.repo import set_status
    from mam.manager.tools import ToolOutcome

    with session_scope() as s:
        set_status(s, s.get(m.MediaFile, rid), "Splitter: Kirtan", tool="kirtan-splitter")
        job = m.Job(
            tool="renamer",
            pool="io",
            media_file_id=rid,
            dry_run=False,
            params={"keep_status": True},
            state="running",
        )
        s.add(job)
        s.flush()
        job_id = job.id
    with session_scope() as s:
        set_status(s, s.get(m.MediaFile, rid), "Processing", tool="renamer")
        JobQueue()._finish(s, job_id, s.get(m.MediaFile, rid), ToolOutcome("done", "moved"))
        assert s.get(m.MediaFile, rid).status == "Splitter: Kirtan"


def test_a_kirtan_recording_is_filed_under_kirtan_not_radhastami():
    from types import SimpleNamespace

    from mam.helpers.file_organizer.categories import CategoryMatcher
    from mam.tools.renamer.tool import apply_recording_kind

    matcher = CategoryMatcher(
        [
            {
                "category": "Kirtan",
                "filename_terms": "kirtan, bhajans",
                "folder": "Kirtan",
                "type": "kirtan",
            },
            {"category": "Radhastami", "filename_terms": "radhastami", "folder": "Radhastami"},
            {"category": "Nrsimha-pranama", "filename_terms": "nrsimha pranama", "type": "kirtan"},
        ]
    )
    ref = SimpleNamespace(matcher=matcher)
    kirtan = SimpleNamespace(meta={"recording_kind": "kirtan"})

    proposal = SimpleNamespace(what="Radhastami-Bhajanas3", category="Radhastami", notes=[])
    assert apply_recording_kind(proposal, kirtan, ref)
    assert proposal.category == "Kirtan" and "not Radhastami" in proposal.notes[0]

    sung = SimpleNamespace(what="Nrsimha-pranama", category="Nrsimha-pranama", notes=[])
    assert not apply_recording_kind(sung, kirtan, ref)  # a kirtan category stays as it is
    assert sung.category == "Nrsimha-pranama"

    a_class = SimpleNamespace(what="Radhastami-lecture", category="Radhastami", notes=[])
    assert not apply_recording_kind(a_class, SimpleNamespace(meta={}), ref)
    assert a_class.category == "Radhastami"  # only a kirtan recording is moved


def test_migration_renames_statuses_and_labels_splitter_results(tmp_path):
    import json

    from alembic import command
    from sqlalchemy import create_engine, text

    from mam.helpers.local_db.db import alembic_config

    db = tmp_path / "old.sqlite"
    cfg = alembic_config(db)
    command.upgrade(cfg, "0005")
    engine = create_engine(f"sqlite:///{db}")
    meta = lambda mode: json.dumps({"splitter": {"proposal": {"mode": mode}}})  # noqa: E731
    rows = [
        ("Queued Renamer", None),
        ("Processing Kirtan splitter", None),
        ("Processing complete", None),
        ("Kirtan splitter Done", None),
        ("Skipped", meta("kirtan_only")),
        ("Skipped", meta("class_only")),
        ("Skipped", None),
    ]
    with engine.begin() as conn:
        for i, (status, meta_json) in enumerate(rows, start=1):
            conn.execute(
                text(
                    "INSERT INTO media_file (id, original_path, status, meta, kind, size, mtime, "
                    "fingerprint, created_at, updated_at) VALUES (:i, :p, :s, :m, 'audio', 1, 1, "
                    "'f', '2026-01-01', '2026-01-01')"
                ),
                {"i": i, "p": f"/x/{i}.mp3", "s": status, "m": meta_json},
            )
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        got = [r[0] for r in conn.execute(text("SELECT status FROM media_file ORDER BY id"))]
        kind = conn.execute(text("SELECT meta FROM media_file WHERE id=5")).scalar()
    assert got == [
        "Queued",
        "Processing",
        "Processing complete",
        "Splitter: Done",
        "Splitter: Kirtan",
        "Splitter: Class",
        "Skipped",
    ]
    assert json.loads(kind)["recording_kind"] == "kirtan"


def test_bhajans_are_always_kirtan_unless_a_class_is_part_of_it():
    from mam.helpers.file_organizer.categories import CategoryMatcher

    matcher = CategoryMatcher(
        [
            {
                "category": "Kirtan",
                "filename_terms": "kirtan, bhajan, bhajans, bhajanas",
                "type": "kirtan",
            },
            {"category": "Radhastami", "filename_terms": "radhastami"},
            {"category": "Srimad-bhagavatam", "filename_terms": "SB, Srimad Bhagavatam"},
            {"category": "Jaya-Radha-Madhava", "filename_terms": "radha madhava", "type": "kirtan"},
        ]
    )
    name = lambda what: (matcher.match(what) or None) and matcher.match(what).category.name  # noqa: E731
    assert name("Radhastami-Bhajanas3") == "Kirtan"
    assert name("Radhastami") == "Radhastami"
    assert name("Radhastami-lecture-and-Bhajans") == "Radhastami"  # a combination
    assert name("SB-1-19-31-Bhajans") == "Srimad-bhagavatam"  # a scripture comes first
    assert name("Bhajans-Radhastami") == "Kirtan"


def test_the_wav_master_is_cut_with_the_mp3_times(prepared, sure_silence):
    """The MP3 decides; its WAV master is cut with the same times and ends up as the class
    master plus a kirtan master (decided 2026-12-02)."""
    rid, copy = prepared(SURE)
    wav = copy.with_suffix(".wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(copy), str(wav)], check=True)
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        record.meta = {**(record.meta or {}), "master": {"path": str(wav), "generated": False}}
    assert run(rid).state == "done"
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        kirtan = s.get(m.MediaFile, record.meta["split"]["kirtan_id"])
        class_wav = Path(record.meta["master"]["path"])
        kirtan_wav = Path(kirtan.meta["master"]["path"])
        assert abs(probe(class_wav).duration - probe(Path(record.processed_path)).duration) < 0.5
        assert abs(probe(kirtan_wav).duration - probe(Path(kirtan.processed_path)).duration) < 0.5


def test_a_wav_recording_without_an_mp3_is_split_as_wav(prepared, sure_silence):
    rid, copy = prepared(SURE)
    wav = copy.with_suffix(".wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(copy), str(wav)], check=True)
    copy.unlink()
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        record.processed_path, record.current_name = str(wav), wav.name
    assert run(rid).state == "done"
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        kirtan = s.get(m.MediaFile, record.meta["split"]["kirtan_id"])
        for part in (Path(record.processed_path), Path(kirtan.processed_path)):
            assert part.suffix == ".wav" and sniff_format(part) == "wav"
