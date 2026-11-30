"""A media row that was deleted in Baserow must not make a tool fail (2026-11-30)."""

from __future__ import annotations

import httpx
import pytest
import respx

from mam.config import get_settings
from mam.errors import BaserowRowMissing
from mam.helpers.baserow import BaserowClient
from mam.helpers.baserow.client import WriteResult
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.helpers.local_db.app_settings import set_baserow_writes
from mam.helpers.local_db.repo import register_original
from mam.tools.content_discoverer import tool as content
from mam.tools.renamer.tool import baserow_summary, write_baserow
from tests.conftest import make_tone


def test_the_client_names_a_missing_row():
    with respx.mock(base_url="https://baserow.test/api/database") as api:
        api.get("/rows/table/1/3302/").mock(
            return_value=httpx.Response(
                404, json={"error": "ERROR_ROW_DOES_NOT_EXIST", "detail": "gone"}
            )
        )
        with pytest.raises(BaserowRowMissing):
            BaserowClient().get_row(1, 3302)


class Rows:
    """Row 3302 is deleted; creating gives row 900."""

    media_table = 1
    calls: list = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_row(self, table, row_id):
        if row_id == 3302:
            raise BaserowRowMissing("row 3302 does not exist")
        return {}

    def update_row(self, table, row_id, values, **kwargs):
        self.get_row(table, row_id)
        Rows.calls.append(("update", row_id, kwargs["dry_run"]))
        return WriteResult(1, kwargs["dry_run"], row_id, values)

    def create_row(self, table, values, **kwargs):
        Rows.calls.append(("create", None, kwargs["dry_run"]))
        return WriteResult(2, kwargs["dry_run"], None if kwargs["dry_run"] else 900, values)


@pytest.fixture
def record(settings, reference, monkeypatch):
    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", Rows)
    Rows.calls = []
    original = make_tone(settings.media_sample_files_path / "o.mp3", seconds=2)
    with session_scope() as s:
        return register_original(s, original).id


def proposal(row_id):
    return {
        "title": "SB 1.19.31",
        "languages": ["English"],
        "original_path": "/a/o.mp3",
        "when": "2011-08-29",
        "baserow_row_id": row_id,
    }


def write(file_id, data):
    with session_scope() as s:
        rec = s.get(m.MediaFile, file_id)
        final = get_settings().media_processed_files_path / "x.mp3"
        result = write_baserow(rec, data, final, get_settings(), dry_run=False)
        if result.get("row_id"):
            rec.baserow_row_id = result["row_id"]
        return result


def test_a_deleted_row_is_replaced_by_a_new_one(record):
    set_baserow_writes(True)
    data = proposal(3302)
    result = write(record, data)
    assert result["action"] == "create" and result["row_id"] == 900
    assert result["gone_row"] == 3302 and data["baserow_row_id"] == 900
    assert "row 3302 no longer exists" in baserow_summary(result)
    # a stale id a person confirmed earlier is not tried again, so no second new row
    again = write(record, proposal(3302))
    assert again["action"] == "update" and again["row_id"] == 900
    assert [c[0] for c in Rows.calls] == ["create", "update"]


def test_with_writes_off_the_new_row_is_only_logged(record):
    result = write(record, proposal(3302))
    assert result["action"] == "create" and result["dry_run"] and Rows.calls[-1][2]
    with session_scope() as s:
        assert s.get(m.MediaFile, record).baserow_row_id is None


def test_the_content_discoverer_unlinks_a_deleted_row_instead_of_failing(record):
    set_baserow_writes(True)
    with session_scope() as s:
        rec = s.get(m.MediaFile, record)
        rec.baserow_row_id = 3302
        s.commit()
        values = {"themes": "A", "media_description": "B", "youtube_desc": True}
        assert content.existing_conflicts(rec, values, get_settings()) == {}
        result = content.write_content(rec, values, get_settings(), dry_run=False)
        assert result["action"] == "none" and "3302 no longer exists" in result["note"]
        assert "3302 no longer exists" in content.baserow_summary(result)
    with session_scope() as s:
        rec = s.get(m.MediaFile, record)
        assert rec.baserow_row_id is None and rec.meta["gone_rows"] == [3302]
