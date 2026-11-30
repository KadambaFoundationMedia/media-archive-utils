"""A Baserow row is written only once the recording has a WHAT (decided 2026-11-30)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from mam.config import get_settings
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.helpers.local_db.app_settings import set_baserow_writes
from mam.helpers.local_db.repo import register_original
from mam.manager.queue import enqueue
from mam.manager.tools import JobContext
from mam.tools.renamer.tool import baserow_summary, run_renamer, write_baserow
from tests.conftest import make_tone


class NoBaserow:
    def __init__(self, *args, **kwargs):
        raise AssertionError("Baserow must not be touched without a WHAT")


@pytest.fixture
def imported(settings, reference, monkeypatch):
    monkeypatch.setenv("RENAMER_FLAG_NO_WHAT", "false")  # the default outside the tests
    get_settings.cache_clear()

    def make(name, meta=None):
        path = make_tone(get_settings().media_sample_files_path / name, seconds=2)
        with session_scope() as s:
            record = register_original(s, path)
            if meta:
                record.meta = meta
            return record.id

    return make


def rename(file_id, params=None):
    with session_scope() as s:
        enqueue(s, "renamer", [file_id], dry_run=False)
        s.flush()
        job_id = s.scalar(select(m.Job.id).order_by(m.Job.id.desc()))
    with session_scope() as s:
        record = s.get(m.MediaFile, file_id)
        ctx = JobContext(job_id, s, get_settings(), False, params or {}, record)
        outcome = run_renamer(ctx)
        s.get(m.Job, job_id).state = "done"
        return outcome


def test_no_row_without_a_what(imported, monkeypatch):
    set_baserow_writes(True)
    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", NoBaserow)
    rid = imported("2008-01-04-2.mp3")
    out = rename(rid)
    assert out.state == "done", out.summary
    assert "written once the recording has a WHAT" in out.summary
    with session_scope() as s:
        assert s.get(m.MediaFile, rid).baserow_row_id is None
        assert not s.scalars(select(m.BaserowWriteLog)).all()


def test_nobody_writes_a_row_without_a_what(imported, monkeypatch):
    """Also not an approval or a save: they go through the same function."""
    set_baserow_writes(True)
    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", NoBaserow)
    rid = imported("2008-01-04-3.mp3")
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        data = {"what": None, "title": "2008-01-04-3", "baserow_row_id": 3146}
        result = write_baserow(record, data, record.original_path, get_settings(), False, live=True)
    assert result["action"] == "deferred" and result["row_id"] is None
    assert "once the recording has a WHAT" in baserow_summary(result)


@pytest.mark.parametrize("asked", [False, True])
def test_the_row_is_written_when_a_tool_finds_the_verse(imported, monkeypatch, asked):
    monkeypatch.setenv("RENAMER_FLAG_NO_WHAT", "true" if asked else "false")
    get_settings.cache_clear()
    written = []
    monkeypatch.setattr(
        "mam.tools.renamer.tool.write_baserow",
        lambda record, data, *a, **k: written.append(data["what"]) or {"action": "create"},
    )
    rid = imported("2008-01-04-4.mp3")
    out = rename(rid, {"evidence": {"what": "BG-2-51", "source": "class-discoverer"}})
    # the question "no WHAT" is answered, also when the review for it is switched on
    assert out.state == "done", out.summary
    assert written == ["BG-2-51"]


def test_singing_throughout_without_a_name_is_a_kirtan_and_gets_its_row(imported, monkeypatch):
    written = []
    monkeypatch.setattr(
        "mam.tools.renamer.tool.write_baserow",
        lambda record, data, *a, **k: written.append(data["what"]) or {"action": "create"},
    )
    rid = imported("2008-01-04-5.mp3", meta={"recording_kind": "kirtan"})
    out = rename(rid, {"keep_status": True})
    assert out.state == "done" and written == ["Kirtan"], out.summary
