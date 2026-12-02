from __future__ import annotations

import subprocess

from mam.helpers.audio_optimizer import probe, stream_cut
from mam.helpers.audio_optimizer.formats import real_suffix, sniff_format


def _wav_named_mp3(tmp_path):
    wav = tmp_path / "rec.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=20", "-y", str(wav)], check=True
    )
    fake = tmp_path / "rec.mp3"
    wav.rename(fake)
    return fake


def test_a_wav_named_mp3_is_recognised(tmp_path):
    fake = _wav_named_mp3(tmp_path)
    assert sniff_format(fake) == "wav"
    assert real_suffix(fake) == ".wav"
    assert real_suffix(tmp_path / "other.m4a") == ".m4a"  # not checked, kept


def test_a_wav_named_mp3_can_be_cut_by_stream_copy(tmp_path, settings):
    fake = _wav_named_mp3(settings.media_processed_files_path)
    out = settings.media_processed_files_path / "cut.mp3"
    stream_cut(fake, out, [(2.0, 8.0)], dry_run=False)
    assert abs(probe(out).duration - 6.0) < 0.2
    assert sniff_format(out) == "wav"  # no ID3 tag put in front of the data
