"""The class trimmer job on a synthetic recording (real ffmpeg cuts, scripted transcript)."""

from __future__ import annotations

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
from tests.conftest import make_tone

VERSE = Verse(
    transliteration="sutah pratyaksa-vaktrenasya kimcid atmano grhe tasmad bhagavan svayam",
    translation="The great sage Maitreya said that the Supreme Lord is the father of all beings",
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
    with session_scope() as s:  # the announcement was not heard
        record = s.get(m.MediaFile, rid)
        record.meta = {"class_discoverer": {}}
    out = run(rid)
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


def test_review_page_renders_and_approves(prepared, reference, no_baserow):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    rid, copy = prepared
    with session_scope() as s:
        s.get(m.MediaFile, rid).meta = {"class_discoverer": {}}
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

    def fake(audio, spans, settings, language="en", *, wanted=None, known=None):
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
    with session_scope() as s:  # the announcement was not heard: the result waits
        s.get(m.MediaFile, rid).meta = {"class_discoverer": {}}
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
    assert probe(copy).duration == pytest.approx(duration - 30, abs=1.0)
