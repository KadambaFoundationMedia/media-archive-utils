"""The class trimmer job on a synthetic recording (real ffmpeg cuts, scripted transcript)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from mam.config import get_settings
from mam.errors import MamError
from mam.helpers.audio_optimizer import probe
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.helpers.local_db.hashing import sha256
from mam.helpers.local_db.repo import register_original
from mam.helpers.transcriber import Segment, Transcript, load_transcript, save_transcript
from mam.helpers.vedabase import Verse
from mam.manager.tools import TOOLS, JobContext
from mam.tools.class_trimmer import tool as trimmer
from mam.tools.class_trimmer.listen import Heard, Piece, Word
from mam.tools.class_trimmer.sections import Section
from tests.conftest import make_tone, run_approvals

VERSE = Verse(
    transliteration="sutah pratyaksa-vaktrenasya kimcid atmano grhe tasmad bhagavan svayam",
    translation="The great sage Maitreya said that the Supreme Lord is the father of all beings",
)
OTHER_VERSE = Verse(
    transliteration="kaccit puranau purusau svanabhya padmanuvrttyeha kilavatirnau",
    translation="The original Personalities of Godhead incarnated at the request of Brahma",
)
CHANT = "sutah pratyaksa vaktrena asya kimcid atmano grhe tasmad bhagavan svayam"
SEGMENTS = [
    (2.0, 12.0, "Om namo bhagavate vasudevaya"),
    (12.0, 16.0, "First canto, chapter nineteen, text thirty-one"),
    (20.0, 30.0, CHANT),
    (30.0, 40.0, CHANT),
    (40.0, 50.0, CHANT),
    (60.0, 70.0, "The great sage Maitreya said that the Supreme Lord is the father"),
    (70.0, 80.0, "of all living beings and so on"),
    (80.0, 250.0, "Now let us discuss what this means for us today"),
]


@pytest.fixture
def prepared(monkeypatch):
    monkeypatch.setenv("CLASS_TRIM_WITHOUT_REVIEW", "true")
    get_settings.cache_clear()
    settings = get_settings()
    original = make_tone(settings.media_sample_files_path / "o.mp3", seconds=300, volume_db=-6)
    folder = settings.media_processed_files_path / "Srimad-bhagavatam"
    folder.mkdir(parents=True)
    copy = folder / "2015-08-27_KKS_SB-3-6-6_se.mp3"
    shutil.copy2(original, copy)
    monkeypatch.setattr(trimmer, "load_verses", lambda settings, record: [VERSE])
    monkeypatch.setattr("mam.tools.kirtan_splitter.audio.find_silences", lambda p, d=None: [])
    monkeypatch.setattr("mam.tools.class_trimmer.listen.listen", lambda *a, **k: [])
    with session_scope() as s:
        record = register_original(s, original)
        record.processed_path, record.current_name = str(copy), copy.name
        record.sha256 = sha256(copy)
        record.meta = {"class_discoverer": {"class_start": 12.5, "found": {"what": "SB-3-6-6"}}}
        record.status = "Class discoverer Done"
        save_transcript(
            s,
            Transcript(
                [Segment(a, b, t) for a, b, t in SEGMENTS], "en", "mlx-whisper", "1", "m", None,
                "mlx", None, record.sha256,
            ),
        )  # fmt: skip
        return record.id, copy


def run(rid, dry_run=False):
    with session_scope() as s:
        ctx = JobContext(1, s, get_settings(), dry_run, {}, s.get(m.MediaFile, rid))
        return trimmer.run_class_trimmer(ctx)


def test_dry_run_changes_nothing(prepared):
    rid, copy = prepared
    before = copy.stat().st_size
    out = run(rid, dry_run=True)
    assert out.state == "info" and out.summary.startswith("Would:")
    assert copy.stat().st_size == before


def test_sure_trim_replaces_the_copy_and_keeps_a_backup(prepared):
    rid, copy = prepared
    out = run(rid)
    assert out.state == "done", out.summary
    assert probe(copy).duration < 270
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        info = record.meta["class_trimmer"]
        assert record.sha256 != info["sha256_before"]
        assert load_transcript(s, record.sha256) is not None  # the transcript follows
        assert s.scalar(select(m.FileEvent).where(m.FileEvent.action == "trim")) is not None
    assert probe(info["backup"]).duration > 299


def test_undo_puts_the_untrimmed_copy_back(prepared):
    rid, copy = prepared
    original_hash = sha256(copy)
    run(rid)
    with session_scope() as s:
        trimmer.undo_trim(s, s.get(m.MediaFile, rid))
    assert sha256(copy) == original_hash


def test_unsure_result_opens_a_review_and_cuts_nothing(prepared, monkeypatch):
    rid, copy = prepared
    monkeypatch.setattr(trimmer, "load_verses", lambda settings, record: [OTHER_VERSE])
    out = run(rid)  # neither the chanting nor the translation of the verse is heard
    assert out.state == "review"
    assert probe(copy).duration > 299
    with session_scope() as s:
        review = s.scalar(select(m.Review).where(m.Review.tool == "class-trimmer"))
        assert review.outcome == "pending"
        sections = [Section.from_dict(x) for x in review.proposal["sections"]]
        msg = trimmer.decide_review(s, review, sections=sections, operator="t", note=None)
    assert "Approved" in msg
    assert probe(copy).duration < 299


def test_refuses_a_file_outside_processed_files(prepared):
    rid, _ = prepared
    outside = get_settings().media_sample_files_path / "o.mp3"
    with session_scope() as s, pytest.raises(Exception, match="not a processed copy"):
        trimmer.apply_trim(
            s, s.get(m.MediaFile, rid), outside, [Section(0, 10, "ambience", False),
            Section(10, 300, "recording", True)], get_settings(), operator=None,
        )  # fmt: skip


def test_review_page_renders_and_approves(prepared, reference, no_baserow, monkeypatch):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    rid, copy = prepared
    monkeypatch.setattr(trimmer, "load_verses", lambda settings, record: [OTHER_VERSE])
    run(rid)
    with TestClient(create_app(start_queue=False)) as client:
        page = client.get(f"/details/{rid}")
        assert page.status_code == 200 and "Sections of the class" in page.text
        with session_scope() as s:
            review = s.scalar(select(m.Review).where(m.Review.tool == "class-trimmer"))
            sections = review.proposal["sections"]
            review_id = review.id
        data = {
            "action": "trim",
            "label": [x["label"] for x in sections],
            "start": [trimmer.format_time(x["start"]) for x in sections],
            "end": [trimmer.format_time(x["end"]) for x in sections],
            "keep": [str(i) for i, x in enumerate(sections) if x["keep"]],
        }
        done = client.post(f"/review/{review_id}/decide", data=data, follow_redirects=False)
        assert done.status_code == 303 and "error" not in done.headers["location"]
        assert run_approvals()
        assert "Undo trim" in client.get(f"/details/{rid}").text


def test_a_sure_trim_waits_for_approval_by_default(prepared, monkeypatch):
    rid, copy = prepared
    monkeypatch.setenv("CLASS_TRIM_WITHOUT_REVIEW", "false")
    get_settings.cache_clear()
    out = run(rid)
    assert out.state == "review"
    assert probe(copy).duration > 299


def test_the_edges_are_listened_to_once_and_kept(prepared, monkeypatch):
    rid, copy = prepared
    asked = []

    def fake(audio, spans, settings, language="en", **kwargs):
        asked.append((audio, spans, language))
        return [Heard(span, []) for span in spans]

    monkeypatch.setattr("mam.tools.class_trimmer.listen.listen", fake)
    run(rid, dry_run=True)
    first = len(asked)
    run(rid, dry_run=True)
    assert first >= 1 and len(asked) == first, "the second run reads the kept results"
    assert asked[0][0] == copy and asked[0][1][0][0] == 0.0 and asked[0][2] == "en"


def test_without_the_second_listening_the_result_waits_for_a_person(prepared, monkeypatch):
    rid, copy = prepared

    def broken(*args, **kwargs):
        raise MamError("whisper.cpp is not set up")

    monkeypatch.setattr("mam.tools.class_trimmer.listen.listen", broken)
    out = run(rid)
    assert out.state == "review" and "whisper.cpp is not set up" in out.summary
    assert probe(copy).duration > 299


def test_the_trimmer_waits_for_the_transcription_worker():
    assert TOOLS["class-trimmer"].pool == "ml"


def test_audience_gain_follows_the_trim_and_can_be_undone(prepared):
    from mam.tools.class_trimmer.audience import AudiencePlan, Turn

    rid, copy = prepared
    original_hash = sha256(copy)
    plan = AudiencePlan(cue_at=100.0, reference=-20.0)
    plan.turns = [Turn(150.0, 160.0, -26.0, 6.0, "Maharaj, why?")]
    sections = [Section(0, 10, "ambience", False), Section(10, 300, "recording", True)]
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        result = trimmer.apply_trim(
            s, record, copy, sections, get_settings(), operator="t", audience=plan
        )
    assert result["audience_raised"] == 1 and "Raised 1 audience" in result["summary"]
    assert 289 < probe(copy).duration < 291
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        assert record.sha256 != original_hash
        assert load_transcript(s, record.sha256) is not None
        assert record.meta["class_trimmer"]["audience"]["turns"][0]["gain_db"] == 6.0
        assert s.scalar(select(m.FileEvent).where(m.FileEvent.action == "gain")) is not None
        trimmer.undo_trim(s, record)
    assert sha256(copy) == original_hash


def test_gain_only_run_needs_no_cut(prepared):
    from mam.tools.class_trimmer.audience import AudiencePlan, Turn

    rid, copy = prepared
    plan = AudiencePlan(cue_at=100.0, reference=-20.0)
    plan.turns = [Turn(150.0, 160.0, -26.0, 6.0, "Maharaj, why?")]
    with session_scope() as s:
        result = trimmer.apply_trim(
            s, s.get(m.MediaFile, rid), copy, [Section(0, 300, "recording", True)],
            get_settings(), operator="t", audience=plan,
        )  # fmt: skip
    assert result["audience_raised"] == 1
    assert 299 < probe(copy).duration < 301


@pytest.mark.parametrize("missing, expected", [(True, [[(0.0, 20.0)], None]),
                                               (False, [[(0.0, 20.0)]])])  # fmt: skip
def test_the_rest_is_listened_to_only_when_a_part_is_missing(
    prepared, monkeypatch, missing, expected
):
    rid, _ = prepared
    asked = []

    def fake(audio, spans, settings, language="en", *, wanted=None, known=None, progress=None):
        asked.append(wanted)
        return [Heard((0.0, 20.0), [Piece(1.0, 2.0, [Word(1.0, 2.0, "om")])])]

    monkeypatch.setattr("mam.tools.class_trimmer.listen.listen", fake)
    monkeypatch.setattr("mam.tools.class_trimmer.focus.wanted", lambda *a, **k: [(0.0, 20.0)])
    monkeypatch.setattr("mam.tools.class_trimmer.focus.incomplete", lambda det: missing)
    run(rid, dry_run=True)
    assert asked == expected


# ------------------------------------------------------------- the untrimmed copy
CUT = [Section(0, 10, "ambience", False), Section(10, 300, "recording", True)]


def trim_now(rid, copy, sections=CUT):
    with session_scope() as s:
        trimmer.apply_trim(s, s.get(m.MediaFile, rid), copy, sections, get_settings(), operator="t")
    with session_scope() as s:
        return s.get(m.MediaFile, rid).meta["class_trimmer"]


def undo(rid):
    with session_scope() as s:
        trimmer.undo_trim(s, s.get(m.MediaFile, rid))


def stale_copy(tmp_name):
    """Another recording's file where an old untrimmed copy was left (before a reset)."""
    return make_tone(get_settings().work_dir / "class-trimmer" / tmp_name, seconds=7)


def test_an_old_copy_of_another_recording_is_never_reused(prepared):
    rid, copy = prepared
    before = sha256(copy)
    stale = stale_copy(f"{rid}-untrimmed.mp3")  # the name used until now
    info = trim_now(rid, copy)
    assert info["backup"] != str(stale)
    assert sha256(Path(info["backup"])) == before == info["sha256_before"]
    undo(rid)
    assert sha256(copy) == before


def test_a_second_trim_keeps_the_first_untrimmed_copy(prepared):
    rid, copy = prepared
    before = sha256(copy)
    first = trim_now(rid, copy)
    second = trim_now(
        rid, copy, [Section(0, 200, "recording", True), Section(200, 290, "ambience", False)]
    )
    assert second["backup"] == first["backup"] and second["sha256_before"] == before
    undo(rid)
    assert sha256(copy) == before


def test_undo_refuses_a_copy_that_is_not_this_recording(prepared):
    rid, copy = prepared
    info = trim_now(rid, copy)
    trimmed = sha256(copy)
    shutil.copy2(stale_copy("other.mp3"), info["backup"])
    with pytest.raises(MamError, match="not this recording"):
        undo(rid)
    assert sha256(copy) == trimmed and Path(info["backup"]).exists()
    with session_scope() as s:
        assert s.get(m.MediaFile, rid).meta["class_trimmer"]  # nothing was changed


def test_a_run_with_nothing_to_trim_keeps_the_undo(prepared, monkeypatch):
    rid, copy = prepared
    info = trim_now(rid, copy)
    nothing = trimmer.Detection([Section(0, 290, "recording", True)], True, [], {})
    with session_scope() as s:
        words = load_transcript(s, s.get(m.MediaFile, rid).sha256)
    monkeypatch.setattr(trimmer, "analyse", lambda *a: (nothing, 290.0, words))
    assert run(rid).state == "done"
    with session_scope() as s:
        assert s.get(m.MediaFile, rid).meta["class_trimmer"]["backup"] == info["backup"]
    undo(rid)


def test_the_wav_master_is_trimmed_with_the_mp3_and_undo_restores_both(prepared):
    import subprocess

    rid, copy = prepared
    wav = copy.with_suffix(".wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(copy), str(wav)], check=True)
    before = probe(wav).duration
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        record.meta = {**(record.meta or {}), "master": {"path": str(wav), "generated": False}}
    assert run(rid).state == "done"
    assert (
        abs(probe(wav).duration - probe(copy).duration) < 0.5 and probe(wav).duration < before - 20
    )
    with session_scope() as s:
        trimmer.undo_trim(s, s.get(m.MediaFile, rid))
    assert abs(probe(wav).duration - before) < 0.5


def test_a_wav_recording_without_an_mp3_is_trimmed_and_restored(prepared):
    import subprocess

    from mam.helpers.audio_optimizer.formats import sniff_format

    rid, copy = prepared
    wav = copy.with_suffix(".wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(copy), str(wav)], check=True)
    copy.unlink()
    before = probe(wav).duration
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        record.processed_path, record.current_name = str(wav), wav.name
        record.sha256 = sha256(wav)
        lines = [Segment(a, b, t) for a, b, t in SEGMENTS]
        save_transcript(
            s,
            Transcript(lines, "en", "mlx-whisper", "1", "m", None, "mlx", None, record.sha256),
        )
    assert run(rid).state == "done"
    assert sniff_format(wav) == "wav" and probe(wav).duration < before - 20
    with session_scope() as s:
        trimmer.undo_trim(s, s.get(m.MediaFile, rid))
    assert abs(probe(wav).duration - before) < 0.5


def _pending(prepared):
    rid, copy = prepared
    os.environ["CLASS_TRIM_WITHOUT_REVIEW"] = "false"  # the result waits (the fixture restores)
    get_settings.cache_clear()
    run(rid)
    with session_scope() as s:
        review = s.scalar(select(m.Review).where(m.Review.tool == "class-trimmer"))
        return copy, review.id, [Section.from_dict(x) for x in review.proposal["sections"]]


def _decide(review_id, sections, **kwargs):
    with session_scope() as s:
        review = s.get(m.Review, review_id)
        return trimmer.decide_review(
            s, review, sections=sections, operator="t", note=None, **kwargs
        )


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda s: setattr(s[0], "end", s[0].end + 20), "does not start where"),
        (lambda s: setattr(s[1], "start", s[1].start + 20), "does not start where"),
        (lambda s: setattr(s[0], "start", 1.0), "first section"),
        (lambda s: setattr(s[-1], "end", s[-1].end - 20), "last section"),
    ],
)
def test_an_approval_with_a_hole_or_overlap_cuts_nothing(prepared, edit, message):
    copy, review_id, sections = _pending(prepared)
    assert len(sections) > 1
    before = sha256(copy)
    edit(sections)
    with pytest.raises(MamError, match=message):
        _decide(review_id, sections)
    assert sha256(copy) == before
    with session_scope() as s:
        assert s.get(m.Review, review_id).outcome == "pending"


def test_cutting_more_than_half_by_hand_needs_a_tick(prepared):
    copy, review_id, _ = _pending(prepared)
    sections = [Section(0, 250, "ambience", False), Section(250, probe(copy).duration,
                "recording", True)]  # fmt: skip
    before = sha256(copy)
    with pytest.raises(MamError, match="more than half"):
        _decide(review_id, sections)
    assert sha256(copy) == before
    assert "Approved" in _decide(review_id, sections, cut_much=True)
    assert probe(copy).duration < 60


def test_the_form_accepts_a_colon_before_the_milliseconds(prepared, reference, no_baserow):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    copy, review_id, _ = _pending(prepared)
    duration = probe(copy).duration
    data = {
        "action": "trim",
        "label": ["ambience", "recording"],
        "start": ["00:00:00.000", "00:00:31:576"],
        "end": ["00:00:31:575", trimmer.format_time(duration)],
        "keep": ["1"],
    }
    with TestClient(create_app(start_queue=False)) as client:
        done = client.post(f"/review/{review_id}/decide", data=data, follow_redirects=False)
    assert done.status_code == 303 and "error" not in done.headers["location"]
    assert run_approvals()
    assert probe(copy).duration == pytest.approx(duration - 31.575, abs=1.0)


def test_the_review_page_has_the_trim_editor(prepared, reference, no_baserow):
    import json
    import re

    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    _, review_id, sections = _pending(prepared)
    rid = prepared[0]
    with TestClient(create_app(start_queue=False)) as client:
        page = client.get(f"/details/{rid}").text
        refused = client.get(f"/details/{rid}?error=Nothing+was+cut.+Why").text
    assert "trimEditor(" in page and "/static/trimmer.js" in page and "cutEditor(" not in page
    editor = json.loads(re.search(r"x-data='trimEditor\((.*?)\)' @keydown", page)[1])
    assert editor["reviewId"] == review_id and editor["restore"] is False
    assert [(x["label"], x["keep"]) for x in editor["sections"]] == [
        (s.label, s.keep) for s in sections
    ]
    assert editor["colors"]["keep"].startswith("#")
    for control in ("Split at the playhead", "Set boundary at the playhead", "Copy time"):
        assert f'aria-label="{control}"' in page
    # the refusal is shown once, and the editor takes back what the person had set
    assert refused.count("Nothing was cut. Why") >= 1 and '"restore": true' in refused


def test_a_section_split_in_the_editor_trims_the_middle(prepared, reference, no_baserow):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    copy, review_id, _ = _pending(prepared)
    duration = probe(copy).duration
    rows = [(0, 60, True), (60, 90, False), (90, duration, True)]
    data = {
        "action": "trim",
        "label": ["recording"] * 3,  # a split section keeps its name on both sides
        "start": [trimmer.format_time(a) for a, _, _ in rows],
        "end": [trimmer.format_time(b) for _, b, _ in rows],
        "keep": ["0", "2"],
    }
    with TestClient(create_app(start_queue=False)) as client:
        done = client.post(f"/review/{review_id}/decide", data=data, follow_redirects=False)
    assert done.status_code == 303 and "error" not in done.headers["location"]
    assert run_approvals()
    assert probe(copy).duration == pytest.approx(duration - 30, abs=1.0)


# ------------------------------------------------- approvals are applied in the background
def _form(sections):
    return {
        "action": "trim",
        "label": [s.label for s in sections],
        "start": [trimmer.format_time(s.start) for s in sections],
        "end": [trimmer.format_time(s.end) for s in sections],
        "keep": [str(i) for i, s in enumerate(sections) if s.keep],
    }


def _approve(client, review_id, sections):
    return client.post(f"/review/{review_id}/decide", data=_form(sections), follow_redirects=False)


@pytest.fixture
def portal(prepared, reference, no_baserow):
    """A pending review with one audience question, and a client of the portal."""
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    copy, review_id, sections = _pending(prepared)
    with session_scope() as s:
        review = s.get(m.Review, review_id)
        s.get(m.MediaFile, review.media_file_id).status = "Class trimmer Review"
        from mam.helpers.local_db.repo import set_status

        set_status(s, s.get(m.MediaFile, prepared[0]), "Processing", "t")
        set_status(s, s.get(m.MediaFile, prepared[0]), "Class trimmer Review", "t")
        review.proposal = {
            **review.proposal,
            "audience": {
                "cue_at": 100.0,
                "reference": -20.0,
                "turns": [
                    {"start": 150.0, "end": 160.0, "level": -26.0, "gain_db": 6.0,
                     "text": "Maharaj, why?", "note": ""}
                ],
                "reasons": [],
            },
        }  # fmt: skip
    with TestClient(create_app(start_queue=False)) as client:
        yield client, prepared[0], copy, review_id, sections


def _state(rid, review_id):
    with session_scope() as s:
        jobs = s.scalars(select(m.Job).order_by(m.Job.id)).all()
        return s.get(m.MediaFile, rid), s.get(m.Review, review_id), jobs


def _steps(monkeypatch):
    """Every step the jobs report, with the progress."""
    from mam.manager.queue import JobQueue

    seen = []
    original = JobQueue._reporter

    def spy(self, job_id):
        write = original(self, job_id)

        def reporter(step, fraction):
            seen.append((step, fraction))
            write(step, fraction)

        return reporter

    monkeypatch.setattr(JobQueue, "_reporter", spy)
    return seen


def _events(*actions):
    with session_scope() as s:
        return s.scalars(select(m.FileEvent).where(m.FileEvent.action.in_(actions))).all()


def _clean(copy):
    return [p.name for p in copy.parent.iterdir() if p != copy] == []


def test_approving_queues_the_cut_and_locks_the_file(portal, monkeypatch):
    client, rid, copy, review_id, sections = portal
    before = sha256(copy)
    done = _approve(client, review_id, sections)
    assert done.status_code == 303 and "live=1" in done.headers["location"]
    record, review, jobs = _state(rid, review_id)
    assert sha256(copy) == before, "nothing is cut inside the request"
    assert review.outcome == "pending" and record.status == "Queued"
    assert [(j.tool, j.pool, j.state) for j in jobs] == [("class-trim-approval", "edit", "queued")]
    assert "1 waiting in the queue" in client.get("/nav/status").text
    page = client.get(f"/details/{rid}").text
    assert "changing this file in the background" in page
    assert "Approve and trim" not in page and "Run a tool on this file" not in page
    assert "being applied" in client.get("/reviews").text
    # nothing else starts on the file meanwhile
    again = _approve(client, review_id, sections)
    assert "error" in again.headers["location"]
    run_it = client.post(
        "/actions", data={"tool": "renamer", "ids": str(rid), "mode": "run"},
        follow_redirects=False,
    )  # fmt: skip
    assert "0%20file" in run_it.headers["location"] or "0 file" in run_it.headers["location"]
    saved = client.post(f"/files/{rid}/edit", data={}, follow_redirects=False)
    assert "Not%20saved" in saved.headers["location"] or "Not saved" in saved.headers["location"]
    assert len(_state(rid, review_id)[2]) == 1

    steps = _steps(monkeypatch)
    run_approvals()
    record, review, jobs = _state(rid, review_id)
    assert jobs[0].state == "done", jobs[0].error
    assert "Raised 1 audience" in jobs[0].result["summary"]
    assert review.outcome == "approved" and record.status == "Class trimmer Done"
    assert sha256(copy) != before and _clean(copy)
    assert len(_events("trim", "gain")) == 2
    named = [step for step, _ in steps]
    for step in ("Keeping the untrimmed copy", "Cutting the sections",
                 "Raising the audience", "Checking the new file",
                 "Checking the loudness", "Replacing the copy", "Saving the result"):  # fmt: skip
        assert step in named
    fractions = [f for _, f in steps if f is not None]
    assert fractions == sorted(fractions) or max(fractions) <= 1.0


@pytest.mark.parametrize("how", ["fails", "stopped"])
def test_a_trim_that_fails_or_is_stopped_changes_nothing(portal, monkeypatch, how):
    from mam.helpers.progress import check_cancelled, request_cancel
    from mam.manager.queue import JobQueue

    client, rid, copy, review_id, sections = portal
    before = sha256(copy)
    _approve(client, review_id, sections)

    def broken(*args, **kwargs):
        if how == "fails":
            raise MamError("ffmpeg broke")
        with session_scope() as s:
            job_id = s.scalar(select(m.Job.id).where(m.Job.state == "running"))
        queue.stop_requested.add(job_id)
        request_cancel(job_id)
        check_cancelled()

    queue = JobQueue()
    with monkeypatch.context() as patch:
        patch.setattr(trimmer, "apply_gains", broken)
        queue.execute(queue.claim("edit"))
    record, review, jobs = _state(rid, review_id)
    assert jobs[0].state == ("failed" if how == "fails" else "cancelled")
    assert record.status == "Class trimmer Review" and review.outcome == "pending"
    assert sha256(copy) == before and _clean(copy) and not _events("trim", "gain")
    page = client.get(f"/details/{rid}").text
    assert "Approve and trim" in page  # and it can simply be approved again
    if how == "fails":
        assert "ffmpeg broke" in page


def test_stopping_a_queued_trim_gives_the_review_back(portal):
    client, rid, copy, review_id, sections = portal
    _approve(client, review_id, sections)
    client.post(f"/files/{rid}/stop")
    record, review, jobs = _state(rid, review_id)
    assert jobs[0].state == "cancelled"
    assert record.status == "Class trimmer Review" and review.outcome == "pending"


def test_undo_trim_is_a_background_job(portal, monkeypatch):
    client, rid, copy, review_id, sections = portal
    before = sha256(copy)
    _approve(client, review_id, sections)
    run_approvals()
    trimmed = sha256(copy)
    done = client.post(f"/files/{rid}/undo-trim", follow_redirects=False)
    assert "live=1" in done.headers["location"] and sha256(copy) == trimmed
    assert "Undo trim</button>" not in client.get(f"/details/{rid}").text
    steps = _steps(monkeypatch)
    run_approvals()
    record, _, jobs = _state(rid, review_id)
    assert jobs[-1].state == "done", jobs[-1].error
    assert sha256(copy) == before and _clean(copy) and record.status == "Class trimmer Done"
    assert "Putting the untrimmed copy back" in [s for s, _ in steps]


def test_a_failed_undo_changes_nothing(portal, monkeypatch):
    client, rid, copy, review_id, sections = portal
    _approve(client, review_id, sections)
    run_approvals()
    trimmed = sha256(copy)
    client.post(f"/files/{rid}/undo-trim", follow_redirects=False)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(trimmer.shutil, "copy2", broken)
        run_approvals()
    record, _, jobs = _state(rid, review_id)
    assert jobs[-1].state == "failed" and record.status == "Class trimmer Done"
    assert sha256(copy) == trimmed and _clean(copy)
    assert record.meta["class_trimmer"]["backup"]


def test_the_listening_names_what_it_hears(monkeypatch):
    import numpy as np

    from mam.helpers.progress import reporting
    from mam.tools.class_trimmer import listen

    monkeypatch.setattr(
        listen, "pieces_in", lambda samples, w: [(w[0] + 1, w[0] + 2), (w[0] + 3, w[0] + 4)]
    )
    seen = []
    with reporting(lambda step, fraction: seen.append((step, fraction))):
        listen.transcribe(
            np.zeros(listen.SR * 1000, dtype=np.int16),
            [(0.0, 200.0), (850.0, 1000.0)],
            lambda i, a, b: {"segments": []},
            progress=(0.1, 0.35),
        )
    assert [s for s, _ in seen] == [
        "Listening to the opening 1/2",
        "Listening to the opening 2/2",
        "Listening to the end 1/2",
        "Listening to the end 2/2",
    ]
    assert all(0.1 <= f <= 0.35 for _, f in seen)


def test_no_route_runs_on_the_event_loop():
    """A route that is `async def` runs on the server's event loop, where file work stops every
    other page from answering (an approval did, 2026-12-04)."""
    import inspect

    from fastapi.routing import APIRoute

    from mam.manager.app import create_app

    app = create_app(start_queue=False)
    slow = [
        r.path for r in app.routes
        if isinstance(r, APIRoute) and inspect.iscoroutinefunction(r.endpoint)
    ]  # fmt: skip
    assert slow == []


# ------------------------------------------------- audience passages on the review page
def test_the_review_lists_the_passages_and_takes_the_persons_choice(portal):
    client, rid, copy, review_id, sections = portal
    page = client.get(f"/details/{rid}").text
    assert "Audience speech" in page and 'name="gains"' in page and "Maharaj, why?" in page
    too_much = client.post(
        f"/review/{review_id}/decide",
        data={**_form(sections), "gains": '{"0": [true, 25]}'}, follow_redirects=False,
    )  # fmt: skip
    assert "between%200%20and%2020" in too_much.headers["location"].replace("+", "%20")
    unreadable = client.post(
        f"/review/{review_id}/decide",
        data={**_form(sections), "gains": "[1"}, follow_redirects=False,
    )  # fmt: skip
    assert "error" in unreadable.headers["location"]
    assert not _state(rid, review_id)[2], "nothing was queued"
    done = client.post(
        f"/review/{review_id}/decide",
        data={**_form(sections), "gains": '{"0": [true, 9.5]}'}, follow_redirects=False,
    )  # fmt: skip
    assert "error" not in done.headers["location"]
    run_approvals()
    record, review, jobs = _state(rid, review_id)
    assert jobs[0].state == "done", jobs[0].error
    assert review.outcome == "edited"
    assert record.meta["class_trimmer"]["audience"]["turns"][0]["gain_db"] == 9.5


def test_a_switched_off_passage_is_not_raised(portal):
    client, rid, copy, review_id, sections = portal
    client.post(
        f"/review/{review_id}/decide",
        data={**_form(sections), "gains": '{"0": [false, 6]}'}, follow_redirects=False,
    )  # fmt: skip
    run_approvals()
    assert _state(rid, review_id)[2][0].state == "done"
    assert not _events("gain") and len(_events("trim")) == 1


def test_an_approval_teaches_the_stored_voice(portal):
    client, rid, copy, review_id, sections = portal
    with session_scope() as s:
        review = s.get(m.Review, review_id)
        audience = {**review.proposal["audience"]}
        audience["profile"] = {
            "model": "titanet_large", "vector": [1.0, 0.0], "windows": 200, "trusted": True,
        }  # fmt: skip
        review.proposal = {**review.proposal, "audience": audience}
    _approve(client, review_id, sections)
    run_approvals()
    with session_scope() as s:
        stored = s.scalar(select(m.VoiceProfile))
        assert stored.embedding == [1.0, 0.0] and len(stored.sources) == 1


def test_a_doubtful_passage_sends_an_automatic_trim_to_review(prepared, monkeypatch):
    from mam.tools.class_trimmer.audience import AudiencePlan, Turn

    rid, copy = prepared
    plan = AudiencePlan(reference=-20.0)
    plan.turns = [Turn(150.0, 160.0, -36.0, 12.0, "?", applied=False, label="unsure")]
    monkeypatch.setattr(trimmer, "analyse_audience", lambda *a, **k: plan)
    out = run(rid)
    assert out.state == "review" and "1 passage(s) need your decision" in out.summary
    assert probe(copy).duration > 299
