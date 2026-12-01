"""A verse found by a later tool is used to find the recording's existing Baserow row."""

from dataclasses import replace

import pytest

from mam.config import get_settings
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.helpers.local_db.repo import register_original
from mam.manager.tools import JobContext
from mam.tools.renamer.tool import run_renamer
from tests.conftest import make_tone

# The fixture row 2335: 2015-08-27, SB 3.6.6, Sweden. The file name gives only the date, so the
# row cannot be told apart from any other recording of that day until the verse is known.
NAME = "2015-08-27.mp3"
VERSE = {"what": "SB-3-6-6", "verse_tag": "3.6.6", "source": "class-discoverer"}
ROW = 2335


@pytest.fixture
def recording(settings, reference, no_baserow, monkeypatch):
    # as in real use: a name without a WHAT is not sent to review by the Renamer
    monkeypatch.setenv("RENAMER_FLAG_NO_WHAT", "false")
    get_settings.cache_clear()
    lengths = iter(range(3, 20))

    def make(name=NAME, *, row=None, meta=None):
        # every file gets its own length: identical files would count as one recording
        original = make_tone(get_settings().media_sample_files_path / name, seconds=next(lengths))
        with session_scope() as s:
            record = register_original(s, original)
            record.baserow_row_id = row
            record.meta = meta or {}
            return record.id

    return make


def rename(file_id, evidence=None, *, dry_run=False):
    with session_scope() as s:
        record = s.get(m.MediaFile, file_id)
        params = {"evidence": dict(evidence)} if evidence else {}
        out = run_renamer(JobContext(1, s, get_settings(), dry_run, params, record))
    with session_scope() as s:
        return out, (s.get(m.MediaFile, file_id).meta or {})["proposal"]


def test_the_verse_found_later_links_the_existing_row(recording, no_baserow):
    rid = recording()
    _, first = rename(rid)
    assert first["baserow_row_id"] is None and not no_baserow  # no WHAT: no row yet
    _, proposal = rename(rid, VERSE)
    assert proposal["baserow_row_id"] == ROW
    assert no_baserow[-1]["values"]["baserow_row_id"] == ROW  # updated, not created again
    notes = " ".join(proposal["notes"])
    assert f"Matches Baserow media row {ROW}" in notes
    assert "a new row will be created" not in notes


def test_a_dry_run_says_it_would_update_that_row(recording):
    rid = recording()
    _, proposal = rename(rid, VERSE, dry_run=True)
    assert proposal["baserow_row_id"] == ROW and proposal["baserow"]["action"] == "update"


def test_another_verse_does_not_take_the_row(recording):
    rid = recording()
    _, proposal = rename(rid, {**VERSE, "what": "SB-1-2-3", "verse_tag": "1.2.3"})
    assert proposal["baserow_row_id"] is None
    assert "a new row will be created" in " ".join(proposal["notes"])


def test_a_file_that_has_a_row_keeps_it(recording, no_baserow):
    rid = recording(row=99)
    _, proposal = rename(rid, VERSE)
    assert proposal["baserow_row_id"] == 99
    assert no_baserow[-1]["values"]["baserow_row_id"] == 99
    with session_scope() as s:
        assert s.get(m.MediaFile, rid).baserow_row_id == 99


def test_a_row_a_person_chose_is_kept(recording):
    confirmed = {"when": "2015-08-27", "baserow_row_id": 99, "by": "tester"}
    rid = recording(meta={"confirmed": confirmed})
    _, proposal = rename(rid, VERSE)
    assert proposal["baserow_row_id"] == 99


def test_a_row_that_belongs_to_another_file_is_not_taken(recording):
    recording("2015-08-27 morning.mp3", row=ROW)
    rid = recording()
    _, proposal = rename(rid, VERSE)
    assert proposal["baserow_row_id"] is None


def test_a_linked_file_is_never_moved_to_a_row_its_name_matches(recording):
    rid = recording("2015-08-27_KKS_SB-3-6-6.mp3", row=99)
    _, proposal = rename(rid)
    assert proposal["baserow_row_id"] == 99
    assert "Matches Baserow media row" not in " ".join(proposal["notes"])


def test_without_new_evidence_nothing_is_matched_again(recording):
    rid = recording()
    _, proposal = rename(rid, {"languages": ["English"], "source": "class-discoverer"})
    assert proposal["baserow_row_id"] is None


def test_several_fitting_rows_go_to_review(recording, reference):
    rows = reference.media_by_date["2015-08-27"]
    rows.append(replace(rows[0], id=2336, title="SB 3.6.6 evening class"))
    rid = recording()
    out, proposal = rename(rid, VERSE)
    assert out.state == "review" and proposal["baserow_row_id"] is None
    assert any("Several Baserow rows" in f for f in proposal["flags"])
