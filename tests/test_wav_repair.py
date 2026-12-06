"""Damaged WAV files (decided 2026-12-06): a header lost with the first sectors, an empty start."""

from __future__ import annotations

import struct
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from mam.errors import CorruptedMedia, MamError
from mam.helpers import wav_repair
from mam.helpers.audio_optimizer import probe
from mam.helpers.audio_optimizer.formats import sniff_format
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from tests.test_manager import archive, client, ids, run_queue  # noqa: F401
from tests.test_master import FOLDER, NAME, STEM, import_all, run_renamer

SECOND = 44100 * 4


def tone_wav(path: Path, seconds: int, freq: int = 440) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=f={freq}:d={seconds}",
         "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", "-y", str(path)],
        check=True,
    )  # fmt: skip
    return path


def damage(path: Path, empty_s: int) -> Path:
    """Like R09_0019.WAV: the first `empty_s` seconds (and so the header) are zeros, with a few
    stray bytes of an SD card in them."""
    raw = bytearray(path.read_bytes())
    raw[: empty_s * SECOND] = bytes(empty_s * SECOND)
    raw[5000:5016] = b"\x03\xca" + b"SM267BA" + bytes(7)
    path.write_bytes(raw)
    return path


def test_a_wav_without_header_is_diagnosed_and_repaired(tmp_path):
    wav = damage(tone_wav(tmp_path / "R09_0019.WAV", 20), 12)
    with pytest.raises(CorruptedMedia):
        probe(wav)
    diag = wav_repair.diagnose(wav, readable=False)
    assert diag.kind == "no-header" and (diag.rate, diag.channels) == (44100, 2)
    assert diag.format_source == "assumed recorder format"
    assert abs(diag.lead_s - 12) < 1.0 and abs(diag.duration_s - 8) < 1.0

    out = tmp_path / "fixed.wav"
    wav_repair.write_repaired(wav, out, diag)
    assert sniff_format(out) == "wav"
    assert abs(probe(out).duration - diag.duration_s) < 0.05
    with pytest.raises(MamError):  # never over an existing file
        wav_repair.write_repaired(wav, out, diag)


def test_the_format_comes_from_the_wavs_next_to_it(tmp_path):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=2", "-ar", "22050", "-ac", "1",
         "-y", str(tmp_path / "other.wav")],
        check=True,
    )  # fmt: skip
    assert wav_repair.sibling_format(tmp_path / "x.wav") == (22050, 1, 16)


def test_a_short_empty_start_is_kept_and_noise_is_not_repaired(tmp_path):
    wav = damage(tone_wav(tmp_path / "a.wav", 20), 4)
    assert wav_repair.diagnose(wav, readable=False).lead_s == 0
    noise = tmp_path / "n.wav"
    noise.write_bytes(bytes(2000) + bytes((i * 7919 + i * i) % 251 for i in range(2_000_000)))
    with pytest.raises(MamError):
        wav_repair.diagnose(noise, readable=False)
    assert wav_repair.diagnose(wav, readable=True).damaged is False


def test_a_header_whose_chunk_sizes_are_wrong_is_rewritten(tmp_path):
    wav = tone_wav(tmp_path / "b.wav", 5)
    raw = bytearray(wav.read_bytes())
    raw[16:20] = struct.pack("<I", 0)  # a broken fmt chunk size: ffprobe cannot read it
    wav.write_bytes(raw)
    with pytest.raises(CorruptedMedia):
        probe(wav)
    diag = wav_repair.diagnose(wav, readable=False)
    wav_repair.write_repaired(wav, tmp_path / "fixed.wav", diag)
    assert abs(probe(tmp_path / "fixed.wav").duration - 5) < 0.2


def test_the_mp3_maker_repairs_the_processed_copy_first(
    client, settings, tone, reference, no_baserow
):  # noqa: F811
    tone.unlink()
    root = settings.media_sample_files_path
    original = damage(tone_wav(root / FOLDER / f"{STEM}.wav", 20), 12)
    before = original.read_bytes()
    import_all(client)
    with session_scope() as s:
        file_id = next(iter(ids(s).values()))
    run_renamer(client, [file_id])
    folder = settings.media_processed_files_path / "Srimad-bhagavatam"
    wav, mp3 = folder / f"{NAME}.wav", folder / f"{NAME}.mp3"

    client.post("/actions", data={"tool": "mp3-maker", "ids": [file_id], "dry_run": "on"})
    run_queue()
    assert not mp3.exists() and wav.read_bytes() == before  # a dry run changes nothing

    client.post("/actions", data={"tool": "mp3-maker", "ids": [file_id]})
    run_queue()
    assert original.read_bytes() == before  # the original is never touched
    assert (
        abs(probe(wav).duration - 8) < 1.0 and abs(probe(mp3).duration - probe(wav).duration) < 0.3
    )
    with session_scope() as s:
        rec = s.get(m.MediaFile, file_id)
        kept = Path(rec.meta["wav_repair"]["damaged_copy"])
        assert kept.read_bytes() == before and rec.meta["wav_repair"]["kind"] == "no-header"
        event = s.scalars(select(m.FileEvent).where(m.FileEvent.action == "repair_wav")).one()
        assert event.media_file_id == file_id
