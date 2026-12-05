"""Reset from the Settings page: clean start, originals and Baserow untouched."""

import time
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from mam.errors import MamError
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.manager.app import create_app
from mam.manager.maintenance import ResetOptions, reset
from tests.test_manager import archive, ids, run_queue  # noqa: F401  (fixtures)


@pytest.fixture
def client(settings):
    with TestClient(create_app(start_queue=False)) as c:
        yield c


def wait_for_reset(client) -> str:
    """Poll the progress partial like the page does; returns its text when the reset ended."""
    for _ in range(200):
        text = client.get("/settings/reset/status").text
        if "Reset: " not in text or "progress-bar" not in text:
            return unquote(text)
        time.sleep(0.05)
    raise AssertionError("the reset did not finish")


def test_reset_reports_progress_while_it_runs(client, worked, monkeypatch):
    from mam.manager import maintenance

    seen = []
    real = maintenance.reset

    def slow(options, settings=None, progress=None):
        def spy(step, fraction):
            seen.append((step, fraction))
            progress(step, fraction)
            time.sleep(0.05)

        return real(options, settings, spy)

    monkeypatch.setattr(maintenance, "reset", slow)
    client.post("/settings/reset", data={"confirm": "RESET"}, follow_redirects=False)
    banner = client.get("/nav/status").text
    assert "Reset:" in banner or "Reset done" in wait_for_reset(client)
    wait_for_reset(client)
    assert seen[0][0] == "Making a database backup" and seen[-1] == ("Done", 1.0)
    fractions = [f for _, f in seen]
    assert fractions == sorted(fractions)


def count(model):
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(model))


@pytest.fixture
def worked(client, archive, reference, no_baserow, settings):  # noqa: F811
    """An archive that was imported, renamed for real and partly reviewed."""
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    client.post("/actions", data={"tool": "renamer", "scope": "all", "mode": "run"})
    run_queue()
    with session_scope() as s:
        s.add(m.AliasRule(field="where", token="rdesh", replacement="Radhadesh", occurrences=3))
    return archive


def test_settings_page_shows_what_a_reset_removes(client, worked):
    page = client.get("/settings").text
    assert "Reset the media manager" in page
    assert "<strong>2</strong> file records" in page
    assert "Originals (sample files, trimming samples, inbox, NAS) are never touched." in page


def test_reset_needs_the_word_reset(client, worked):
    response = client.post("/settings/reset", data={"confirm": "yes"}, follow_redirects=False)
    assert "Type RESET" in unquote(response.headers["location"])
    assert count(m.MediaFile) == 2


def test_reset_clears_records_and_copies_but_not_originals(client, worked, settings):
    originals = sorted(p.name for p in worked.rglob("*") if p.is_file())
    assert any(settings.media_processed_files_path.rglob("*.mp3"))
    (settings.media_processed_files_path / ".gitkeep").write_text("")
    transcript = settings.transcriptions_path / "class" / "x.srt"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text("[00:00:00.000] hello\n")

    response = client.post(
        "/settings/reset",
        data={"confirm": "RESET", "processed_files": "on"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/settings"  # started in the background
    outcome = wait_for_reset(client)
    assert "Reset done" in outcome
    for model in (m.MediaFile, m.Job, m.Review, m.WEvidence, m.FileEvent, m.StatusHistory):
        assert count(model) == 0
    assert count(m.AliasRule) == 1  # learned corrections kept by default
    assert not any(
        p for p in settings.media_processed_files_path.rglob("*") if p.name != ".gitkeep"
    )
    assert (settings.media_processed_files_path / ".gitkeep").exists()
    assert not transcript.exists() and not transcript.parent.exists()  # transcripts go too
    assert sorted(p.name for p in worked.rglob("*") if p.is_file()) == originals
    backups = list((settings.local_db_path.parent / "backups").glob("mam-export-*/mam.sqlite"))
    assert len(backups) == 1

    # A fresh import works again after the reset.
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    assert count(m.MediaFile) == 2


def test_reset_can_forget_learned_corrections(worked, settings):
    reset(ResetOptions(processed_files=False, learned=True))
    assert count(m.AliasRule) == 0
    assert any(settings.media_processed_files_path.rglob("*.mp3"))  # copies kept on request


def test_reset_refuses_while_jobs_run(worked):
    with session_scope() as s:
        s.add(m.Job(tool="renamer", pool="io", state="running"))
    with pytest.raises(MamError, match="queued or running"):
        reset(ResetOptions())
    assert count(m.MediaFile) == 2


def test_reset_refuses_when_processed_folder_overlaps_originals(worked, settings, monkeypatch):
    monkeypatch.setattr(settings, "media_processed_files_path", settings.media_sample_files_path)
    with pytest.raises(MamError, match="overlaps an originals folder"):
        reset(ResetOptions())
    assert count(m.MediaFile) == 2


def test_reset_refuses_when_a_folder_is_the_repository(worked, settings, monkeypatch):
    from mam.config import REPO_ROOT

    monkeypatch.setattr(settings, "media_identical_files_path", REPO_ROOT)
    with pytest.raises(MamError, match="Refusing to clear"):
        reset(ResetOptions())
    assert count(m.MediaFile) == 2


def test_an_empty_folder_setting_means_the_default(monkeypatch):
    from mam.config import REPO_ROOT, Settings

    monkeypatch.setenv("MEDIA_IDENTICAL_FILES_PATH", "")
    monkeypatch.setenv("MEDIA_UNPROCESSED_FILES_PATH", "  ")
    s = Settings()
    assert s.media_identical_files_path == REPO_ROOT / "identical-files"
    assert s.media_unprocessed_files_path == REPO_ROOT / "unprocessed-files"


def test_reset_can_delete_earlier_backups_but_keeps_its_own(worked, settings):
    backup_dir = settings.local_db_path.parent / "backups"
    for name in ("mam-export-20200101-000000", "mam-export-20200102-000000"):
        (backup_dir / name).mkdir(parents=True)
        (backup_dir / name / "mam.sqlite").write_text("x")
    (backup_dir / "mine.txt").write_text("keep")
    kept = reset(ResetOptions(processed_files=False))
    assert kept.backups_deleted == 0
    time.sleep(1.1)  # backup folder names have a one-second resolution
    assert (backup_dir / "mam-export-20200101-000000").exists()
    result = reset(ResetOptions(processed_files=False, old_backups=True))
    assert result.backups_deleted == 3  # the two old ones and the first reset's own backup
    assert not (backup_dir / "mam-export-20200101-000000").exists()
    from pathlib import Path

    assert Path(result.backup).is_dir()
    assert (backup_dir / "mine.txt").exists()


def test_reset_keeps_settings_but_turns_baserow_writes_off(client, worked):
    from mam.helpers.local_db.app_settings import (
        baserow_writes_enabled,
        get_setting,
        set_baserow_writes,
        set_option,
    )

    set_option("min_year", 1980)
    set_baserow_writes(True)
    reset(ResetOptions(processed_files=False))
    assert get_setting("min_year") == 1980
    assert not baserow_writes_enabled()


def _log_create(row_id, table_id=1, dry_run=False):
    with session_scope() as s:
        entry = m.BaserowWriteLog(
            table_id=table_id,
            row_id=row_id,
            action="create",
            before=None,
            after={"id": row_id},
            payload={},
            dry_run=dry_run,
            tool="renamer",
        )
        s.add(entry)
        s.flush()
        return entry.id


def test_reset_refuses_to_delete_baserow_rows_while_the_switch_is_off(worked, settings):
    _log_create(11)
    with pytest.raises(MamError, match="switch is off"):
        reset(ResetOptions(baserow_rows=True), settings)
    assert count(m.MediaFile) > 0  # nothing was cleared


def test_reset_deletes_only_the_media_rows_the_portal_created(worked, settings, monkeypatch):
    from mam.helpers.baserow import BaserowClient
    from mam.helpers.local_db.app_settings import set_baserow_writes
    from mam.manager import maintenance

    set_baserow_writes(True)
    live, gone = _log_create(11), _log_create(12)
    _log_create(13, dry_run=True)  # only logged: nothing exists in Baserow
    _log_create(14, table_id=999)  # another table: not a media row
    undone = []

    class Fake:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def undo(self, log_id, dry_run=None):
            if log_id == gone:
                from mam.errors import BaserowError

                raise BaserowError("Baserow GET x failed: 404 ERROR_ROW_DOES_NOT_EXIST")
            undone.append(log_id)

    monkeypatch.setattr(BaserowClient, "__new__", lambda cls, *a, **k: Fake())
    assert [row for _, row in maintenance.created_rows(settings)] == [11, 12]
    result = reset(ResetOptions(baserow_rows=True), settings)
    assert undone == [live] and result.baserow_deleted == 1 and result.baserow_gone == 1


@pytest.mark.parametrize(
    "processed, caches",
    [(False, False), (True, False), (False, True)],
    ids=["records-only", "with-copies", "with-caches"],
)
def test_reset_clears_the_trimmer_work_with_what_it_belongs_to(worked, settings, processed, caches):
    kept = settings.work_dir / "class-trimmer"
    (kept / "heard").mkdir(parents=True)
    (kept / "2-abc-untrimmed.mp3").write_bytes(b"x")
    (kept / "heard" / "abc.json").write_text("{}")
    reset(ResetOptions(processed_files=processed, caches=caches), settings)
    # an untrimmed copy goes with the trimmed copies; what was heard is a cache
    assert (kept / "2-abc-untrimmed.mp3").exists() is not processed
    assert (kept / "heard" / "abc.json").exists() is not caches
