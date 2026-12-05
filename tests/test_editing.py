"""Editing a file on its page, and how later Renamer runs treat confirmed values."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.manager.app import create_app
from mam.manager.queue import enqueue
from tests.test_manager import approve_form, archive, ids, run_queue  # noqa: F401


@pytest.fixture
def client(settings):
    with TestClient(create_app(start_queue=False)) as c:
        yield c


@pytest.fixture
def imported(client, archive, reference, no_baserow):  # noqa: F811
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        return ids(s)


def save_form(filename, **extra):
    data = approve_form(filename, **extra)
    data.pop("action")
    return data


def test_file_page_has_the_form_filled_in(client, imported):
    file_id = imported["KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "preview"})
    run_queue()
    page = client.get(f"/files/{file_id}").text
    assert 'name="filename" value="2011-08-28_KKS_SB-1-19-30_Oslo-no.mp3"' in page
    assert 'name="tag" value="1.19.30"' in page
    assert '<option value="Srimad-bhagavatam" selected>' in page
    assert ">Save</button>" in page or "Save</button>" in page


def test_saving_renames_writes_baserow_and_confirms(client, imported, no_baserow, settings):
    file_id = imported["R09_0004.MP3"]
    response = client.post(
        f"/files/{file_id}/edit",
        data=save_form("2012-07-12_KKS_Kirtan_Fruska-Gora-rs.mp3", place="Fruska-Gora"),
        follow_redirects=False,
    )
    assert "Saved 2012-07-12_KKS_Kirtan_Fruska-Gora-rs.mp3" in response.headers["location"].replace(
        "%20", " "
    )
    copy = (
        settings.media_processed_files_path / "Kirtan" / "2012-07-12_KKS_Kirtan_Fruska-Gora-rs.mp3"
    )
    assert copy.exists()
    assert no_baserow[-1]["live"] is False  # the Baserow writes switch is off
    assert no_baserow[-1]["values"]["place_name"] == "Fruska-Gora"
    with session_scope() as s:
        rec = s.get(m.MediaFile, file_id)
        assert rec.status == "Renamer Done" and rec.current_name == copy.name
        assert rec.meta["confirmed"]["by"] == "tester"


def test_saving_writes_baserow_when_the_switch_is_on(client, imported, no_baserow):
    from mam.helpers.local_db.app_settings import set_baserow_writes

    set_baserow_writes(True)
    file_id = imported["R09_0004.MP3"]
    client.post(
        f"/files/{file_id}/edit",
        data=save_form("2012-07-12_KKS_Kirtan_Fruska-Gora-rs.mp3", place="Fruska-Gora"),
        follow_redirects=False,
    )
    assert no_baserow[-1]["live"] is True


def test_saving_closes_an_open_review(client, imported, no_baserow):
    file_id = imported["R09_0004.MP3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "run"})
    run_queue()
    client.post(f"/files/{file_id}/edit", data=save_form("2012-07-12_KKS_Kirtan_rs.mp3"))
    with session_scope() as s:
        review = s.scalars(select(m.Review)).one()
        assert review.outcome == "edited" and review.operator == "tester"


def test_save_refuses_a_broken_filename(client, imported, settings):
    file_id = imported["R09_0004.MP3"]
    response = client.post(
        f"/files/{file_id}/edit",
        data={**save_form("2012-07-12_KKS_Kirtan_rs.mp3"), "filename": "12-07-2012 kirtan.mp3"},
        follow_redirects=False,
    )
    assert "error=" in response.headers["location"]
    assert not any(settings.media_processed_files_path.rglob("*.mp3"))


def rerun(file_id, **params):
    with session_scope() as s:
        enqueue(s, "renamer", [file_id], dry_run=False, params=params or None)
    run_queue()
    with session_scope() as s:
        rec = s.get(m.MediaFile, file_id)
        job = s.scalars(
            select(m.Job).where(m.Job.media_file_id == file_id).order_by(m.Job.id.desc())
        ).first()
        return rec, job


def test_rerun_keeps_what_a_person_saved(client, imported):
    file_id = imported["KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"]
    # the person decides the country is Finland, against the Renamer's guess (Norway)
    client.post(f"/files/{file_id}/edit", data=save_form("2011-08-28_KKS_SB-1-19-30_Oslo-fi.mp3"))
    rec, job = rerun(file_id)
    assert rec.current_name == "2011-08-28_KKS_SB-1-19-30_Oslo-fi.mp3"
    assert "no new information" in job.result["summary"]
    assert rec.status == "Renamer Done"


def test_another_tool_fills_in_a_missing_what(client, imported):
    file_id = imported["R09_0004.MP3"]
    client.post(f"/files/{file_id}/edit", data=save_form("2012-07-12_KKS_rs.mp3", category=""))
    rec, job = rerun(file_id, evidence={"what": "BG-2-51", "source": "class-discoverer"})
    assert rec.current_name == "2012-07-12_KKS_BG-2-51_rs.mp3"
    assert rec.category == "Bhagavad-gita"
    assert rec.meta["proposal"]["verse_tag"] == "2.51"
    assert any("Filled in from new evidence: what" in n for n in rec.meta["proposal"]["notes"])


def test_another_tool_completes_a_date_with_placeholders(client, imported):
    file_id = imported["R09_0004.MP3"]
    client.post(f"/files/{file_id}/edit", data=save_form("2012-07-DD_KKS_Kirtan_rs.mp3"))
    rec, _ = rerun(file_id, evidence={"when": "2012-07-12", "source": "class-discoverer"})
    assert rec.current_name == "2012-07-12_KKS_Kirtan_rs.mp3"


def test_conflicting_tool_evidence_is_flagged_not_overwritten(client, imported):
    file_id = imported["R09_0004.MP3"]
    client.post(f"/files/{file_id}/edit", data=save_form("2012-07-12_KKS_Kirtan_rs.mp3"))
    rec, job = rerun(file_id, evidence={"what": "BG-2-51", "source": "class-discoverer"})
    assert rec.current_name == "2012-07-12_KKS_Kirtan_rs.mp3"  # the person's WHAT stays
    assert rec.status == "Renamer Review"
    assert any(
        "class-discoverer found what 'BG-2-51', but tester set it to 'Kirtan'" in f
        for f in job.result["flags"]
    )


def test_notes_are_kept_and_sent_to_baserow(client, imported, no_baserow, reference, settings):
    from pathlib import Path

    from mam.tools.renamer.tool import baserow_values

    file_id = imported["R09_0004.MP3"]
    note = "Edirol recorder; recorded in our house in Amsterdam"
    client.post(
        f"/files/{file_id}/edit",
        data={**save_form("2012-07-12_KKS_Kirtan_rs.mp3"), "notes": note},
    )
    sent = no_baserow[-1]["values"]
    assert sent["notes_text"] == note and sent["notes_by"] == "tester"
    values = baserow_values(sent, Path(sent["target"]), "audio", reference, settings)
    assert values["notes"].endswith(f"Note (tester): {note}")
    page = client.get(f"/files/{file_id}").text
    assert note in page  # shown on the file page and kept in the form
    assert f">{note}</textarea>" in page


def test_a_never_previewed_file_starts_with_a_proposed_name(client, imported):
    """Without a preview the form must not start with the original name (it would never save)."""
    page = client.get(f"/files/{imported['R09_0004.MP3']}").text
    assert 'name="filename" value="2012-07-DD_KKS_rs.mp3"' in page
    assert 'id="edit-problems" class="small text-danger mt-3 mb-0"></ul>' in page  # no problems


def test_the_form_is_not_replaced_while_syncing(client, imported):
    """The bug: the sync replaced the form (and its Save button) under the user's click."""
    page = client.get(f"/files/{imported['R09_0004.MP3']}").text
    assert 'data-sync="/files/' in page and "hx-swap" not in page.split('id="edit-form"')[1][:400]
    response = client.post(
        f"/files/{imported['R09_0004.MP3']}/edit/sync",
        data={"filename": "2012-07-12_KKS_Kirtan_rs.mp3", "changed": "filename"},
    )
    assert response.headers["content-type"].startswith("application/json")


def test_save_then_page_shows_the_saved_values(client, imported, settings):
    """Save works the first time and the page shows what was saved."""
    file_id = imported["R09_0004.MP3"]
    note = "Home program at Uddhava/Visakha"
    response = client.post(
        f"/files/{file_id}/edit",
        data={**save_form("2008-MM-DD_KKS_Home-program_rs.mp3"), "notes": note},
        follow_redirects=False,
    )
    assert "Saved 2008-MM-DD_KKS_Home-program_rs.mp3" in response.headers["location"].replace(
        "%20", " "
    )
    page = client.get(f"/files/{file_id}").text
    assert 'name="filename" value="2008-MM-DD_KKS_Home-program_rs.mp3"' in page
    assert f">{note}</textarea>" in page
    copy = (
        settings.media_processed_files_path / "Home-program" / "2008-MM-DD_KKS_Home-program_rs.mp3"
    )
    assert copy.exists()
    # change the filename and save again: the copy is renamed, not duplicated
    client.post(
        f"/files/{file_id}/edit",
        data={**save_form("2008-MM-DD_KKS_Home-program-Uddhava_rs.mp3"), "notes": note},
    )
    renamed = copy.with_name("2008-MM-DD_KKS_Home-program-Uddhava_rs.mp3")
    assert renamed.exists() and not copy.exists()
    assert (
        'value="2008-MM-DD_KKS_Home-program-Uddhava_rs.mp3"' in client.get(f"/files/{file_id}").text
    )


def test_resaving_updates_the_linked_row_with_the_persons_values(
    client,
    archive,
    reference,
    settings,
    monkeypatch,  # noqa: F811
):
    from mam.helpers.local_db.app_settings import set_baserow_writes

    set_baserow_writes(True)
    """A person's save replaces the row's values and the file location; tools only fill gaps."""
    calls = []

    class Client:
        def __init__(self, *a, **k):
            self.media_table = 1

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def create_row(self, table, values, **kw):
            calls.append(("create", values, kw))
            from mam.helpers.baserow.client import WriteResult

            return WriteResult(1, False, 777, values)

        def update_row(self, table, row_id, values, **kw):
            calls.append(("update", values, kw))
            from mam.helpers.baserow.client import WriteResult

            return WriteResult(2, False, row_id, values)

    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", Client)
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    first = client.post(
        f"/files/{file_id}/edit",
        data=save_form("2012-07-12_KKS_Kirtan_rs.mp3"),
        follow_redirects=False,
    )
    assert "error" not in first.headers["location"], first.headers["location"]
    client.post(
        f"/files/{file_id}/edit",
        data={
            **save_form("2012-07-12_KKS_Kirtan_Prague-cz.mp3", place="Prague"),
            "baserow_row_id": "777",
        },
    )
    action, values, kw = calls[-1]
    assert action == "update"
    assert values["audio_file_location"] == "/Kirtan/2012-07-12_KKS_Kirtan_Prague-cz.mp3"
    assert {"audio_file_location", "title", "place_location", "country"} <= set(kw["overwrite"])


def test_a_typed_place_is_taken_literally(client, imported):
    """'Praha' is not swapped for 'Prague': a new place stays as typed, with a suggestion."""
    file_id = imported["R09_0004.MP3"]
    out = client.post(
        f"/files/{file_id}/edit/sync",
        data={
            "filename": "2012-07-12_KKS_Kirtan_rs.mp3",
            "when": "2012-07-12",
            "place": "Praha",
            "cc": "cz",
            "changed": "place",
        },
    ).json()
    assert out["values"]["place"] == "Praha"
    assert out["values"]["filename"] == "2012-07-12_KKS_Kirtan_Praha-cz.mp3"
    assert "'Praha' is not a place in Baserow" in out["place_warning"]
    assert "Did you mean Prague?" in out["place_warning"]
    # an existing option is recognised exactly, and brings its country
    out = client.post(
        f"/files/{file_id}/edit/sync",
        data={
            "filename": "2012-07-12_KKS_Kirtan.mp3",
            "when": "2012-07-12",
            "place": "Prague",
            "changed": "place",
        },
    ).json()
    assert out["values"]["filename"] == "2012-07-12_KKS_Kirtan_Prague-cz.mp3"
    assert not out["place_warning"]
    # editing the filename keeps the chosen place when the filename shows its short name
    out = client.post(
        f"/files/{file_id}/edit/sync",
        data={
            "filename": "2015-09-05_KKS_Kirtan_Ljubljana-si.mp3",
            "place": "ISKCON-Ljubljana",
            "changed": "filename",
        },
    ).json()
    assert out["values"]["place"] == "ISKCON-Ljubljana"


def test_saving_a_new_place_keeps_it_out_of_place_location(client, imported, no_baserow):
    file_id = imported["R09_0004.MP3"]
    client.post(
        f"/files/{file_id}/edit",
        data=save_form("2012-07-12_KKS_Kirtan_Praha-cz.mp3", place="Praha", cc="cz"),
    )
    sent = no_baserow[-1]["values"]
    assert sent["place"] == "Praha" and sent["place_name"] is None  # not a Baserow option yet


def test_refresh_baserow_data_button(client, settings, monkeypatch):
    from mam.tools.renamer import knowledge
    from tests.renamer_fixtures import reference_raw

    monkeypatch.setattr(knowledge, "fetch_raw", reference_raw)
    response = client.post("/settings/refresh-baserow", follow_redirects=False)
    assert "Baserow data refreshed" in response.headers["location"].replace("%20", " ")


def test_a_real_place_option_beats_the_alias(reference):
    """Baserow has 'ISKCON-Amsterdam' and the new 'Amsterdam': typing Amsterdam is Amsterdam."""
    from mam.tools.renamer.editing import exact_place
    from mam.tools.renamer.knowledge import build_reference
    from tests.renamer_fixtures import reference_raw

    raw = reference_raw()
    raw["options"]["place_location"] += ["ISKCON-Amsterdam", "Amsterdam"]
    ref = build_reference(raw)
    assert exact_place("Amsterdam", ref).name == "Amsterdam"
    assert exact_place("ISKCON-Amsterdam", ref).name == "ISKCON-Amsterdam"
    assert ref.find_place("amsterdam").name == "Amsterdam"  # the Renamer too


def test_saving_a_new_place_clears_the_old_place_location(reference, settings):
    from pathlib import Path

    from mam.tools.renamer.tool import baserow_values

    proposal = {
        "original_path": "/x/STE-001.mp3",
        "title": "Home program",
        "languages": ["English"],
        "when": "2008-MM-DD",
        "place": "Amsterdam",
        "place_name": None,
        "cc": "nl",
    }
    path = Path("/p/Home-program/2008-MM-DD_KKS_Home-program_Amsterdam-nl.mp3")
    person = baserow_values(proposal, path, "audio", reference, settings, clear_unknown_place=True)
    tool = baserow_values(proposal, path, "audio", reference, settings)
    assert person["place_location"] is None  # was ISKCON-Amsterdam: cleared, not kept
    assert "place_location" not in tool  # tools never clear anything


def test_merge_clears_a_field_a_person_emptied():
    from mam.helpers.baserow import merge_update

    current = {"place_location": {"id": 1, "value": "ISKCON-Amsterdam"}}
    result = merge_update(
        current,
        {"place_location": None},
        multi_select_fields=set(),
        tool="t",
        overwrite={"place_location"},
    )
    assert result.payload == {"place_location": None}


def test_save_picks_up_a_place_just_added_in_baserow(client, imported, no_baserow, monkeypatch):
    """The cache does not know 'Amsterdam' yet; saving refreshes once and finds it."""
    from mam.tools.renamer import knowledge
    from tests.renamer_fixtures import reference_raw

    def baserow_now():
        raw = reference_raw()
        raw["options"]["place_location"] += ["Amsterdam"]
        raw["options"]["country"] += ["Netherlands"]
        return raw

    monkeypatch.setattr(knowledge, "fetch_raw", baserow_now)
    file_id = imported["R09_0004.MP3"]
    client.post(
        f"/files/{file_id}/edit",
        data=save_form("2008-MM-DD_KKS_Home-program_Amsterdam-nl.mp3", place="Amsterdam", cc="nl"),
    )
    sent = no_baserow[-1]["values"]
    assert sent["place_name"] == "Amsterdam"


def test_place_is_a_list_of_baserow_places(client, imported, reference):
    file_id = imported["R09_0004.MP3"]
    page = client.get(f"/files/{file_id}").text
    form = page.split('id="place"')[1].split("</select>")[0]
    for name in reference.place_options:
        assert f'<option value="{name}"' in form
    # a place from an old filename that Baserow does not know is shown and flagged
    client.post(
        f"/files/{file_id}/edit",
        data=save_form("2012-07-12_KKS_Kirtan_Serbia-Summercamp-rs.mp3", place="Serbia-Summercamp"),
    )
    page = client.get(f"/files/{file_id}").text
    assert (
        '<option value="Serbia-Summercamp" selected>Serbia-Summercamp (not in Baserow)</option>'
        in page
    )
    assert "is not a place in Baserow" in page and "is-invalid" in page


def test_review_form_takes_the_later_what_over_older_confirmed_values():
    from mam.tools.renamer.editing import _with_new_evidence

    confirmed = {
        "what": None,
        "title": "2008-01-04-2",
        "final_name": "2008-01-04_KKS_Stockholm-se.mp3",
    }
    proposal = {
        "what": "BG-2-51-Swollen-ego",
        "title": "BG 2.51 - Swollen ego",
        "category": "Bhagavad-gita",
        "verse_tag": "2.51",
        "new_name": "2008-01-04_KKS_BG-2-51-Swollen-ego_Stockholm-se.mp3",
    }
    out = _with_new_evidence(confirmed, proposal)
    assert out["title"] == "BG 2.51 - Swollen ego" and out["category"] == "Bhagavad-gita"
    assert out["final_name"] == proposal["new_name"]
    # a confirmed WHAT is a person's: it stays
    kept = _with_new_evidence({**confirmed, "what": "BG-2-1"}, proposal)
    assert kept["what"] == "BG-2-1" and kept["title"] == "2008-01-04-2"


def test_review_form_replaces_a_stem_title_by_one_from_the_what(settings, reference):
    from mam.helpers.local_db import models as m
    from mam.tools.renamer.editing import initial_values

    record = m.MediaFile(original_path="/x/trimming-samples/2008-01-04-2.mp3")
    record.meta = {
        "proposal": {
            "what": "BG-2-51-The-swollen-ego-and-the-eternal-self",
            "title": "2008-01-04-2",
            "new_name": "2008-01-04_KKS_BG-2-51-The-swollen-ego-and-the-eternal-self.mp3",
        }
    }
    assert initial_values(record)["title"] == "BG 2.51 - The swollen ego and the eternal self"


def test_picking_a_row_keeps_its_title_unless_the_person_typed_one(
    client, imported, no_baserow, reference
):
    from mam.tools.renamer.knowledge import MediaRow

    reference.media_by_date.setdefault("2012-07-12", []).append(
        MediaRow(888, "2012-07-12", "Kirtan", None, None, "4.5", "Evening kirtan programme")
    )
    file_id = imported["R09_0004.MP3"]
    name = "2012-07-12_KKS_Kirtan_rs.mp3"
    client.post(
        f"/files/{file_id}/edit",
        data={
            **save_form(name),
            "baserow_row_id": "888",
            "title": "Kirtan",
            "auto_title": "Kirtan",
        },
    )
    assert no_baserow[-1]["values"]["title"] == "Evening kirtan programme"
    assert no_baserow[-1]["values"]["verse_tag"] == "4.5"
    client.post(
        f"/files/{file_id}/edit",
        data={
            **save_form(name),
            "baserow_row_id": "888",
            "title": "My own",
            "auto_title": "Kirtan",
        },
    )
    assert no_baserow[-1]["values"]["title"] == "My own"


def test_candidate_rows_carry_what_picking_them_fills(client, imported, reference, no_baserow):
    from mam.tools.renamer.knowledge import MediaRow

    reference.media_by_date.setdefault("2011-08-28", []).append(
        MediaRow(
            889, "2011-08-28", "Kirtan", "Prague", "Czech-Republic", "", "Night kirtan", ["Czech"]
        )
    )
    file_id = imported["KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "preview"})
    run_queue()
    page = client.get(f"/files/{file_id}").text
    assert 'data-row="' in page and "Night kirtan" in page
    assert "&#34;cc&#34;: &#34;cz&#34;" in page or '"cc": "cz"' in page
