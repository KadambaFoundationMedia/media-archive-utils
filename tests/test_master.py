"""WAV masters next to their MP3 (decided 2026-12-02)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from sqlalchemy import select

from mam.helpers import master as masters
from mam.helpers.audio_optimizer import probe, stream_cut
from mam.helpers.audio_optimizer.formats import sniff_format
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from tests.test_manager import archive, client, ids, run_queue  # noqa: F401

FOLDER = "From JVD (8.9.11)"
STEM = "KKS_S.B. 1.19.30_28.8.11_Oslo_"
NAME = "2011-08-28_KKS_SB-1-19-30_Oslo-no"


def make_wav(path: Path, seconds: int = 20) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=d={seconds}", "-y", str(path)],
        check=True,
    )
    return path


def run_renamer(client, ids_):
    client.post("/actions", data={"tool": "renamer", "ids": ids_})
    run_queue()


def import_all(client):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()


def test_only_a_wav_gives_a_master_and_a_320k_mp3(client, settings, tone, reference, no_baserow):  # noqa: F811
    tone.unlink()
    root = settings.media_sample_files_path
    make_wav(root / FOLDER / f"{STEM}.wav")
    import_all(client)
    with session_scope() as s:
        file_id = next(iter(ids(s).values()))
    run_renamer(client, [file_id])

    folder = settings.media_processed_files_path / "Srimad-bhagavatam"
    mp3, wav = folder / f"{NAME}.mp3", folder / f"{NAME}.wav"
    assert sniff_format(mp3) == "mp3" and sniff_format(wav) == "wav"
    info = probe(mp3)
    assert info.bitrate and abs(info.bitrate - 320_000) < 5_000
    assert abs(info.duration - 20) < 0.3
    with session_scope() as s:
        record = s.get(m.MediaFile, file_id)
        assert record.processed_path == str(mp3)
        assert record.meta["master"] == {"path": str(wav), "generated": True}
    assert no_baserow[-1]["master"] == wav  # goes to audio_wav_location
    assert (root / FOLDER / f"{STEM}.wav").exists()  # the original is kept


def test_a_wav_next_to_its_mp3_becomes_its_master(client, settings, tone, reference, no_baserow):  # noqa: F811
    tone.unlink()
    root = settings.media_sample_files_path
    wav = make_wav(root / FOLDER / f"{STEM}.wav")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(wav), str(root / FOLDER / f"{STEM}.mp3")],
        check=True,
    )
    import_all(client)
    with session_scope() as s:
        by_name = ids(s)
    run_renamer(client, [by_name[f"{STEM}.wav"], by_name[f"{STEM}.mp3"]])

    folder = settings.media_processed_files_path / "Srimad-bhagavatam"
    assert sorted(p.name for p in folder.iterdir()) == [f"{NAME}.mp3", f"{NAME}.wav"]
    with session_scope() as s:
        mp3_rec = s.get(m.MediaFile, by_name[f"{STEM}.mp3"])
        wav_rec = s.get(m.MediaFile, by_name[f"{STEM}.wav"])
        assert mp3_rec.meta["master"]["path"] == str(folder / f"{NAME}.wav")
        assert mp3_rec.meta["master"]["generated"] is False
        assert wav_rec.status == "Skipped" and wav_rec.meta["master_of"] == mp3_rec.id
        assert wav_rec.baserow_row_id is None  # no second row
    assert [c["file"] for c in no_baserow] == [by_name[f"{STEM}.mp3"]]


def test_different_lengths_are_not_the_same_recording(client, settings, tone):  # noqa: F811
    tone.unlink()
    root = settings.media_sample_files_path
    wav = make_wav(root / FOLDER / f"{STEM}.wav", 20)
    # a 40 s MP3 of the same name next to a 20 s WAV
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=40",
         str(root / FOLDER / f"{STEM}.mp3")],
        check=True,
    )  # fmt: skip
    import_all(client)
    with session_scope() as s:
        record = s.scalars(select(m.MediaFile).where(m.MediaFile.original_path == str(wav))).one()
        assert masters.find_companion(s, record, wav) is None


def test_the_master_follows_the_mp3_name_and_goes_with_it(settings, tone):  # noqa: F811
    folder = settings.media_processed_files_path / "x"
    wav = make_wav(folder / "a.wav")
    mp3 = folder / "a.mp3"
    mp3.write_bytes(b"x")
    with session_scope() as s:
        record = m.MediaFile(
            fingerprint="f", size=1, mtime=0, kind="audio", meta={"master": {"path": str(wav)}}
        )
        s.add(record)
        s.flush()
        renamed = folder / "b.mp3"
        assert masters.follow_rename(s, record, renamed, tool="t", settings=settings)
        assert (folder / "b.wav").exists() and not wav.exists()
        assert record.meta["master"]["path"] == str(folder / "b.wav")
        assert masters.trash_master(record, settings)
        assert not (folder / "b.wav").exists() and "master" not in record.meta


def test_cutting_the_master_with_the_mp3_times(settings, tone):  # noqa: F811
    folder = settings.media_processed_files_path
    wav = make_wav(folder / "m.wav", 20)
    masters.cut_like(wav, wav, [(2.0, 8.0), (10.0, 14.0)])
    assert abs(probe(wav).duration - 10.0) < 0.2
    assert stream_cut  # the same cutter the MP3 uses
