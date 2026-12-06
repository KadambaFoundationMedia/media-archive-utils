"""WAV masters next to their MP3 (decided 2026-12-02)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from sqlalchemy import select

from mam.errors import MamError
from mam.helpers import master as masters
from mam.helpers.audio_optimizer import probe, stream_cut
from mam.helpers.audio_optimizer.formats import sniff_format
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.manager.queue import enqueue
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


def test_the_renamer_only_renames_a_wav_and_the_mp3_maker_makes_the_mp3(
    client, settings, tone, reference, no_baserow
):  # noqa: F811
    tone.unlink()
    root = settings.media_sample_files_path
    make_wav(root / FOLDER / f"{STEM}.wav")
    import_all(client)
    with session_scope() as s:
        file_id = next(iter(ids(s).values()))
    run_renamer(client, [file_id])

    folder = settings.media_processed_files_path / "Srimad-bhagavatam"
    mp3, wav = folder / f"{NAME}.mp3", folder / f"{NAME}.wav"
    assert sniff_format(wav) == "wav" and not mp3.exists()  # the Renamer did not convert
    with session_scope() as s:
        record = s.get(m.MediaFile, file_id)
        assert record.processed_path == str(wav) and record.status == "Renamer Done"

    client.post("/actions", data={"tool": "mp3-maker", "ids": [file_id], "dry_run": "on"})
    run_queue()
    assert not mp3.exists()  # a dry run changes nothing

    client.post("/actions", data={"tool": "mp3-maker", "ids": [file_id]})
    run_queue()
    assert sniff_format(mp3) == "mp3" and sniff_format(wav) == "wav"
    info = probe(mp3)
    assert info.bitrate and abs(info.bitrate - 320_000) < 5_000
    assert abs(info.duration - 20) < 0.3
    with session_scope() as s:
        wav_rec = s.get(m.MediaFile, file_id)
        assert wav_rec.processed_path == str(wav) and wav_rec.status == "Skipped"
        mp3_rec = s.scalars(select(m.MediaFile).where(m.MediaFile.derivation == "mp3")).one()
        assert wav_rec.meta["master_of"] == mp3_rec.id and wav_rec.baserow_row_id is None
        assert mp3_rec.processed_path == str(mp3) and mp3_rec.status == "Convert to MP3 Done"
        assert mp3_rec.original_path == str(root / FOLDER / f"{STEM}.mp3")  # listed beside the WAV
        assert mp3_rec.meta["master"] == {"path": str(wav), "generated": True}
    assert no_baserow[-1]["master"] == wav and no_baserow[-1]["path"] == str(mp3)
    assert (root / FOLDER / f"{STEM}.wav").exists()  # the original is kept


def test_a_wav_next_to_its_mp3_becomes_its_master(client, settings, tone, reference, no_baserow):  # noqa: F811
    tone.unlink()
    root = settings.media_sample_files_path
    wav_name, mp3_name = f"{STEM}.wav", f"{STEM}.mp3"
    wav = make_wav(root / FOLDER / wav_name)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(wav), str(root / FOLDER / mp3_name)],
        check=True,
    )
    import_all(client)
    with session_scope() as s:
        by_name = ids(s)
    run_renamer(client, [by_name[wav_name], by_name[mp3_name]])

    folder = settings.media_processed_files_path / "Srimad-bhagavatam"
    assert sorted(p.name for p in folder.iterdir()) == [f"{NAME}.mp3", f"{NAME}.wav"]
    with session_scope() as s:
        mp3_rec = s.get(m.MediaFile, by_name[mp3_name])
        wav_rec = s.get(m.MediaFile, by_name[wav_name])
        assert mp3_rec.meta["master"]["path"] == str(folder / f"{NAME}.wav")
        assert mp3_rec.meta["master"]["generated"] is False
        assert wav_rec.status == "Skipped" and wav_rec.meta["master_of"] == mp3_rec.id
        assert wav_rec.baserow_row_id is None  # no second row
    assert [c["file"] for c in no_baserow] == [by_name[mp3_name]]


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


def test_names_of_one_recording_need_not_be_identical(tmp_path):
    folder = tmp_path / "JANMASTAMI LJUBLANA 2015"
    pair = [
        ("150905_0124_initiation.wav", "150905_0124_D_initiation.mp3"),
        ("150905_0125-janmastami.wav", "150905_0125_D_janmastami.mp3"),
    ]
    for wav, mp3 in pair:
        assert masters.same_name(folder / wav, folder / mp3) == "prefix"
    # another recording of the same day, and another folder, are not the same recording
    assert masters.same_name(folder / pair[0][0], folder / pair[1][1]) is None
    assert masters.same_name(folder / "a_b.wav", tmp_path / "a_b.mp3") is None
    assert masters.same_name(folder / "a_b.wav", folder / "A_B.mp3") == "exact"


def test_a_similar_name_needs_a_similar_length(client, settings, tone):  # noqa: F811
    tone.unlink()
    root = settings.media_sample_files_path / "ljubljana"
    wav = make_wav(root / "150905_0124_initiation.wav", 20)
    mp3 = root / "150905_0124_D_initiation.mp3"
    other = root / "150905_0124_D_other.mp3"
    for target, seconds in ((mp3, 20), (other, 60)):
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=d={seconds}", str(target)],
            check=True,
        )
    import_all(client)
    with session_scope() as s:
        record = s.scalars(select(m.MediaFile).where(m.MediaFile.original_path == str(wav))).one()
        twin = masters.find_companion(s, record, wav)
        assert twin is not None and twin.original_path == str(mp3)
        s.query(m.MediaFile).filter(m.MediaFile.original_path == str(mp3)).delete()
        assert masters.find_companion(s, record, wav) is None  # the 60 s file is not a twin


def _pair(client, settings):
    root = settings.media_sample_files_path
    wav = make_wav(root / FOLDER / f"{STEM}.wav")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(wav), str(root / FOLDER / f"{STEM}.mp3")],
        check=True,
    )
    import_all(client)
    with session_scope() as s:
        return ids(s)


def test_a_wav_noted_as_master_but_never_placed_is_placed_by_convert_to_mp3(
    client, settings, tone, reference, no_baserow
):  # noqa: F811
    tone.unlink()
    by_name = _pair(client, settings)
    wav_id, mp3_id = by_name[f"{STEM}.wav"], by_name[f"{STEM}.mp3"]
    # earlier code left the WAV skipped and noted, with nothing placed next to the MP3
    with session_scope() as s:
        s.get(m.MediaFile, wav_id).meta = {"master_of": mp3_id}
    run_renamer(client, [mp3_id])
    folder = settings.media_processed_files_path / "Srimad-bhagavatam"
    for wav in folder.glob("*.wav"):
        wav.unlink()
    with session_scope() as s:
        record = s.get(m.MediaFile, mp3_id)
        meta = dict(record.meta)
        meta.pop("master", None)
        record.meta = meta
    client.post("/actions", data={"tool": "mp3-maker", "ids": [wav_id]})
    run_queue()
    assert (folder / f"{NAME}.wav").exists()
    with session_scope() as s:
        assert s.get(m.MediaFile, wav_id).current_name == f"{NAME}.wav"
        assert masters.master_path(s.get(m.MediaFile, mp3_id)) == folder / f"{NAME}.wav"


def test_an_approved_mp3_still_gets_its_wav_master(client, settings, tone, reference, no_baserow):  # noqa: F811
    tone.unlink()
    by_name = _pair(client, settings)
    mp3_id = by_name[f"{STEM}.mp3"]
    run_renamer(client, [mp3_id])
    folder = settings.media_processed_files_path / "Srimad-bhagavatam"
    for wav in folder.glob("*.wav"):
        wav.unlink()
    with session_scope() as s:
        record = s.get(m.MediaFile, mp3_id)
        meta = {k: v for k, v in record.meta.items() if k != "master"}
        meta["confirmed"] = {"final_name": record.current_name, "by": "tester"}
        record.meta = meta
    run_renamer(client, [mp3_id])  # "nothing new" must not skip the master
    assert (folder / f"{NAME}.wav").exists()


def test_the_form_of_a_converted_wav_accepts_the_mp3_name(
    client, settings, tone, reference, no_baserow
):  # noqa: F811
    tone.unlink()
    root = settings.media_sample_files_path
    make_wav(root / FOLDER / f"{STEM}.wav")
    import_all(client)
    with session_scope() as s:
        file_id = next(iter(ids(s).values()))
    run_renamer(client, [file_id])
    client.post("/actions", data={"tool": "mp3-maker", "ids": [file_id]})
    run_queue()
    with session_scope() as s:
        mp3_id = s.scalars(select(m.MediaFile.id).where(m.MediaFile.derivation == "mp3")).one()
    for name, ok in ((f"{NAME}.mp3", True), (f"{NAME}.wav", False)):
        response = client.post(
            f"/files/{mp3_id}/edit/sync", data={"filename": name, "changed": "filename"}
        )
        problems = response.json()["problems"]
        assert (not problems) if ok else any("extension must stay .mp3" in p for p in problems)
    # the WAV master follows the MP3's name: saving it is refused
    from mam.tools.renamer import editing

    with session_scope() as s, __import__("pytest").raises(MamError, match="master of file"):
        editing.save(s, s.get(m.MediaFile, file_id), {"filename": f"{NAME}.mp3"}, "tester")


def test_wav_master_is_not_listed_as_a_file():
    from mam.manager.queries import FileFilter, list_files

    with session_scope() as s:
        s.add(
            m.MediaFile(
                fingerprint="a", original_path="/x/a.mp3", kind="audio", size=1, mtime=1.0, meta={}
            )
        )
        s.add(
            m.MediaFile(
                fingerprint="b",
                original_path="/x/a.wav",
                kind="audio",
                size=1,
                mtime=1.0,
                meta={"master_of": 1},
            )
        )
        s.flush()
        rows, total = list_files(s, FileFilter(status="__all"))
        assert total == 1 and rows[0].original_path.endswith(".mp3")


def test_entry_with_a_master_shows_the_files_icon_and_label(client, reference):
    with session_scope() as s:
        rec = m.MediaFile(
            fingerprint="a",
            original_path="/x/a.mp3",
            kind="audio",
            size=1,
            mtime=1.0,
            meta={"master": {"path": "/p/a.wav"}},
        )
        s.add(rec)
        s.flush()
        fid = rec.id
    assert "multi-file" in client.get("/?status=__all").text
    page = client.get(f"/details/{fid}").text
    assert "Files (2)" in page and "WAV master" in page and "a.wav" in page


def test_the_renamer_holds_no_database_lock_while_it_tags_a_file_with_a_master(
    client, settings, tone, reference, no_baserow, monkeypatch
):  # noqa: F811
    """Seen 2026-12-06: the Renamer on a converted MP3 had written through its session (the
    master follows the rename) and then tagged through a second one; SQLite made that wait 30 s
    and fail, and every other job with it ("database is locked", 9 of 15 conversions failed)."""
    import sqlite3

    from mam.tools.renamer import tool as renamer_tool

    tone.unlink()
    root = settings.media_sample_files_path
    make_wav(root / FOLDER / f"{STEM}.wav")
    import_all(client)
    with session_scope() as s:
        file_id = next(iter(ids(s).values()))
    run_renamer(client, [file_id])

    real, locked = renamer_tool.apply_tags, []

    def probe_lock(*args, **kwargs):
        con = sqlite3.connect(settings.local_db_path, timeout=0.2)
        try:
            con.execute("BEGIN IMMEDIATE")  # fails with "database is locked" if a writer waits
            con.rollback()
        except sqlite3.OperationalError:
            locked.append(True)
        finally:
            con.close()
        return real(*args, **kwargs)

    client.post("/actions", data={"tool": "mp3-maker", "ids": [file_id]})
    run_queue()
    with session_scope() as s:
        mp3_id = s.scalars(select(m.MediaFile.id).where(m.MediaFile.derivation == "mp3")).one()
        enqueue(
            s, "renamer", [mp3_id], dry_run=False,
            params={"evidence": {"what": "SB-1-19-30-Dont-Waste-Time", "source": "test"}},
        )  # fmt: skip
    monkeypatch.setattr(renamer_tool, "apply_tags", probe_lock)
    run_queue()  # renames the MP3, and its WAV master follows
    assert not locked
    folder = settings.media_processed_files_path / "Srimad-bhagavatam"
    assert any("Dont-Waste-Time" in p.name for p in folder.glob("*.wav"))


def test_form_filename_of_converted_mp3_takes_mp3_extension(tmp_path, reference):
    from mam.helpers.local_db import models as m
    from mam.tools.renamer.editing import initial_values

    record = m.MediaFile(
        original_path=str(tmp_path / "R09_0003.mp3"),
        current_name="2007-MM-DD_KKS_Simhachalam-de-3.mp3",
        kind="audio",
        meta={"confirmed": {"final_name": "2007-MM-DD_KKS_Simhachalam-de-3.wav"}},
    )
    assert initial_values(record)["filename"].endswith(".mp3")


def test_saving_a_converted_mp3_holds_no_database_lock_while_it_tags(
    client, settings, tone, reference, no_baserow, monkeypatch
):  # noqa: F811
    """Seen 2026-12-06: Save renamed the WAV master through its session, then tagged through a
    second one: "database is locked" after 30 s."""
    import sqlite3

    from mam.tools.renamer import editing

    tone.unlink()
    root = settings.media_sample_files_path
    make_wav(root / FOLDER / f"{STEM}.wav")
    import_all(client)
    with session_scope() as s:
        file_id = next(iter(ids(s).values()))
    run_renamer(client, [file_id])
    client.post("/actions", data={"tool": "mp3-maker", "ids": [file_id]})
    run_queue()

    real, locked = editing.apply_tags, []

    def probe_lock(*args, **kwargs):
        con = sqlite3.connect(settings.local_db_path, timeout=0.2)
        try:
            con.execute("BEGIN IMMEDIATE")
            con.rollback()
        except sqlite3.OperationalError:
            locked.append(True)
        finally:
            con.close()
        return real(*args, **kwargs)

    monkeypatch.setattr(editing, "apply_tags", probe_lock)
    with session_scope() as s:
        mp3 = s.scalars(select(m.MediaFile).where(m.MediaFile.derivation == "mp3")).one()
        values = editing.initial_values(mp3)
        values["filename"] = values["filename"].replace("_KKS_", "_KKS_Renamed-")
        values["baserow_row_id"] = editing.SKIP_ROW
        editing.save(s, mp3, values, "test")
    assert not locked
