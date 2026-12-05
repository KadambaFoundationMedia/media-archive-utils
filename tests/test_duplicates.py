"""Duplicate Baserow media rows: candidate groups and merging."""

import pytest

from mam.errors import BaserowError
from mam.helpers.baserow import BaserowClient
from mam.helpers.baserow import duplicates as dup
from mam.helpers.baserow.client import Field, WriteResult
from mam.tools.renamer.knowledge import MediaRow
from tests.test_manager import client  # noqa: F401


def row(i, date, title, tag=None, place=None):
    return MediaRow(i, date, "Srimad-bhagavatam", place, None, tag, title)


def groups(reference, *rows):
    reference.media_by_date.clear()
    for r in rows:
        reference.media_by_date.setdefault(r.date, []).append(r)
    return dup.find_groups(reference)


def test_same_verse_on_the_same_day_is_a_candidate(reference):
    found = groups(
        reference,
        row(1, "2011-08-28", "SB 1.19.30 - Dont Waste Time", "1.19.30"),
        row(2, "2011-08-28", "Class", "1.19.30"),
    )
    assert [[r.id for r in g.rows] for g in found] == [[1, 2]]
    assert found[0].why == ["same verse"]


def test_shared_title_words_are_a_candidate(reference):
    found = groups(
        reference,
        row(1, "2012-01-22", "Humility and the Art of Listening"),
        row(2, "2012-01-22", "The Art of Listening and Humility"),
    )
    assert len(found) == 1 and found[0].why == ["same title words"]


def test_different_verse_or_place_or_day_is_not(reference):
    assert not groups(
        reference,
        row(1, "2011-08-28", "Same title here", "1.19.30"),
        row(2, "2011-08-28", "Same title here", "1.19.31"),
        row(3, "2011-08-30", "Same title here", "1.19.30"),
        row(4, "2011-08-29", "Same title here", None, "Oslo"),
        row(5, "2011-08-29", "Same title here", None, "Brno"),
    )


@pytest.fixture
def fake_client(monkeypatch):
    rows = {
        1: {"id": 1, "title": "SB 1.19.30", "tag": "1.19.30", "notes": "", "category": None},
        2: {
            "id": 2,
            "title": "Other",
            "tag": "",
            "notes": "from the file",
            "category": {"id": 5, "value": "Srimad-bhagavatam", "color": "x"},
            "audio_file_location": "/a.mp3",
        },
    }
    calls = {"update": [], "delete": []}
    fields = {
        "title": Field("title", "text", {}),
        "tag": Field("tag", "text", {}),
        "notes": Field("notes", "long_text", {}),
        "category": Field("category", "single_select", {"Srimad-bhagavatam": 5}),
        "audio_file_location": Field("audio_file_location", "text", {}),
        "id": Field("id", "number", {}),
    }
    monkeypatch.setattr(BaserowClient, "media_table", property(lambda self: 1))
    monkeypatch.setattr(BaserowClient, "fields", lambda self, t, refresh=False: fields)
    monkeypatch.setattr(BaserowClient, "get_row", lambda self, t, r: dict(rows[r]))

    def update(self, table, rid, values, **kw):
        calls["update"].append((rid, values))
        return WriteResult(1, False, rid, values)

    def delete(self, table, rid, **kw):
        calls["delete"].append(rid)
        return WriteResult(2, False, rid, {})

    monkeypatch.setattr(BaserowClient, "update_row", update)
    monkeypatch.setattr(BaserowClient, "delete_row", delete)
    return calls


def test_merge_fills_the_kept_row_and_deletes_the_other(settings, fake_client):
    from mam.helpers.local_db.app_settings import set_baserow_writes

    set_baserow_writes(True)
    done = dup.merge(settings, 1, [2, 1])
    assert done["deleted"] == 1
    ((rid, values),) = fake_client["update"]
    assert rid == 1
    assert values["category"] == "Srimad-bhagavatam"
    assert values["audio_file_location"] == "/a.mp3"
    assert "id" not in values
    assert values["notes"] == "from the file\nMerged from duplicate row 2."
    assert fake_client["delete"] == [2]


def test_merge_needs_the_writes_switch(settings, fake_client):
    from mam.helpers.local_db.app_settings import set_baserow_writes

    set_baserow_writes(False)
    with pytest.raises(BaserowError):
        dup.merge(settings, 1, [2])
    assert not fake_client["delete"]


def test_the_duplicates_page_lists_a_group(client, reference):
    reference.media_by_date.clear()
    reference.media_by_date["2011-08-28"] = [
        row(1, "2011-08-28", "A", "1.19.30"),
        row(2, "2011-08-28", "B", "1.19.30"),
    ]
    page = client.get("/duplicates").text
    assert "2011-08-28" in page and "same verse" in page and 'value="2"' in page
    assert "writes switch is off" in page
