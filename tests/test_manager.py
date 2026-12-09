"""Media manager: scan, file list, job queue, Renamer runs and reviews, through HTTP."""

import re
import shutil
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.manager.app import create_app
from mam.manager.queue import JobQueue, enqueue


@pytest.fixture
def client(settings):
    with TestClient(create_app(start_queue=False)) as c:
        yield c


def approve_form(filename, **extra):
    """The review/edit form as a browser would send it for `filename`."""
    from mam.tools.renamer.editing import parse_filename
    from mam.tools.renamer.knowledge import get_reference

    values = parse_filename(filename, get_reference())
    return {
        "action": "approve",
        "filename": filename,
        "when": values["when"],
        "category": values["category"],
        "tag": values["tag"],
        "place": values["place"],
        "cc": values["cc"],
        "title": values["title"] or filename,
        "languages": ["English"],
        **extra,
    }


def run_queue():
    """Run every queued job synchronously."""
    queue = JobQueue()
    while True:
        claimed = [queue.claim(pool) for pool in ("io", "cpu", "ml")]
        claimed = [j for j in claimed if j]
        if not claimed:
            return
        for job_id in claimed:
            queue.execute(job_id)


@pytest.fixture
def archive(settings, tone):
    root = settings.media_sample_files_path
    files = {
        "From JVD (8.9.11)/KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3": "clean",
        "Serbia-summercamp-6-13-jul-2012/R09_0004.MP3": "flagged",
        "notes.txt": "ignored",
    }
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith(".txt"):
            path.write_text("x")
        else:
            shutil.copy2(tone, path)
            # make each file unique so they are not linked as identical copies
            with path.open("ab") as fh:
                fh.write(name.encode())
    tone.unlink()
    return root


def test_pages_render(client):
    for url in ("/", "/jobs", "/reviews", "/import", "/health"):
        assert client.get(url).status_code == 200


def test_import_scan_and_list(client, archive, settings):
    response = client.post("/import", data={"root": 0, "path": ""}, follow_redirects=False)
    assert response.status_code == 303
    run_queue()
    with session_scope() as s:
        files = s.scalars(select(m.MediaFile)).all()
        assert len(files) == 2  # the .txt file is ignored
        assert {f.status for f in files} == {"Not processed"}
    page = client.get("/", params={"q": "R09", "status": "__all"}).text
    assert "R09_0004.MP3" in page and "S.B. 1.19.30" not in page


def test_scan_job_lists_ignored_and_identical_files(client, archive, settings):
    root = settings.media_sample_files_path
    shutil.copy2(root / "Serbia-summercamp-6-13-jul-2012/R09_0004.MP3", root / "copy.mp3")
    (root / "Serbia-summercamp-6-13-jul-2012/cover.JPG").write_text("x")
    client.post("/import", data={"root": 0, "path": ""}, follow_redirects=False)
    run_queue()
    with session_scope() as s:
        job = s.scalars(select(m.Job).where(m.Job.tool == "scan")).one()
        data = job.result
    assert (
        data["duplicates"] == 1
        and data["duplicates_by_folder"][0]["items"][0]["name"] == "R09_0004.MP3"
    )
    assert {t["ext"]: t["count"] for t in data["ignored_by_type"]} == {".txt": 1, ".jpg": 1}
    page = client.get("/jobs").text
    assert "1 identical copy" in page and "R09_0004.MP3" in page and "cover.JPG" in page


def test_import_page_lists_media_files(client, archive):
    page = client.get("/import", params={"root": 0, "path": "Serbia-summercamp-6-13-jul-2012"}).text
    assert "R09_0004.MP3" in page and "1 media file(s)" in page
    assert "notes.txt" not in client.get("/import", params={"root": 0, "path": ""}).text


def test_add_media_button_and_import_buttons(client):
    assert 'href="/import"' in client.get("/").text and "Add media" in client.get("/").text
    page = client.get("/import").text
    assert page.index(">Import (") < page.index("Import all</button>")


def test_import_selected_items_only(client, archive):
    client.post(
        "/import",
        data={"root": 0, "path": "Serbia-summercamp-6-13-jul-2012", "items": ["R09_0004.MP3"]},
    )
    run_queue()
    with session_scope() as s:
        names = [f.original_path.rsplit("/", 1)[-1] for f in s.scalars(select(m.MediaFile))]
    assert names == ["R09_0004.MP3"]


def test_import_selected_refuses_outside_paths(client):
    r = client.post("/import", data={"root": 0, "path": "", "items": ["../x"]})
    assert r.status_code == 400


def test_import_refuses_paths_outside_root(client):
    assert client.get("/import", params={"root": 0, "path": "../.."}).status_code == 400


def ids(s):
    return {f.original_path.rsplit("/", 1)[-1]: f.id for f in s.scalars(select(m.MediaFile))}


def test_renamer_dry_run_changes_nothing(client, archive, reference, no_baserow, settings):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_ids = list(ids(s).values())
    client.post("/actions", data={"tool": "renamer", "ids": file_ids, "dry_run": "on"})
    run_queue()
    assert not any(settings.media_processed_files_path.rglob("*.mp3"))
    assert no_baserow == []
    with session_scope() as s:
        for f in s.scalars(select(m.MediaFile)):
            assert f.status == "Not processed" and f.processed_path is None
            assert f.meta["proposal"]["dry_run"] is True
    assert "2011-08-28_KKS_SB-1-19-30_Oslo-no.mp3" in client.get("/?status=__all").text


def test_renamer_run_copies_flags_and_reviews(client, archive, reference, no_baserow, settings):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        by_name = ids(s)
    client.post("/actions", data={"tool": "renamer", "scope": "all"})
    run_queue()
    processed = settings.media_processed_files_path
    clean = processed / "Srimad-bhagavatam" / "2011-08-28_KKS_SB-1-19-30_Oslo-no.mp3"
    flagged = (
        settings.media_unprocessed_files_path
        / "Serbia-summercamp-6-13-jul-2012"
        / "2012-07-DD_KKS_rs.mp3"
    )
    assert clean.exists() and flagged.exists()
    assert (
        archive / "From JVD (8.9.11)/KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"
    ).exists()  # original kept
    assert len(no_baserow) == 1  # only the clean file goes to Baserow; flagged waits for review

    with session_scope() as s:
        clean_rec = s.get(m.MediaFile, by_name["KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"])
        flag_rec = s.get(m.MediaFile, by_name["R09_0004.MP3"])
        assert clean_rec.status == "Renamer Done" and clean_rec.rec_date == "2011-08-28"
        assert flag_rec.status == "Renamer Review"
        review = s.scalars(select(m.Review).where(m.Review.outcome == "pending")).one()
        evidence = s.scalars(
            select(m.WEvidence).where(m.WEvidence.media_file_id == clean_rec.id)
        ).all()
        assert {e.field for e in evidence} >= {"when", "what", "where"}

    page = client.get(f"/review/{review.id}").text
    assert "Non-descriptive filename" in page
    flag_id = by_name["R09_0004.MP3"]
    # editing the filename fills the table fields (values only; the form is not replaced)
    synced = client.post(
        f"/files/{flag_id}/edit/sync",
        data={
            "filename": "2012-07-12_KKS_Kirtan_rs.mp3",
            "changed": "filename",
            "notes": "keep me",
        },
    ).json()
    assert synced["values"]["when"] == "2012-07-12"
    assert synced["values"]["category"] == "Kirtan" and synced["values"]["cc"] == "rs"
    assert synced["values"]["notes"] == "keep me"  # a typed note is never lost
    # changing the date rewrites the filename
    synced = client.post(
        f"/files/{flag_id}/edit/sync",
        data={
            "filename": "2012-07-12_KKS_Kirtan_rs.mp3",
            "when": "2012-07-13",
            "cc": "rs",
            "changed": "when",
        },
    ).json()
    assert synced["values"]["filename"] == "2012-07-13_KKS_Kirtan_rs.mp3"
    bad = " ".join(
        client.post(
            f"/files/{flag_id}/edit/sync",
            data={"filename": "12-07-2012_KKS.mp3", "when": "12-07-2012", "changed": "when"},
        ).json()["problems"]
    )
    assert "date must be YYYY-MM-DD" in bad

    response = client.post(
        f"/review/{review.id}/decide",
        data={**approve_form("2012-07-12_KKS_Kirtan_rs.mp3"), "title": "Kirtan"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    moved = processed / "Kirtan" / "2012-07-12_KKS_Kirtan_rs.mp3"
    assert moved.exists() and not flagged.exists()
    with session_scope() as s:
        rec = s.get(m.MediaFile, by_name["R09_0004.MP3"])
        assert rec.status == "Renamer Done" and rec.current_name == moved.name
        assert s.get(m.Review, review.id).outcome == "edited"
    assert len(no_baserow) == 2  # written once approved
    assert no_baserow[0]["live"] is False and no_baserow[1]["live"] is False  # switch off


def test_approving_a_review_in_the_pipeline_says_that_the_next_tool_runs(
    client, archive, reference, no_baserow, settings
):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    client.post("/actions", data={"tool": "__pipeline", "ids": [file_id]})
    run_queue()  # the Renamer flags the file and the pipeline waits for the review
    with session_scope() as s:
        review = s.scalars(select(m.Review)).one()
        assert not s.scalars(select(m.Job).where(m.Job.tool == "kirtan-splitter")).all()
    response = client.post(
        f"/review/{review.id}/decide",
        data={**approve_form("2012-07-12_KKS_Kirtan_rs.mp3"), "title": "Kirtan"},
        follow_redirects=False,
    )
    from urllib.parse import unquote

    location = unquote(response.headers["location"])
    assert "Approved" in location and "pipeline continues by itself" in location
    assert "Convert to MP3" in location and "live=1" in location
    with session_scope() as s:
        job = s.scalars(select(m.Job).where(m.Job.tool == "mp3-maker")).one()
        assert job.state == "queued" and job.pipeline


def test_approving_outside_the_pipeline_queues_nothing(client, archive, reference, no_baserow):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id]})
    run_queue()
    with session_scope() as s:
        review = s.scalars(select(m.Review)).one()
    response = client.post(
        f"/review/{review.id}/decide",
        data={**approve_form("2012-07-12_KKS_Kirtan_rs.mp3"), "title": "Kirtan"},
        follow_redirects=False,
    )
    assert "pipeline" not in response.headers["location"].lower()
    assert "live=1" not in response.headers["location"]


def test_reject_removes_copy_and_exclude_stops(
    client, archive, reference, no_baserow, settings, monkeypatch
):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id]})
    run_queue()
    copy = (
        settings.media_unprocessed_files_path
        / "Serbia-summercamp-6-13-jul-2012"
        / "2012-07-DD_KKS_rs.mp3"
    )
    assert copy.exists()
    with session_scope() as s:
        review_id = s.scalars(select(m.Review.id)).one()
    client.post(f"/review/{review_id}/decide", data={"action": "reject", "note": "wrong"})
    assert not copy.exists()
    with session_scope() as s:
        assert s.get(m.MediaFile, file_id).status == "Not processed"

    client.post("/actions", data={"tool": "renamer", "ids": [file_id]})
    run_queue()
    with session_scope() as s:
        review_id = s.scalars(select(m.Review.id).where(m.Review.outcome == "pending")).one()
    copy = (
        settings.media_unprocessed_files_path
        / "Serbia-summercamp-6-13-jul-2012"
        / "2012-07-DD_KKS_rs.mp3"
    )
    assert copy.exists()
    trashed = []
    monkeypatch.setattr("mam.helpers.file_organizer.trash._send_to_trash", trashed.append)
    client.post(f"/review/{review_id}/decide", data={"action": "exclude", "note": "not KKS"})
    assert trashed == [copy]  # the processed copy is removed, the original stays
    assert (archive / "Serbia-summercamp-6-13-jul-2012" / "R09_0004.MP3").exists()
    with session_scope() as s:
        record = s.get(m.MediaFile, file_id)
        assert record.status == "Excluded" and record.processed_path is None
        assert enqueue(s, "renamer", [file_id], dry_run=False) == 0  # excluded files are skipped


def test_failed_job_marks_file_and_can_retry(client, archive, monkeypatch):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()

    def boom(ctx):
        raise RuntimeError("Baserow is down")

    from mam.manager import tools

    monkeypatch.setitem(
        tools.TOOLS, "renamer", tools.ToolSpec("renamer", "Renamer", "io", boom, "test")
    )
    with session_scope() as s:
        file_id = next(iter(ids(s).values()))
    client.post("/actions", data={"tool": "renamer", "ids": [file_id]})
    run_queue()
    with session_scope() as s:
        assert s.get(m.MediaFile, file_id).status == "Renamer Failed"
        job = s.scalars(select(m.Job).where(m.Job.tool == "renamer")).one()
        assert job.state == "failed" and "Baserow is down" in job.error
    assert "Baserow is down" in client.get("/jobs").text
    client.post(f"/jobs/{job.id}/retry")
    with session_scope() as s:
        assert s.scalars(select(m.Job).where(m.Job.state == "queued")).one()


def test_queue_survives_restart(settings):
    with session_scope() as s:
        s.add(m.Job(tool="scan", pool="io", state="running", params={"path": "/nowhere"}))
    queue = JobQueue()
    queue.settings.workers_io = 1
    queue.start()
    queue.stop()
    with session_scope() as s:
        job = s.scalars(select(m.Job)).one()
        assert job.state in ("queued", "running", "done", "failed")
        assert job.state != "running" or job.started_at is not None


@pytest.mark.parametrize("dry_run", [True, False])
def test_recordings_never_share_a_proposed_name(
    client, settings, tone, reference, no_baserow, dry_run
):
    """STE-000/001/002 all resolve to 2008-MM-DD_KKS.mp3; each must get its own name."""
    folder = settings.media_sample_files_path / "2008"
    folder.mkdir()
    for i in range(3):
        path = folder / f"STE-00{i}.mp3"
        shutil.copy2(tone, path)
        with path.open("ab") as fh:
            fh.write(bytes([i]))  # different content: three different recordings
    tone.unlink()
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    data = {"tool": "renamer", "scope": "all"}
    if dry_run:
        data["dry_run"] = "on"
    client.post("/actions", data=data)

    # Run the jobs on several threads at once, like the real worker pool.
    queue = JobQueue()
    queue.settings.workers_io = 4
    queue.start()
    import time

    for _ in range(100):
        with session_scope() as s:
            if not s.scalar(select(m.Job.id).where(m.Job.state.in_(("queued", "running")))):
                break
        time.sleep(0.1)
    queue.stop()

    with session_scope() as s:
        names = sorted(f.meta["proposal"]["final_name"] for f in s.scalars(select(m.MediaFile)))
        flags = [f.meta["proposal"]["flags"] for f in s.scalars(select(m.MediaFile))]
    # The first one keeps the plain name; the others take their source name as a stand-in
    # title, so they are unique without a review (a flag would block the later tools).
    assert len(set(names)) == 3 and "2008-MM-DD_KKS.mp3" in names
    assert all(
        n == "2008-MM-DD_KKS.mp3" or re.fullmatch(r"2008-MM-DD_KKS_STE-00\d\.mp3", n) for n in names
    )
    assert not any("Same name as another recording" in f for fl in flags for f in fl)
    copies = sorted(p.name for root in settings.managed_roots for p in root.rglob("*.mp3"))
    assert copies == ([] if dry_run else names)

    # Running again keeps each file's own name (no shifting to -4, -5, ...).
    client.post("/actions", data=data)
    run_queue()
    with session_scope() as s:
        again = sorted(f.meta["proposal"]["final_name"] for f in s.scalars(select(m.MediaFile)))
    assert again == names


def test_file_list_opens_on_all_files_until_settings_choose_a_default(
    client, archive, reference, no_baserow, settings
):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    assert "All files (2)" in client.get("/").text and "R09_0004.MP3" in client.get("/").text
    assert client.get("/").text.count('class="btn-play"') == 2  # one play button per row
    client.post("/actions", data={"tool": "renamer", "scope": "all"})
    run_queue()
    page = client.get("/").text
    assert "Needs attention" not in page and "Needs review" not in page
    assert "Review (1)" in page and "All files (2)" in page
    # the default comes from Settings; Reset all (a plain /) uses it
    assert 'name="default_status"' in client.get("/settings").text
    client.post("/settings/default-status", data={"default_status": "__review"})
    page = client.get("/").text
    assert "R09_0004.MP3" in page  # flagged for review
    assert "S.B. 1.19.30" not in page  # renamed cleanly; nothing to do
    assert '<option value="__review" selected>' in page
    assert "S.B. 1.19.30" in client.get("/?status=__all").text  # the URL still wins
    assert (
        "Unknown status"
        in client.post(
            "/settings/default-status", data={"default_status": "nope"}, follow_redirects=True
        ).text
    )
    client.post("/settings/default-status", data={"default_status": "__all"})
    # the default Show number comes from Settings too; the URL still wins
    assert 'name="default_size"' in client.get("/settings").text
    client.post("/settings/default-size", data={"default_size": "100"})
    assert '<option value="100" selected>' in client.get("/").text
    assert '<option value="200" selected>' in client.get("/?size=200").text
    assert (
        "Unknown number" in client.post("/settings/default-size", data={"default_size": "7"}).text
    )
    client.post("/settings/default-size", data={"default_size": "50"})
    # grouped by folder, relative to the import root
    assert "Sample files / Serbia-summercamp-6-13-jul-2012" in page
    everything = client.get("/?status=__all").text
    assert "S.B. 1.19.30" in everything and "What do the statuses mean?" in everything


def test_filters_use_dry_run_suggestions(client, archive, reference, no_baserow, settings):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    assert 'name="category"' in client.get("/").text
    client.post("/actions", data={"tool": "renamer", "scope": "all", "dry_run": "on"})
    run_queue()
    with session_scope() as s:
        suggested = {
            f.meta["proposal"]["category"]
            for f in s.scalars(select(m.MediaFile))
            if f.meta["proposal"].get("category")
        }
        assert all(f.category is None for f in s.scalars(select(m.MediaFile)))  # nothing saved
    assert suggested
    page = client.get("/").text
    for category in suggested:
        assert f'<option value="{category}"' in page  # offered, though only a dry run
    category = sorted(suggested)[0]
    filtered = client.get("/", params={"category": category}).text
    assert "file-row" in filtered
    other = client.get("/", params={"category": "No-such-category"}).text
    assert "file-row" not in other.split("<tbody")[1]


def test_evidence_shows_where_it_came_from(client, archive, reference, no_baserow):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    client.post("/actions", data={"tool": "renamer", "scope": "all"})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    page = client.get(f"/files/{file_id}").text
    assert "Folder name" in page
    assert "&#34;6-13-jul-2012&#34; in folder &#34;Serbia-summercamp-6-13-jul-2012&#34;" in page


def test_dry_run_explains_that_no_review_is_opened(client, archive, reference, no_baserow):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "dry_run": "on"})
    run_queue()
    assert "would need a review" in client.get("/jobs").text
    page = client.get(f"/files/{file_id}").text
    assert "no review was opened" in page and "Run the Renamer" in page
    with session_scope() as s:
        assert not s.scalars(select(m.Review)).all()


def test_rerun_keeps_confirmed_values(client, archive, reference, no_baserow, settings):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id]})
    run_queue()
    with session_scope() as s:
        review_id = s.scalars(select(m.Review.id)).one()
    client.post(
        f"/review/{review_id}/decide",
        data=approve_form("2012-07-11_KKS_Kirtan_rs.mp3"),
    )
    approved = settings.media_processed_files_path / "Kirtan" / "2012-07-11_KKS_Kirtan_rs.mp3"
    assert approved.exists()

    for dry in (True, False):  # neither a dry run nor a real run changes it
        data = {"tool": "renamer", "ids": [file_id]} | ({"dry_run": "on"} if dry else {})
        client.post("/actions", data=data)
        run_queue()
    assert approved.exists()
    with session_scope() as s:
        rec = s.get(m.MediaFile, file_id)
        assert rec.current_name == approved.name and rec.status == "Renamer Done"
        assert rec.meta["proposal"]["final_name"] == approved.name
        assert (
            "Kept 2012-07-11_KKS_Kirtan_rs.mp3 (confirmed by tester)"
            in s.scalars(
                select(m.Job.result).where(m.Job.media_file_id == file_id).order_by(m.Job.id.desc())
            ).first()["summary"]
        )


def test_file_page_updates_itself_and_shows_the_last_result(client, archive, reference, no_baserow):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    # "Run" button on the file page
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "run"})
    page = client.get(f"/files/{file_id}").text
    assert f'hx-get="/files/{file_id}/activity"' in page and "waiting in the queue" in page
    assert "waiting in the queue" in client.get(f"/files/{file_id}/activity").text
    run_queue()
    done = client.get(f"/files/{file_id}/activity")
    assert done.headers.get("HX-Redirect") == f"/details/{file_id}"  # the page reloads by itself
    page = client.get(f"/files/{file_id}").text
    assert "Last run:" in page and "Needs review" in page  # the page is the review


def test_preview_button_is_a_dry_run(client, archive, reference, no_baserow, settings):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    client.post("/actions", data={"tool": "renamer", "scope": "all", "mode": "preview"})
    run_queue()
    assert not any(settings.media_processed_files_path.rglob("*.mp3"))
    with session_scope() as s:
        assert all(j.dry_run for j in s.scalars(select(m.Job).where(m.Job.tool == "renamer")))


def ids_of_review(review_id):
    with session_scope() as s:
        return s.get(m.Review, review_id).media_file_id


def test_approve_writes_baserow_when_the_switch_is_on(
    client, archive, reference, settings, monkeypatch
):
    import httpx
    import respx

    from mam.helpers.baserow.client import BaserowClient, Field

    class AnyColumn(dict):  # every column exists and is plain text
        def get(self, name, default=None):
            return Field(name, "text", {})

    monkeypatch.setattr(BaserowClient, "fields", lambda self, table_id, refresh=False: AnyColumn())
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    assert baserow_writes_enabled() is False
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "run"})
    run_queue()
    with session_scope() as s:
        review_id = s.scalars(select(m.Review.id)).one()
        # the run itself did not write (the Baserow writes switch is off)
        assert not s.scalars(select(m.BaserowWriteLog)).all()
    assert "Baserow writes is on" in client.get(f"/details/{ids_of_review(review_id)}").text
    from mam.helpers.local_db.app_settings import set_baserow_writes

    set_baserow_writes(True)
    with respx.mock(base_url="https://baserow.test/api/database") as api:
        create = api.post("/rows/table/1/").mock(return_value=httpx.Response(200, json={"id": 999}))
        response = client.post(
            f"/review/{review_id}/decide",
            data=approve_form("2012-07-11_KKS_Kirtan_rs.mp3"),
            follow_redirects=False,
        )
    from urllib.parse import unquote

    assert create.called
    assert "written to Baserow (row 999)" in unquote(response.headers["location"])
    with session_scope() as s:
        log = s.scalars(select(m.BaserowWriteLog)).one()
        assert not log.dry_run and log.row_id == 999 and log.payload["date"] == "2012-07-11"
        assert s.get(m.MediaFile, file_id).baserow_row_id == 999


def test_run_result_says_what_happened_in_baserow(client, archive, reference, no_baserow):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    client.post("/actions", data={"tool": "renamer", "scope": "all", "mode": "run"})
    run_queue()
    with session_scope() as s:
        by_name = ids(s)
        summaries = {
            j.media_file_id: j.result["summary"]
            for j in s.scalars(select(m.Job).where(m.Job.tool == "renamer"))
        }
    clean = summaries[by_name["KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"]]
    flagged = summaries[by_name["R09_0004.MP3"]]
    assert clean.endswith("Baserow: new row logged only (Baserow writes are off)")
    assert flagged.endswith("Baserow: written when you approve the review")
    page = client.get("/").text
    assert 'value="run"' in page and "Run for real" not in page


def test_baserow_switch_on_the_home_page(client, settings):
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    page = client.get("/").text
    assert 'id="baserow-switch-nav"' in page and "<strong>off</strong>" in page
    assert 'id="baserow-switch-nav"' in client.get("/jobs").text  # in the top bar on every page
    response = client.post(
        "/settings/baserow-writes",
        data={"enabled": "on", "back": "/?status=__all"},
        follow_redirects=False,
    )
    assert response.headers["location"].startswith("/?status=__all&msg=")
    assert baserow_writes_enabled() is True
    assert 'text-danger">ON' in client.get("/").text
    client.post("/settings/baserow-writes", data={"back": "/"})  # unchecked switch -> off
    assert baserow_writes_enabled() is False


def test_run_writes_baserow_live_when_the_switch_is_on(
    client, archive, reference, settings, monkeypatch
):
    import httpx
    import respx

    from mam.helpers.baserow.client import BaserowClient, Field
    from mam.helpers.local_db.app_settings import set_baserow_writes

    class AnyColumn(dict):
        def get(self, name, default=None):
            return Field(name, "text", {})

    monkeypatch.setattr(BaserowClient, "fields", lambda self, table_id, refresh=False: AnyColumn())
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"]
    set_baserow_writes(True)
    with respx.mock(base_url="https://baserow.test/api/database") as api:
        create = api.post("/rows/table/1/").mock(return_value=httpx.Response(200, json={"id": 77}))
        client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "run"})
        run_queue()
    assert create.called
    with session_scope() as s:
        job = s.scalars(
            select(m.Job).where(m.Job.media_file_id == file_id, m.Job.tool == "renamer")
        ).one()
        assert job.result["summary"].endswith("Baserow: new row written (row 77)")
        assert s.get(m.MediaFile, file_id).baserow_row_id == 77


def test_run_holds_the_baserow_row_while_there_is_no_what(
    client, archive, reference, settings, monkeypatch
):
    import shutil

    from mam.helpers.local_db.app_settings import set_baserow_writes

    monkeypatch.setattr(settings, "renamer_flag_no_what", False)
    src = next(archive.rglob("KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"))
    bare = archive / "2008-01-04.mp3"
    shutil.copy2(src, bare)
    with bare.open("ab") as fh:
        fh.write(b"no what")
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["2008-01-04.mp3"]
    set_baserow_writes(True)  # an unmocked Baserow call would fail the run
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "run"})
    run_queue()
    with session_scope() as s:
        job = s.scalars(
            select(m.Job).where(m.Job.media_file_id == file_id, m.Job.tool == "renamer")
        ).one()
        assert "no row yet" in job.result["summary"]
        assert s.get(m.MediaFile, file_id).baserow_row_id is None


def test_filters_have_clear_buttons(client):
    page = client.get("/").text
    assert 'data-target="q"' in page  # the search field has its own clear button
    # the dropdown filters are reset by their combo x (static/combo.js), with these defaults
    assert 'id="status" name="status" data-default="__all"' in page
    assert 'id="sort" name="sort" data-default="path"' in page
    # dimmed (disabled) while there is nothing to clear
    assert 'clear-filter" disabled data-target="q"' in page
    page = client.get("/", params={"status": "__all", "q": "SB", "folder": "/x/sample/2008"}).text
    assert 'clear-filter"  data-target="q"' in page
    assert "Clear folder" in page


def test_category_is_shown_in_its_color_not_the_title(client, archive, reference, no_baserow):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    client.post("/actions", data={"tool": "renamer", "scope": "all", "mode": "run"})
    run_queue()
    page = client.get("/?status=__all").text
    # Srimad-bhagavatam is 'light-red' in category_terms_folder
    assert (
        'style="background-color:#edaba8;color:#1f2328;border-color:#edaba8">'
        "Srimad-bhagavatam</span>" in page
    )
    assert (
        'cat-pill" style="background-color:#edaba8;color:#1f2328;border-color:#edaba8">SB'
        not in page
    )
    assert (
        "<th>Category</th>" in page and "table-responsive" not in page
    )  # sticky header needs this


def test_filter_reload_keeps_a_real_page_url(client):
    page = client.get("/").text
    assert 'hx-get="/" hx-select="#file-table"' in page  # the address bar stays on /?...
    assert 'id="file-count"' in page and 'id="scope-all"' in page  # counts update too


def test_status_list_and_guide_show_the_same_statuses_in_order(client):
    from mam.manager.app import STATUS_HELP, VIEW_HELP
    from mam.manager.queries import all_statuses

    statuses = all_statuses()
    assert statuses[:6] == [
        "Not processed",
        "Queued",
        "Processing",
        "Renamer Done",
        "Renamer Review",
        "Renamer Failed",
    ]
    assert statuses[-5:] == ["Skipped", "Excluded", "Deleted", "Corrupted", "Processing complete"]
    # the guide explains each status in the list, in the same order
    generic = [
        s if s in STATUS_HELP else next(k for k in STATUS_HELP if k in s.split()) for s in statuses
    ]
    assert list(dict.fromkeys(generic)) == list(STATUS_HELP)
    page = client.get("/?status=__all").text
    assert "Renamer Review (0)" in page and "Processing complete (0)" in page
    for view in VIEW_HELP:
        assert f'<dt class="col-sm-3 col-lg-2 fw-semibold">{view}</dt>' in page
    assert all_statuses({"Old tool Done": 1})[-1] == "Old tool Done"


def test_navbar_counts_follow_running_jobs(client):
    with session_scope() as s:
        s.add(m.Job(tool="scan", pool="io", dry_run=False, params={"path": "/x"}))
    page = client.get("/jobs?msg=Scanning x&live=1").text
    assert 'id="flash-live"' in page and 'hx-get="/nav/badges"' in page  # polls while a job waits
    badges = client.get("/nav/badges").text
    assert 'id="nav-jobs"' in badges and 'hx-swap-oob="true"' in badges and "every 2s" in badges
    with session_scope() as s:
        for job in s.scalars(select(m.Job)):
            job.state = "done"
    badges = client.get("/nav/badges").text
    assert 'data-active="0"' in badges and "every 2s" not in badges  # the last answer stops it
    page = client.get("/jobs?msg=Scanning x&live=1").text
    assert "alert-success" in page and "Finished:" in page  # finished before the page loaded


def add_files(count):
    with session_scope() as s:
        for i in range(count):
            s.add(
                m.MediaFile(
                    fingerprint=f"fp{i}",
                    size=1,
                    mtime=0.0,
                    kind="audio",
                    original_path=f"/nas/folder/file_{i:03d}.mp3",
                )
            )


def test_files_load_more(client):
    add_files(120)
    page = client.get("/", params={"status": "__all"}).text
    assert page.count('class="file-row') == 50
    assert "Showing 50 of 120 files" in page and "Load 50 more" in page
    assert '<option value="500"' in page
    # Load more continues after the rows already shown, without repeating the folder header
    more = client.get(
        "/files/more",
        params={"status": "__all", "offset": 50, "last_folder": "/nas/folder", "stripe": 50},
    ).text
    assert more.count('class="file-row') == 50
    assert "file_049" not in more and "file_050" in more and "file_099" in more
    assert 'class="folder-row"' not in more
    assert "Showing 100 of 120 files" in more and "Load 20 more" in more
    last = client.get("/files/more", params={"status": "__all", "offset": 100}).text
    assert "Showing 120 of 120 files" in last and "load-more-btn" not in last


def test_files_page_size_and_rerender(client):
    add_files(120)
    page = client.get("/", params={"status": "__all", "size": 100}).text
    assert page.count('class="file-row') == 100 and "Load 20 more" in page
    # an unknown size falls back to 50; limit re-renders the rows already loaded
    assert (
        client.get("/", params={"status": "__all", "size": 7}).text.count('class="file-row') == 50
    )
    rows = client.get("/files/rows", params={"status": "__all", "limit": 110}).text
    assert rows.count('class="file-row') == 110


def test_details_page_is_the_review_page_when_a_review_is_pending(
    client, archive, reference, no_baserow
):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "run"})
    run_queue()
    with session_scope() as s:
        review_id = s.scalars(select(m.Review.id)).one()
    page = client.get(f"/details/{file_id}").text
    assert "Needs review" in page and "Non-descriptive filename" in page
    assert 'value="approve"' in page and 'value="reject"' in page and 'value="exclude"' in page
    assert "Run a tool on this file" not in page  # a run would replace the result under review
    # the old addresses still work
    assert client.get(f"/review/{review_id}", follow_redirects=False).headers["location"] == (
        f"/details/{file_id}"
    )
    assert client.get(f"/files/{file_id}", follow_redirects=False).headers["location"] == (
        f"/details/{file_id}"
    )
    # a file without a pending review shows Save and the run card
    other = client.get(f"/details/{ids_other(file_id)}").text
    assert 'value="approve"' not in other and "Run a tool on this file" in other


def ids_other(file_id):
    with session_scope() as s:
        return s.scalars(select(m.MediaFile.id).where(m.MediaFile.id != file_id)).first()


def test_approving_a_name_with_no_what_writes_no_baserow_row(
    client, archive, reference, no_baserow
):
    from mam.helpers.local_db.app_settings import set_baserow_writes

    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "run"})
    run_queue()
    set_baserow_writes(True)
    with session_scope() as s:
        review_id = s.scalars(select(m.Review.id)).one()
    # no Baserow call is made (respx would fail on an unmocked request)
    client.post(
        f"/review/{review_id}/decide",
        data=approve_form("2012-07-11_KKS.mp3", baserow_row_id="new"),
        follow_redirects=False,
    )
    with session_scope() as s:
        assert not s.scalars(select(m.BaserowWriteLog)).all()
        assert s.get(m.MediaFile, file_id).baserow_row_id is None


def test_do_not_create_row_follows_the_baserow_switch_and_skips_the_write(
    client, archive, reference, no_baserow
):
    from mam.helpers.local_db.app_settings import set_baserow_writes

    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["R09_0004.MP3"]
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "run"})
    run_queue()
    set_baserow_writes(False)
    page = client.get(f"/details/{file_id}").text
    assert re.search(r'id="row-skip"[^>]*checked', page)
    assert not re.search(r'id="row-new"[^>]*checked', page)
    set_baserow_writes(True)
    page = client.get(f"/details/{file_id}").text
    assert re.search(r'id="row-new"[^>]*checked', page)
    assert not re.search(r'id="row-skip"[^>]*checked', page)
    with session_scope() as s:
        review_id = s.scalars(select(m.Review.id)).one()
    # no Baserow call is made (respx would fail on an unmocked request)
    response = client.post(
        f"/review/{review_id}/decide",
        data=approve_form("2012-07-11_KKS_Kirtan_rs.mp3", baserow_row_id="skip"),
        follow_redirects=False,
    )
    from urllib.parse import unquote

    assert "No Baserow row was created" in unquote(response.headers["location"])
    with session_scope() as s:
        assert not s.scalars(select(m.BaserowWriteLog)).all()
        assert s.get(m.MediaFile, file_id).baserow_row_id is None
        assert s.get(m.MediaFile, file_id).current_name == "2012-07-11_KKS_Kirtan_rs.mp3"


def test_save_does_not_close_a_pending_splitter_review(client, archive, reference, no_baserow):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = ids(s)["KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"]
        s.add(
            m.Review(
                media_file_id=file_id,
                tool="kirtan-splitter",
                outcome="pending",
                proposal={"mode": "split", "split_at": 60.0, "duration": 300.0},
                reason="test",
                score=0.5,
            )
        )
    page = client.get(f"/details/{file_id}").text
    assert "Approve and split" in page and "Save" in page
    client.post("/actions", data={"tool": "renamer", "ids": [file_id], "mode": "run"})
    run_queue()
    client.post(
        f"/files/{file_id}/edit",
        data=approve_form("2011-08-28_KKS_SB-1-19-30_Oslo-no.mp3", baserow_row_id="skip"),
    )
    with session_scope() as s:
        review = s.scalars(select(m.Review).where(m.Review.tool == "kirtan-splitter")).one()
        assert review.outcome == "pending"


def _renamed_copy(client, settings):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = s.scalars(
            select(m.MediaFile.id).where(m.MediaFile.original_path.like("%R09_0004.MP3"))
        ).one()
    client.post("/actions", data={"tool": "renamer", "ids": [file_id]})
    run_queue()
    copy = (
        settings.media_unprocessed_files_path
        / "Serbia-summercamp-6-13-jul-2012"
        / "2012-07-DD_KKS_rs.mp3"
    )
    assert copy.exists()
    return file_id, copy


def test_delete_moves_the_copy_to_the_trash_and_keeps_the_original(
    client, archive, reference, no_baserow, settings, monkeypatch
):
    trashed = []
    monkeypatch.setattr("mam.helpers.file_organizer.trash._send_to_trash", trashed.append)
    file_id, copy = _renamed_copy(client, settings)
    original = archive / "Serbia-summercamp-6-13-jul-2012" / "R09_0004.MP3"

    preview = client.post(
        "/actions", data={"tool": "__delete", "ids": [file_id], "mode": "preview"}
    )
    assert preview.status_code == 200 and not trashed  # a preview deletes nothing
    client.post("/actions", data={"tool": "__delete", "ids": [file_id], "mode": "run"})
    assert trashed == [copy]
    assert original.exists()
    with session_scope() as s:
        assert s.get(m.MediaFile, file_id) is None  # gone from the media manager
        assert s.scalars(select(m.FileEvent).where(m.FileEvent.action == "delete")).one()
        assert s.scalars(select(m.FileEvent).where(m.FileEvent.action == "delete_record")).one()
    assert "R09_0004.MP3" not in client.get("/?status=__all").text


def test_delete_from_the_details_page_closes_a_pending_review(
    client, archive, reference, no_baserow, settings, monkeypatch
):
    trashed = []
    monkeypatch.setattr("mam.helpers.file_organizer.trash._send_to_trash", trashed.append)
    file_id, copy = _renamed_copy(client, settings)
    page = client.get(f"/details/{file_id}").text
    assert f'action="/details/{file_id}/delete"' in page and "Dangerous" in page
    response = client.post(f"/details/{file_id}/delete", follow_redirects=False)
    assert response.status_code == 303 and trashed == [copy]
    with session_scope() as s:
        assert s.get(m.MediaFile, file_id) is None
        assert not s.scalars(select(m.Review)).all()
    # a second delete finds nothing, so nothing is trashed again
    assert client.post(f"/details/{file_id}/delete").status_code == 404
    assert len(trashed) == 1


def test_delete_original_also_trashes_the_original(
    client, archive, reference, no_baserow, settings, monkeypatch
):
    trashed = []
    monkeypatch.setattr("mam.helpers.file_organizer.trash._send_to_trash", trashed.append)
    file_id, copy = _renamed_copy(client, settings)
    with session_scope() as s:
        original = Path(s.get(m.MediaFile, file_id).original_path)
    assert original.exists()
    page = client.get(f"/details/{file_id}").text
    assert f'action="/details/{file_id}/delete-original"' in page and "Delete original" in page
    response = client.post(f"/details/{file_id}/delete-original", follow_redirects=False)
    assert response.status_code == 303
    assert trashed == [original, copy]
    with session_scope() as s:
        assert s.get(m.MediaFile, file_id) is None
        assert s.scalars(select(m.FileEvent).where(m.FileEvent.action == "delete_original")).one()


def test_delete_also_deletes_the_linked_baserow_row_when_writes_are_on(
    client, archive, reference, no_baserow, settings, monkeypatch
):
    from mam.helpers.file_organizer import trash
    from mam.helpers.local_db.app_settings import set_baserow_writes

    monkeypatch.setattr(trash, "_send_to_trash", lambda path: None)
    file_id, _copy = _renamed_copy(client, settings)
    deleted = []

    class FakeClient:
        media_table = 7

        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def delete_row(self, table, row, **_k):
            deleted.append((table, row))

    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", FakeClient)
    with session_scope() as s:
        s.get(m.MediaFile, file_id).baserow_row_id = 4321
    # writes switch off: the row stays and the message says so
    with session_scope() as s:
        note, ok = trash._baserow_step(s, s.get(m.MediaFile, file_id), settings, apply=True)
    assert ok and "switch is off" in note and not deleted
    set_baserow_writes(True)
    client.post(f"/details/{file_id}/delete")
    assert deleted == [(7, 4321)]
    with session_scope() as s:
        assert s.get(m.MediaFile, file_id) is None


def test_delete_never_touches_a_file_outside_processed_files(
    client, archive, settings, monkeypatch
):
    trashed = []
    monkeypatch.setattr("mam.helpers.file_organizer.trash._send_to_trash", trashed.append)
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    original = archive / "Serbia-summercamp-6-13-jul-2012" / "R09_0004.MP3"
    with session_scope() as s:
        record = s.scalars(
            select(m.MediaFile).where(m.MediaFile.original_path.like("%R09_0004.MP3"))
        ).one()
        record.processed_path = str(original)  # a broken record pointing at an original
        file_id = record.id
    client.post("/actions", data={"tool": "__delete", "ids": [file_id], "mode": "run"})
    assert not trashed and original.exists()
    with session_scope() as s:
        assert s.get(m.MediaFile, file_id).status == "Not processed"  # refused: still there


def test_running_job_shows_live_progress_in_list_jobs_and_details(client, archive, monkeypatch):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    seen = {}

    def slow(ctx):
        from mam.helpers.progress import report

        report("Transcribing: part 3 of 14", 0.25)
        with session_scope() as s:
            job = s.get(m.Job, ctx.job_id)
            seen["step"], seen["progress"] = job.step, job.progress
        seen["files"] = client.get("/files/rows").text
        seen["jobs"] = client.get("/jobs/rows").text
        from mam.manager.tools import ToolOutcome

        return ToolOutcome("done", "ok", {})

    from mam.manager import tools

    monkeypatch.setitem(
        tools.TOOLS, "renamer", tools.ToolSpec("renamer", "Renamer", "io", slow, "test")
    )
    with session_scope() as s:
        file_id = next(iter(ids(s).values()))
    client.post("/actions", data={"tool": "renamer", "ids": [file_id]})
    run_queue()
    assert seen["step"] == "Transcribing: part 3 of 14" and seen["progress"] == 0.25
    assert "Transcribing 3/14 25%" in " ".join(seen["files"].split()).replace("> ", ">")
    assert 'data-bs-toggle="tooltip" aria-label="Renamer' not in seen["files"]
    assert "fa-spin" in seen["files"] and "25%" in seen["jobs"]
    with session_scope() as s:
        job = s.scalars(select(m.Job).where(m.Job.tool == "renamer")).one()
        assert job.step is None and job.progress is None


def test_short_step_for_the_file_list():
    from mam.manager.queries import short_step

    assert short_step("Measuring and adjusting the loudness") == "Loudness"
    assert short_step("Transcribing: part 3 of 14") == "Transcribing 3/14"
    assert short_step("Cutting the recording") == "Cutting"
    assert short_step(None) == "Working"
    assert len(short_step("Some unknown very long step description")) <= 20


def test_banner_asks_for_a_restart_when_program_files_changed(client, monkeypatch):
    from mam.manager import stale

    assert "restart-banner" not in client.get("/").text
    monkeypatch.setattr(stale, "STARTED_CODE", stale.STARTED_CODE - 100)
    monkeypatch.setattr(stale, "_checked", [0.0, False])
    assert "restart-banner" in client.get("/").text


def test_speech_only_option_autosaves_on_the_settings_page(client):
    from mam.helpers.local_db.app_settings import transcribe_speech_only

    assert "Only transcribe speech" in client.get("/settings").text
    assert transcribe_speech_only(False) is False
    assert client.post(
        "/settings/class-discoverer/speech-only", data={"speech_only": "on"}
    ).is_success
    assert transcribe_speech_only(False) is True
    client.post("/settings/class-discoverer/speech-only", data={"speech_only": "off"})
    assert transcribe_speech_only(True) is False


def test_settings_page_options_autosave(client):
    page = client.get("/settings")
    assert page.status_code == 200
    assert "Random check rate" not in page.text and "Transcription workers" in page.text
    ok = client.post("/settings/option/operator_name", data={"value": "Edwin Test"})
    assert "saved" in ok.text
    bad = client.post("/settings/option/vedabase_delay_s", data={"value": "0.5"})
    assert "saved" not in bad.text
    assert "Recorder file name prefixes" in page.text
    assert (
        "saved"
        in client.post("/settings/option/recorder_prefixes", data={"value": "ZOOM, HANDY"}).text
    )
    assert (
        "Use words"
        in client.post("/settings/option/recorder_prefixes", data={"value": "a b!"}).text
    )
    assert client.post("/settings/option/nope", data={"value": "1"}).status_code == 404


def _queue_renamer(client):
    client.post("/import", data={"root": 0, "path": ""}, follow_redirects=False)
    run_queue()
    with session_scope() as s:
        ids = [f.id for f in s.scalars(select(m.MediaFile).order_by(m.MediaFile.id))]
        enqueue(s, "renamer", ids, dry_run=False)
    return ids


def test_stop_one_file_cancels_its_queued_job_and_restores_the_status(client, archive):
    first, second = _queue_renamer(client)
    page = client.get("/", params={"status": "__all"}).text
    assert f'hx-post="/files/{first}/stop"' not in page  # the icon is only for running jobs
    assert client.post(f"/files/{first}/stop", headers={"HX-Request": "true"}).status_code == 204
    with session_scope() as s:
        assert s.get(m.MediaFile, first).status == "Not processed"
        assert s.get(m.MediaFile, second).status == "Queued"
        jobs = {
            j.media_file_id: j.state
            for j in s.scalars(select(m.Job).where(m.Job.tool == "renamer"))
        }
        assert jobs == {first: "cancelled", second: "queued"}


def test_stop_all_cancels_every_queued_job(client, archive):
    ids = _queue_renamer(client)
    assert client.post("/jobs/cancel", follow_redirects=False).status_code == 303
    run_queue()  # nothing is left to run
    with session_scope() as s:
        assert {s.get(m.MediaFile, i).status for i in ids} == {"Not processed"}
        assert s.scalars(select(m.Job).where(m.Job.state == "queued")).all() == []


def test_a_running_job_ends_at_its_next_report_and_nothing_follows(client, archive, monkeypatch):
    import dataclasses

    from mam.helpers.progress import report
    from mam.manager import tools as tools_mod

    reached = []

    def slow(ctx):
        report("Step one", 0.1)  # the operator presses Stop while this step runs
        queue.cancel_jobs(ctx.media_file.id)
        report("Step two", 0.5)
        reached.append("step two")  # must not be reached
        return tools_mod.ToolOutcome("done", "finished", {})

    monkeypatch.setitem(
        tools_mod.TOOLS, "renamer", dataclasses.replace(tools_mod.TOOLS["renamer"], run=slow)
    )
    queue = JobQueue()
    first, _ = _queue_renamer(client)
    with session_scope() as s:
        s.execute(update(m.Job).where(m.Job.media_file_id != first).values(state="cancelled"))
        s.get(
            m.Job,
            s.scalar(select(m.Job.id).where(m.Job.media_file_id == first, m.Job.tool == "renamer")),
        ).pipeline = True
    job_id = queue.claim("io")
    queue.execute(job_id)
    assert reached == []
    with session_scope() as s:
        job = s.get(m.Job, job_id)
        assert job.state == "cancelled" and job.step is None
        assert s.get(m.MediaFile, first).status == "Not processed"
        assert s.scalars(select(m.Job).where(m.Job.state == "queued")).all() == []


def test_stop_kills_the_program_a_running_job_waits_for(client, archive, monkeypatch):
    """Stop must not wait for a long ffmpeg: the program is killed and the job is cancelled."""
    import dataclasses
    import threading
    import time

    from mam.helpers.audio_optimizer.ffmpeg import run as run_program
    from mam.manager import tools as tools_mod

    def long_step(ctx):
        run_program(["sleep", "30"])  # stands for an ffmpeg that runs for minutes
        return tools_mod.ToolOutcome("done", "finished", {})

    monkeypatch.setitem(
        tools_mod.TOOLS, "renamer", dataclasses.replace(tools_mod.TOOLS["renamer"], run=long_step)
    )
    queue = JobQueue()
    first, second = _queue_renamer(client)
    with session_scope() as s:
        s.execute(update(m.Job).where(m.Job.media_file_id == second).values(state="cancelled"))
    job_id = queue.claim("io")
    threading.Timer(0.5, lambda: queue.cancel_jobs(first)).start()
    began = time.monotonic()
    queue.execute(job_id)
    assert time.monotonic() - began < 10
    with session_scope() as s:
        job = s.get(m.Job, job_id)
        assert job.state == "cancelled" and job.error is None
        assert s.get(m.MediaFile, first).status == "Not processed"


def test_the_stop_icon_is_only_in_the_live_message_and_next_to_files(client, archive):
    assert 'id="nav-stop"' not in client.get("/").text
    assert 'hx-post="/jobs/cancel"' not in client.get("/").text
    page = client.get("/", params={"msg": "Renamer: 1 file(s) queued", "live": 1}).text
    # no job is running: the icon is hidden
    assert 'class="flash-stop flex-shrink-0" hidden' in page


def test_stop_during_the_gain_encode_leaves_no_temporary_file(tmp_path, monkeypatch):
    import mam.tools.class_discoverer.gain as gain_mod
    from mam.errors import JobCancelled

    (tmp_path / "gain").mkdir()
    audio = tmp_path / "gain" / "x.mp3"
    audio.write_bytes(b"x")

    class Before:
        integrated = -30.0

        def meets_target(self):
            return False

    monkeypatch.setattr(gain_mod, "measure", lambda path, on_time=None: Before())
    monkeypatch.setattr(gain_mod, "_measuring", lambda path: None)
    monkeypatch.setattr(gain_mod, "media_kind", lambda path: "audio")

    def stopped(src, tmp, dry_run, before=None):
        tmp.write_bytes(b"partial")  # a first pass was written, the next was stopped
        raise JobCancelled("stop")

    monkeypatch.setattr(gain_mod, "normalize_whole", stopped)
    with pytest.raises(JobCancelled):
        gain_mod.apply_gain(None, None, audio, None, dry_run=False)
    assert [p.name for p in audio.parent.iterdir()] == ["x.mp3"]


# ------------------------------------------------------------- what the running job is doing
def _spy_steps(monkeypatch):
    steps: list[str] = []
    real = JobQueue._reporter

    def spy(self, job_id):
        write = real(self, job_id)

        def record(step, fraction):
            steps.append(step)
            write(step, fraction)

        return record

    monkeypatch.setattr(JobQueue, "_reporter", spy)
    return steps


def _import_one(client, name):
    client.post("/import", data={"root": 0, "path": ""}, follow_redirects=False)
    run_queue()
    with session_scope() as s:
        return next(f.id for f in s.scalars(select(m.MediaFile)) if f.original_path.endswith(name))


CLEAN = "KKS_S.B. 1.19.30_28.8.11_Oslo_ .mp3"


@pytest.mark.parametrize(
    ("dry_run", "expected"),
    [
        (
            False,
            [
                "Reading the name, folders and tags",
                "Copying and renaming the file",
                "Writing the ID3 tags",
                "Writing the Baserow row",
            ],
        ),
        (True, ["Reading the name, folders and tags", "Working out the new name"]),
    ],
)
def test_the_renamer_says_what_it_is_doing(
    client, archive, reference, no_baserow, monkeypatch, dry_run, expected
):
    file_id = _import_one(client, CLEAN)
    steps = _spy_steps(monkeypatch)
    with session_scope() as s:
        enqueue(s, "renamer", [file_id], dry_run=dry_run)
    run_queue()
    assert steps == expected


def test_stop_before_the_renamer_copies_changes_nothing(
    client, archive, reference, no_baserow, settings, monkeypatch
):
    from mam.tools.renamer import tool as renamer

    file_id = _import_one(client, CLEAN)
    queue = JobQueue()
    real = renamer.resolver

    def stop_then_resolve(*args):
        queue.cancel_jobs(file_id)  # pressed while the name is being read
        return real(*args)

    monkeypatch.setattr(renamer, "resolver", stop_then_resolve)
    with session_scope() as s:
        enqueue(s, "renamer", [file_id], dry_run=False)
    job_id = queue.claim("io")
    queue.execute(job_id)
    assert not [p for p in settings.media_processed_files_path.rglob("*") if p.is_file()]
    with session_scope() as s:
        assert s.get(m.Job, job_id).state == "cancelled"
        assert s.get(m.MediaFile, file_id).processed_path is None


def test_stop_after_the_renamer_copied_lets_it_finish(
    client, archive, reference, no_baserow, monkeypatch
):
    from mam.tools.renamer import tool as renamer

    file_id = _import_one(client, CLEAN)
    queue = JobQueue()
    real = renamer.apply_tags

    def stop_then_tag(*args, **kwargs):
        queue.cancel_jobs(file_id)  # pressed after the file was copied
        return real(*args, **kwargs)

    monkeypatch.setattr(renamer, "apply_tags", stop_then_tag)
    with session_scope() as s:
        enqueue(s, "renamer", [file_id], dry_run=False)
    job_id = queue.claim("io")
    queue.execute(job_id)
    with session_scope() as s:
        assert s.get(m.Job, job_id).state == "done"  # copied, so its record is completed
        assert s.get(m.MediaFile, file_id).processed_path
    assert len(no_baserow) == 1


def test_a_new_step_is_shown_at_once(settings):
    with session_scope() as s:
        s.add(m.Job(tool="renamer", pool="io", state="running"))
    with session_scope() as s:
        job_id = s.scalar(select(m.Job.id))
    write = JobQueue()._reporter(job_id)
    write("Step one", None)
    write("Step two", None)  # right after: it must not be swallowed
    with session_scope() as s:
        assert s.get(m.Job, job_id).step == "Step two"


def _banner(page):
    return page[page.index('id="flash-activity"') :].split('class="flash-stop')[0]


def test_the_banner_says_which_tool_is_doing_what(client, archive):
    first, second = _queue_renamer(client)
    live = {"msg": "Full pipeline: 2 file(s) queued", "live": "1"}
    waiting = client.get("/jobs/activity").text
    assert "2 waiting in the queue" in waiting and 'hx-get="/jobs/activity"' in waiting
    job_id = JobQueue().claim("io")
    with session_scope() as s:
        s.get(m.Job, job_id).step = "Copying and renaming the file"
        name = s.get(m.MediaFile, first).original_path.rsplit("/", 1)[-1]
    for text in (client.get("/jobs/activity").text, _banner(client.get("/", params=live).text)):
        assert "Renamer: copying and renaming the file" in text
        assert name.replace("&", "&amp;") in text and "1 waiting in the queue" in text
    assert "Full pipeline: 2 file(s) queued" in client.get("/", params=live).text


def test_the_banner_activity_shows_progress_and_stops_asking_when_idle(client, settings):
    with session_scope() as s:
        s.add(
            m.Job(
                tool="class-loudness",
                pool="cpu",
                state="running",
                dry_run=False,
                step="Measuring and adjusting the loudness",
                progress=0.02,
            )
        )
    text = client.get("/jobs/activity").text
    assert "Class discoverer: measuring and adjusting the loudness (2%)" in text
    with session_scope() as s:
        s.execute(update(m.Job).values(state="done"))
    idle = client.get("/jobs/activity").text
    assert "hx-get" not in idle and "Class discoverer" not in idle


def test_the_status_banner_is_on_every_page_while_jobs_run(client, archive):
    """Edwin: after an approval the banner showed, then a click on Files lost it for good."""
    _queue_renamer(client)
    job_id = JobQueue().claim("io")
    with session_scope() as s:
        s.get(m.Job, job_id).step = "Copying and renaming the file"
    for page in ("/", "/jobs", "/reviews", "/settings", "/import"):
        text = client.get(page).text  # a plain visit: no ?msg=...&live=1
        assert 'id="status-banner"' in text, page
        assert "Renamer: copying and renaming the file" in text, page
        assert "Stop processing" in text, page
    assert "Renamer: copying and renaming the file" in client.get("/nav/status").text
    with session_scope() as s:
        s.execute(update(m.Job).values(state="done"))
    idle = client.get("/").text
    assert (
        'id="status-banner"' in idle
        and "alert-info" not in idle.split('id="status-banner"')[1][:400]
    )


def test_the_live_banner_centres_its_stop_icon_with_the_text(client, archive):
    _queue_renamer(client)
    page = client.get("/", params={"msg": "x", "live": "1"}).text
    opening = page[: page.index('id="flash-live"')].rsplit("<div", 1)[1]
    opening += page[page.index('id="flash-live"') :].split(">", 1)[0]
    assert "d-flex" in opening and "align-items-center" in opening


def test_short_steps_of_the_renamer():
    from mam.manager.queries import short_step

    assert short_step("Reading the name, folders and tags") == "Reading"
    assert short_step("Copying and renaming the file") == "Copying"
    assert short_step("Moving and renaming the file") == "Moving"
    assert short_step("Writing the ID3 tags") == "Tags"
    assert short_step("Writing the Baserow row") == "Baserow"
    assert short_step("Working out the new name") == "Naming"


def test_a_job_waits_while_the_renamer_is_still_working_on_its_file(
    client, archive, reference, no_baserow, settings
):
    """The splitter queues the Renamer and the next pipeline step together; the step must not
    read the file's path before the Renamer has renamed it (seen on the Oslo sample)."""
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    with session_scope() as s:
        file_id = next(iter(ids(s).values()))
        enqueue(s, "renamer", [file_id], dry_run=False)
        enqueue(s, "class-discoverer", [file_id], dry_run=False, pipeline=True)
    queue = JobQueue()
    first = queue.claim("io")
    assert first is not None
    assert queue.claim("cpu") is None  # the loudness step waits for the running Renamer
    queue.execute(first)
    assert queue.claim("cpu") is not None


def test_header_shows_what_the_claude_api_has_cost(client):
    from mam.helpers.llm.usage import add_usage
    from mam.helpers.local_db import session_scope

    assert "$0.00" in client.get("/nav/usage").text
    with session_scope() as s:
        # 1,000,000 tokens in and 100,000 out at $2 / $10 per million: $3.00
        add_usage(s, 600_000, 50_000, (2.0, 10.0))
        add_usage(s, 400_000, 50_000, (2.0, 10.0))
    page = client.get("/nav/usage").text
    assert "$3.00" in page and "\u20ac" not in page


def test_credit_warning_banner(client):
    from mam.helpers.llm.claude import is_credit_error
    from mam.helpers.llm.usage import add_usage, set_credit_alert
    from mam.helpers.local_db import session_scope
    from mam.helpers.local_db.app_settings import set_option

    assert is_credit_error(400, "Your credit balance is too low to access the Anthropic API.")
    assert not is_credit_error(400, "max_tokens: too large")
    assert not is_credit_error(500, "credit balance")
    assert client.get("/nav/credit").text.strip() == ""
    set_option("llm_credit_usd", "10")
    with session_scope() as s:
        add_usage(s, 3_000_000, 100_000, (2.0, 10.0))  # $7
    assert "almost used up" not in client.get("/nav/credit").text
    with session_scope() as s:
        add_usage(s, 1_000_000, 0, (2.0, 10.0))  # $9
    assert "almost used up" in client.get("/nav/credit").text
    with session_scope() as s:
        set_credit_alert(s, True)
    assert "credit is used up" in client.get("/nav/credit").text
    with session_scope() as s:
        set_credit_alert(s, False)
    assert "credit is used up" not in client.get("/nav/credit").text


def test_header_credit_icon_colors(client):
    from mam.helpers.llm.usage import add_usage, set_credit_alert
    from mam.helpers.local_db import session_scope
    from mam.helpers.local_db.app_settings import set_option

    assert "credit-none" in client.get("/nav/usage").text
    set_option("llm_credit_usd", "10")
    with session_scope() as s:
        add_usage(s, 1_000_000, 0, (2.0, 10.0))  # $2 of $10
    assert "credit-green" in client.get("/nav/usage").text
    with session_scope() as s:
        add_usage(s, 2_000_000, 0, (2.0, 10.0))  # $6
    assert "credit-lime" in client.get("/nav/usage").text
    with session_scope() as s:
        add_usage(s, 1_000_000, 0, (2.0, 10.0))  # $8
    assert "credit-orange" in client.get("/nav/usage").text
    with session_scope() as s:
        add_usage(s, 1_000_000, 0, (2.0, 10.0))  # $10
    assert "credit-red" in client.get("/nav/usage").text
    set_option("llm_credit_usd", "100")
    with session_scope() as s:
        set_credit_alert(s, True)
    assert "credit-red" in client.get("/nav/usage").text


def test_approve_selected_reviews_as_proposed(client, archive, reference, no_baserow, settings):
    client.post("/import", data={"root": 0, "path": ""})
    run_queue()
    client.post("/actions", data={"tool": "renamer", "scope": "all"})
    run_queue()
    with session_scope() as s:
        review = s.scalars(select(m.Review).where(m.Review.outcome == "pending")).one()
        review_id = review.id
    page = client.get("/reviews").text
    assert f'name="review" value="{review_id}"' in page and "Approve selected" in page
    nothing = client.post("/reviews/approve-selected", data={}, follow_redirects=False)
    assert "Nothing selected" in unquote(nothing.headers["location"])
    done = client.post(
        "/reviews/approve-selected", data={"review": [review_id]}, follow_redirects=False
    )
    assert done.status_code == 303 and "Approved 1 of 1" in unquote(done.headers["location"])
    with session_scope() as s:
        assert s.get(m.Review, review_id).outcome in ("approved", "edited")
    # already decided: reported, nothing breaks
    again = client.post(
        "/reviews/approve-selected", data={"review": [review_id]}, follow_redirects=False
    )
    assert "already decided" in unquote(again.headers["location"])
