from __future__ import annotations

import json
from datetime import date

import pytest
from sqlalchemy import select

from mam.config import get_settings
from mam.helpers.baserow.client import WriteResult
from mam.helpers.baserow.merge import merge_update
from mam.helpers.llm import LLMError, LLMReply
from mam.helpers.local_db import models as m
from mam.helpers.local_db import session_scope
from mam.helpers.local_db.app_settings import OPTION_BY_KEY, parse_option, set_baserow_writes
from mam.helpers.local_db.repo import register_original
from mam.helpers.transcriber import Segment, Transcript
from mam.helpers.transcriber.store import save_transcript
from mam.helpers.vedabase import VerseRef
from mam.manager.tools import JobContext
from mam.tools.content_discoverer import prompt as P
from mam.tools.content_discoverer import tool as content
from mam.tools.content_discoverer.validate import check, title_fits, youtube_description
from tests.conftest import make_tone

GOOD = {
    "topics": ["Krishna Prema", "Kali Yuga", "Humility"],
    "title": "Don't Waste Time",
    "description": "First paragraph about the class.\n\nSecond paragraph about humility.",
}


# ------------------------------------------------------------------ validation
def test_check_keeps_good_content():
    c = check(GOOD)
    assert c.topics == ["Krishna Prema", "Kali Yuga", "Humility"]
    assert c.title == "Don't Waste Time" and c.title_words == "Dont-Waste-Time"
    assert not c.problems


def test_title_case_style():
    from mam.tools.content_discoverer.validate import title_case

    assert title_case("humility and the art of listening") == "Humility and the Art of Listening"
    assert title_case("the mind is the friend") == "The Mind Is the Friend"
    assert title_case("Puffed up with pride") == "Puffed Up with Pride"
    assert title_case("Serving ISKCON with love") == "Serving ISKCON with Love"
    assert title_case("what to do in") == "What to Do In"


def test_topics_over_two_words_or_five_are_dropped():
    c = check({**GOOD, "topics": ["a b c", "One", "Two", "Three", "Four", "Five", "Six", "one"]})
    assert c.topics == ["One", "Two", "Three", "Four", "Five"]
    assert any("more than 2 words" in p for p in c.dropped)
    assert any("first 5" in p for p in c.dropped)
    assert not c.problems  # a dropped topic is no reason for a review (decided 2026-11-29)


def test_long_title_is_cut_for_the_filename():
    c = check({**GOOD, "title": "A very long title that goes on and on forever and ever"})
    assert len(c.title_words) <= 48 and any("too long" in p for p in c.problems)


def test_description_gets_the_footer_with_the_year(tmp_path):
    footer = tmp_path / "f.txt"
    footer.write_text("Copyrights {year} Foundation\n", encoding="utf-8")
    out = youtube_description("Body.", footer, date(2031, 5, 1))
    assert out == "Body.\n\nCopyrights 2031 Foundation"


def test_repo_footer_matches_the_spec():
    text = youtube_description("x", get_settings().content_footer_path, date(2026, 1, 1))
    assert "https://kadambafoundation.com/donations" in text
    assert "Copyrights ℗ & © 2026 Kadamba Foundation" in text


def test_parse_reply_accepts_a_code_fence():
    assert P.parse_reply('```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(ValueError):
        P.parse_reply("no json here")


# ------------------------------------------------------------------ the filename
@pytest.mark.parametrize(
    "what,category,expected",
    [
        ("SB-9-20-20", "Srimad-bhagavatam", "SB-9-20-20-Dont-Waste-Time"),
        ("SB-9-20-20-27", "Srimad-bhagavatam", "SB-9-20-20-27-Dont-Waste-Time"),
        ("SB-9-20-20-Existing-title", "Srimad-bhagavatam", None),
        ("Vyasa-puja", "Vyasa-puja", None),  # no verse: the filename is left alone
        (None, None, None),
    ],
)
def test_plan_name(what, category, expected):
    new, _ = content.plan_name(what, category, "Dont-Waste-Time")
    assert new == expected


def test_plan_name_uses_the_verse_the_class_discoverer_found():
    new, _ = content.plan_name(None, None, "Dont-Waste-Time", VerseRef.from_what("BG-2-51"))
    assert new == "BG-2-51-Dont-Waste-Time"


def test_evidence_title_follows_the_renamer_rule():
    ev = content.evidence_for(
        "BG-2-51-Dont-Waste-Time", VerseRef.from_what("BG-2-51"), "Don't waste"
    )
    assert ev["what"] == "BG-2-51-Dont-Waste-Time" and ev["title"] == "BG 2.51 - Dont waste"


# ------------------------------------------------------------------- the job
class FakeProvider:
    name, model = "fake", "fake-1"

    def __init__(self, answers):
        self.answers, self.calls, self.billed = list(answers), [], []

    def complete(self, system, user, *, max_tokens=4000):
        self.calls.append(user)
        self.billed.append((1000, 200))  # the API bills every answer, usable or not
        return LLMReply(self.answers.pop(0), "fake", "fake-1", 1000, 200)


@pytest.fixture
def prepared(settings, monkeypatch, reference, no_baserow):
    monkeypatch.setenv("CONTENT_REVIEW_FIRST", "0")
    get_settings.cache_clear()
    monkeypatch.setattr(content, "VedabaseClient", lambda settings=None: object())
    monkeypatch.setattr(content, "verse_context", lambda client, ref: None)

    def make(what="BG-2-51", category="Bhagavad-gita", answers=None):
        answers = answers or (json.dumps(GOOD),)
        provider = FakeProvider(answers)
        monkeypatch.setattr(content, "get_provider", lambda settings: provider)
        original = make_tone(get_settings().media_sample_files_path / "o.mp3", seconds=5)
        with session_scope() as s:
            record = register_original(s, original)
            record.sha256 = "abc123"
            record.meta = {
                "proposal": {"what": what, "category": category},
                "class_discoverer": {"class_start": 60.0, "languages": ["English"]},
            }
            record.status = "Class discoverer Done"
            rid = record.id
            save_transcript(
                s,
                Transcript(
                    [Segment(0, 9, "Greetings."), Segment(55, 70, "Time is precious.")],
                    "en",
                    "t",
                    "1",
                    "tiny",
                    None,
                    "cpu",
                    content_sha256="abc123",
                ),
            )
        return rid, provider

    return make


def run(rid, *, dry_run=False):
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        return content.run_content_discoverer(JobContext(1, s, get_settings(), dry_run, {}, record))


def test_job_writes_results_and_queues_the_title(prepared):
    rid, provider = prepared()
    out = run(rid)
    assert out.state == "done", out.summary
    assert out.data["topics"][0] == "Krishna Prema"
    assert "Time is precious." in provider.calls[0] and "Greetings." not in provider.calls[0]
    with session_scope() as s:
        job = s.scalar(select(m.Job).where(m.Job.tool == "renamer"))
        assert job.params["evidence"]["what"] == "BG-2-51-Dont-Waste-Time"
        assert s.get(m.MediaFile, rid).meta["content_discoverer"]["title"] == "Don't Waste Time"


def test_second_run_uses_the_cache(prepared):
    rid, provider = prepared(answers=(json.dumps(GOOD),))
    run(rid)
    out = run(rid)
    assert out.data["usage"]["cached"] and len(provider.calls) == 1


def test_a_bad_answer_is_retried_once(prepared):
    rid, provider = prepared(answers=("not json", json.dumps(GOOD)))
    assert run(rid).state == "done" and len(provider.calls) == 2


def test_a_title_too_long_for_a_filename_is_shortened_without_a_review(prepared):
    long = {**GOOD, "title": "Great devotees always teach humble young people"}
    rid, provider = prepared(answers=(json.dumps(long), "Cloud Over Krishna"))
    out = run(rid)
    assert out.state == "done", out.summary
    assert len(provider.calls) == 2 and "Great devotees" in provider.calls[1]
    with session_scope() as s:
        assert s.get(m.MediaFile, rid).meta["content_discoverer"]["title"] == "Cloud Over Krishna"
        job = s.scalar(select(m.Job).where(m.Job.tool == "renamer"))
        assert job.params["evidence"]["what"].endswith("Cloud-Over-Krishna")


def test_a_title_that_stays_too_long_still_goes_to_review(prepared):
    long = {**GOOD, "title": "Great devotees always teach humble young people"}
    rid, _ = prepared(
        answers=(json.dumps(long), "Still great devotees always teach humble young people")
    )
    assert run(rid).state == "review"


def test_every_billed_answer_counts_also_the_unusable_ones(prepared):
    """The Anthropic Console bills a refused, cut off or unusable answer too: the header total
    must include them (they are never stored in the cache)."""
    from mam.helpers.llm.usage import usage_total

    rid, _ = prepared(answers=("not json", json.dumps(GOOD)))
    run(rid)
    with session_scope() as s:
        total = usage_total(s, (2.0, 10.0))
    assert (total["input_tokens"], total["output_tokens"]) == (2000, 400)  # both calls
    assert total["cost_usd"] == pytest.approx(2000 * 2 / 1e6 + 400 * 10 / 1e6)
    run(rid)  # the answer is cached now: nothing is billed again
    with session_scope() as s:
        assert usage_total(s, (2.0, 10.0))["input_tokens"] == 2000


def test_two_bad_answers_fail_the_job(prepared):
    rid, _ = prepared(answers=("nope", "still nope"))
    with pytest.raises(LLMError):
        run(rid)


def test_first_results_go_to_review(prepared, monkeypatch):
    monkeypatch.setenv("CONTENT_REVIEW_FIRST", "1")
    get_settings.cache_clear()
    rid, _ = prepared()
    out = run(rid)
    assert out.state == "review"
    with session_scope() as s:
        review = s.scalar(select(m.Review).where(m.Review.tool == "content-discoverer"))
        assert "Trial" in review.reason and review.proposal["new_what"].endswith("Dont-Waste-Time")
        assert s.scalar(select(m.Job).where(m.Job.tool == "renamer")) is None  # nothing yet


def test_approval_edits_and_queues_the_renamer(prepared, monkeypatch):
    monkeypatch.setenv("CONTENT_REVIEW_FIRST", "1")
    get_settings.cache_clear()
    rid, _ = prepared()
    run(rid)
    with session_scope() as s:
        review = s.scalar(select(m.Review).where(m.Review.tool == "content-discoverer"))
        msg = content.decide_review(
            s,
            review,
            topics="Humility, Time",
            title="Time is precious",
            description="One.\n\nTwo.",
            use_new=set(),
            operator="t",
            note=None,
        )
        assert review.outcome == "edited" and "Renamer is queued" in msg
        job = s.scalar(select(m.Job).where(m.Job.tool == "renamer"))
        assert job.params["evidence"]["what"] == "BG-2-51-Time-Is-Precious"


def test_existing_baserow_values_make_a_review(prepared, monkeypatch):
    rid, _ = prepared()
    monkeypatch.setattr(
        content,
        "write_content",
        lambda *a, **k: {
            "action": "update",
            "row_id": 5,
            "dry_run": False,
            "conflicts": {"themes": ["Old", "New"]},
        },
    )
    out = run(rid)
    assert out.state == "review" and "themes" in out.summary
    with session_scope() as s:
        review = s.scalar(select(m.Review).where(m.Review.tool == "content-discoverer"))
        assert review.proposal["conflicts"]["themes"] == ["Old", "New"]


def test_dry_run_asks_the_model_but_changes_nothing(prepared):
    rid, provider = prepared()
    out = run(rid, dry_run=True)
    assert out.state == "info" and out.summary.startswith("Would:") and len(provider.calls) == 1
    with session_scope() as s:
        assert s.scalar(select(m.Job).where(m.Job.tool == "renamer")) is None
        assert "content_discoverer" not in s.get(m.MediaFile, rid).meta


def test_no_transcript_is_a_clear_error(prepared):
    rid, _ = prepared()
    with session_scope() as s:
        s.get(m.MediaFile, rid).sha256 = "other"
    with pytest.raises(Exception, match="Class Discoverer|class discoverer|Class discoverer"):
        run(rid)


def test_kirtan_only_is_skipped(prepared):
    rid, _ = prepared()
    with session_scope() as s:
        s.get(m.MediaFile, rid).derivation = "kirtan"
    assert run(rid).state == "skipped"


# ------------------------------------------------------------------- the portal
def test_settings_options_and_menu():
    from mam.manager.tools import menu_tools, next_in_pipeline

    assert next_in_pipeline("class-discoverer") == "content-discoverer"
    assert "content-discoverer" in [t.name for t in menu_tools()]
    assert parse_option(OPTION_BY_KEY["llm_effort"], "medium") == "medium"
    with pytest.raises(ValueError):
        parse_option(OPTION_BY_KEY["llm_effort"], "extreme")


def test_review_page_through_the_portal(prepared, monkeypatch):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    monkeypatch.setenv("CONTENT_REVIEW_FIRST", "1")
    get_settings.cache_clear()
    rid, _ = prepared()
    run(rid)
    with session_scope() as s:
        review_id = s.scalar(select(m.Review).where(m.Review.tool == "content-discoverer")).id
    with TestClient(create_app(start_queue=False)) as client:
        page = client.get(f"/details/{rid}")
        assert page.status_code == 200 and "Themes, title and description" in page.text
        assert "Krishna Prema, Kali Yuga" in page.text
        done = client.post(
            f"/review/{review_id}/decide",
            data={
                "action": "approve",
                "topics": "Time",
                "title": "Use time well",
                "description": "A.\n\nB.",
            },
            follow_redirects=False,
        )
        assert done.status_code == 303
        assert client.get("/settings").status_code == 200
        after = client.get(f"/details/{rid}").text
        assert 'name="topics" value="Time"' in after
        assert "<textarea" in after and "A.\n\nB." in after
        assert "<current year>" not in after
    with session_scope() as s:
        assert s.get(m.Review, review_id).outcome == "edited"
        assert s.get(m.MediaFile, rid).status == "Content discoverer Done"


def test_edit_on_the_file_page_is_kept_with_the_results(prepared):
    from mam.tools.content_discoverer.tool import save_content_edit, stored_results

    rid, _ = prepared()
    run(rid)
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        msg = save_content_edit(record, "Time, Service", "New text.", "Edwin", write=False)
        assert "Baserow not changed" in msg
        shown = stored_results(record)
        assert shown["topics"] == ["Time", "Service"] and shown["description"] == "New text."
        assert save_content_edit(record, "Time, Service", "New text.", "Edwin", write=False) is None


# ------------------------------------------------------- review remarks of 2026-11-24
def test_broad_themes_are_dropped():
    from mam.tools.content_discoverer.validate import broad_set

    broad = broad_set("Krishna Consciousness, Devotion")
    c = check({**GOOD, "topics": ["krishna-consciousness", "Humble Inquiry"]}, broad)
    assert c.topics == ["Humble Inquiry"]
    assert any("broad themes" in p for p in c.dropped) and not c.problems


def test_description_must_name_place_and_year():
    c = check(GOOD, facts={"place": "Oslo", "year": "2011"})
    assert any("place (Oslo)" in p for p in c.problems)
    assert any("year (2011)" in p for p in c.problems)
    ok = {**GOOD, "description": "Recorded in Oslo in 2011.\n\nMore."}
    assert not check(ok, facts={"place": "Oslo", "year": "2011"}).problems


def test_custom_footer_wins_over_the_file(tmp_path):
    out = youtube_description(
        "Body.", get_settings().content_footer_path, date(2031, 1, 1), "(c) {year} X"
    )
    assert out == "Body.\n\n(c) 2031 X"


def test_facts_for_the_first_sentence():
    assert P.spoken_date("2011-08-20") == "20 August 2011"
    assert P.spoken_date("2011-MM-DD") is None
    assert P.place_text("Oslo", "no") == "Oslo, Norway"
    assert P.place_text("Zoom-livestream", None) == "Zoom livestream"


def test_glossary_spelling_in_the_answer():
    from mam.helpers.transcriber import glossary as G
    from mam.tools.content_discoverer.spelling import fix_content

    glossary = G.load(get_settings().sanskrit_glossary_path)
    out = fix_content(
        {"topics": ["Lord Chaitanya"], "title": "Chaitanya on humility", "description": "x"},
        glossary,
    )
    assert out["topics"] == ["Lord Caitanya"]
    assert out["title"].startswith("Caitanya")


def test_new_settings_are_options():
    assert OPTION_BY_KEY["content_footer"].kind == "textarea"
    assert parse_option(OPTION_BY_KEY["content_footer"], " a\r\nb ") == "a\nb"
    assert parse_option(OPTION_BY_KEY["content_broad_themes"], "A,  b ,") == "A, b"


def test_settings_blocks_follow_the_pipeline_order_in_two_columns():
    import re

    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    with TestClient(create_app(start_queue=False)) as client:
        html = client.get("/settings").text
    left, right = html.split('<div class="col-12 col-lg-6">')[1:3]
    heads = lambda part: re.findall(r'class="card-header[^"]*">(?:<i[^>]*></i>)?([A-Za-z ]+)', part)  # noqa: E731
    tools = ["Renamer", "Kirtan splitter", "Class discoverer", "Content discoverer"]
    assert [h for h in heads(left) if h in tools] == tools
    assert [h.strip() for h in heads(right)][:3] == ["Review", "General", "Advanced"]
    assert "Reset the media manager" in heads(right)[-1] or "Reset" in right


# ------------------------------------------------------ results after approval (2026-11-25)
class RowClient:
    """A Baserow client over one media row, with the real fill-empty merge policy."""

    media_table = 1
    row: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_row(self, table, row_id):
        return dict(RowClient.row)

    def update_row(self, table, row_id, values, *, tool, media_file_id, dry_run, overwrite):
        merged = merge_update(
            RowClient.row, values, multi_select_fields=set(), tool=tool, overwrite=overwrite
        )
        if not dry_run:
            RowClient.row.update(merged.payload)
        return WriteResult(1, dry_run, row_id, merged.payload, None, merged.conflicts)


@pytest.fixture
def in_review(prepared, monkeypatch):
    """A file in the trial review whose Baserow row already has themes and a description."""
    monkeypatch.setenv("CONTENT_REVIEW_FIRST", "1")
    get_settings.cache_clear()
    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", RowClient)
    RowClient.row = {"themes": "Old theme", "media_description": "Old text.", "youtube_desc": True}
    rid, _ = prepared()
    with session_scope() as s:
        s.get(m.MediaFile, rid).baserow_row_id = 5
    run(rid)
    return rid


def approve(*, use_new=(), description=None):
    with session_scope() as s:
        review = s.scalar(select(m.Review).where(m.Review.tool == "content-discoverer"))
        msg = content.decide_review(
            s,
            review,
            topics=", ".join(review.proposal["topics"]),
            title=review.proposal["title"],
            description=description or review.proposal["description"],
            use_new=set(use_new),
            operator="t",
            note=None,
        )
        return msg, review.outcome


def test_trial_review_shows_the_values_already_in_baserow(in_review):
    with session_scope() as s:
        review = s.scalar(select(m.Review).where(m.Review.tool == "content-discoverer"))
        assert review.proposal["conflicts"]["themes"][0] == "Old theme"
        assert review.proposal["conflicts"]["media_description"][0] == "Old text."


def test_approval_with_the_switch_off_writes_nothing(in_review):
    msg, _ = approve(use_new={"themes", "description"})
    assert "logged only" in msg
    assert RowClient.row["themes"] == "Old theme"


def test_approval_says_what_baserow_kept(in_review):
    set_baserow_writes(True)
    msg, _ = approve()
    assert "keeps its own themes and description" in msg and "written" not in msg
    assert RowClient.row["themes"] == "Old theme"


def test_approval_says_what_was_written_and_what_kept(in_review):
    set_baserow_writes(True)
    msg, _ = approve(use_new={"themes"})
    assert "themes written (row 5)" in msg and "keeps its own description" in msg
    assert RowClient.row["themes"] == "Krishna Prema, Kali Yuga, Humility"


def test_browser_line_endings_are_not_an_edit(in_review):
    msg, outcome = approve(description=GOOD["description"].replace("\n", "\r\n"))
    assert outcome == "approved"
    with session_scope() as s:
        saved = s.get(m.MediaFile, in_review).meta["content_discoverer"]["approved"]
        assert saved["description"] == GOOD["description"]


def test_file_page_shows_the_approved_results(in_review):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    approve(use_new={"themes"}, description="Edited first.\n\nEdited second.")
    with TestClient(create_app(start_queue=False)) as client:
        page = client.get(f"/details/{in_review}").text
    assert 'id="content-results"' in page
    assert "Krishna Prema, Kali Yuga, Humility" in page and "Don&#39;t Waste Time" in page
    assert "Edited first." in page and "kadambafoundation.com/donations" in page
    assert "Baserow keeps its own description" in page


def test_file_page_shows_results_that_needed_no_review(prepared):
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    rid, _ = prepared()
    run(rid)
    with TestClient(create_app(start_queue=False)) as client:
        page = client.get(f"/details/{rid}").text
    assert 'id="content-results"' in page and "Second paragraph about humility." in page


def test_file_page_shows_an_approval_stored_without_its_description(in_review):
    """Approvals made before 2026-11-25 stored only the topics and title."""
    from fastapi.testclient import TestClient

    from mam.manager.app import create_app

    approve()
    with session_scope() as s:
        record = s.get(m.MediaFile, in_review)
        meta = dict(record.meta)
        cd = dict(meta["content_discoverer"])
        cd["approved"] = {"topics": ["Time"], "title": "Use time"}
        record.meta = {**meta, "content_discoverer": cd}
    with TestClient(create_app(start_queue=False)) as client:
        page = client.get(f"/details/{in_review}").text
    assert "Time" in page and "First paragraph about the class." in page


def test_the_title_rename_keeps_the_content_discoverer_status(prepared):
    rid, _ = prepared()
    run(rid)
    with session_scope() as s:
        job = s.scalar(select(m.Job).where(m.Job.tool == "renamer"))
        assert job.params["keep_status"] is True


def test_footer_accepts_current_year_as_the_spec_writes_it(tmp_path):
    out = youtube_description("x", tmp_path / "none", date(2031, 1, 1), "© <current year> X")
    assert out.endswith("© 2031 X")


def test_baserow_write_does_not_hold_the_callers_database_lock(prepared, monkeypatch):
    """A page Save changed the record and then wrote to Baserow, whose log uses its own session:
    that was 'database is locked' (2026-11-29). write_content releases the caller's session."""
    from mam.tools.content_discoverer.tool import write_content

    rid, _ = prepared()
    seen = {}

    class Client:
        media_table = 1

        def __init__(self, settings=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def update_row(self, *a, **k):
            with session_scope() as other:  # like BaserowClient._log
                other.add(
                    m.BaserowWriteLog(table_id=1, row_id=5, action="update", tool="t", dry_run=True)
                )
            seen["logged"] = True
            return WriteResult(1, True, 5, {}, None, {})

    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", Client)
    with session_scope() as s:
        s.connection().exec_driver_sql("PRAGMA busy_timeout=200")
        record = s.get(m.MediaFile, rid)
        record.baserow_row_id = 5
        record.meta = {**(record.meta or {}), "touched": True}  # a pending change in this session
        s.flush()  # the page's save() has already written: this session holds the lock
        write_content(record, {"themes": "x"}, get_settings(), dry_run=True)
    assert seen.get("logged")


@pytest.mark.parametrize(("setting", "replaced"), [("true", True), ("false", False)])
def test_overwrite_setting_decides_whether_baserow_values_are_replaced(
    prepared, monkeypatch, setting, replaced
):
    """Decided 2026-11-29: "Overwrite existing Baserow values" (default on)."""
    monkeypatch.setenv("CONTENT_OVERWRITE_BASEROW", setting)
    get_settings.cache_clear()
    seen = {}

    def fake_write(record, values, settings, *, dry_run, live=False, overwrite=frozenset()):
        seen["overwrite"] = set(overwrite)
        return {"action": "update", "row_id": 1, "dry_run": False, "conflicts": {}}

    monkeypatch.setattr(content, "write_content", fake_write)
    rid, _ = prepared()
    outcome = run(rid)
    assert outcome.state == "done"
    # the name fields the portal knows are replaced too (decided 2026-11-30)
    expected = {"themes", "media_description", "title", "category", "tag"}
    assert seen["overwrite"] == (expected if replaced else set())


def test_credit_refusal_sets_and_clears_the_alert(tmp_path):
    from types import SimpleNamespace

    from mam.helpers.llm import count_billed
    from mam.helpers.llm.usage import credit_alert

    with session_scope() as s:
        provider = SimpleNamespace(billed=[], credit_low=True)
        count_billed(s, provider)
        assert credit_alert(s)
        provider.credit_low = False
        count_billed(s, provider)
        assert not credit_alert(s)


def test_split_kirtan_title_gets_the_class_once_the_verse_is_known(prepared):
    from mam.helpers.local_db.repo import register_derived

    rid, _ = prepared()
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        path = make_tone(get_settings().media_sample_files_path / "k.mp3", seconds=3)
        kirtan = register_derived(s, record, path, "kirtan")
        kirtan.title = "Jaya-radha-madhava"
        kid = kirtan.id
    out = run(rid)
    assert out.state == "done", out.summary
    assert out.data["kirtan_rows"] == [kid]
    with session_scope() as s:
        assert s.get(m.MediaFile, kid).title == "Jaya-radha-madhava - Class on BG 2.51"


def test_renamer_creates_a_row_when_the_remembered_row_was_deleted(monkeypatch, reference):
    """After rows were deleted in Baserow a cached match points at a row that is gone (404):
    the Renamer must refresh and create a new row instead of failing."""
    from pathlib import Path
    from types import SimpleNamespace

    from mam.errors import BaserowError
    from mam.tools.renamer import tool as renamer

    calls = []

    class GoneClient:
        media_table = 1

        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def update_row(self, *a, **k):
            raise BaserowError('Baserow GET x failed: 404 {"error":"ERROR_ROW_DOES_NOT_EXIST"}')

        def create_row(self, table, values, **k):
            calls.append(values)
            return SimpleNamespace(row_id=77, dry_run=True, conflicts=None)

    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", GoneClient)
    refreshed = []
    monkeypatch.setattr(
        renamer, "get_reference", lambda refresh=False, **k: refreshed.append(refresh) or reference
    )
    monkeypatch.setattr(renamer, "baserow_values", lambda *a, **k: {"title": "T"})
    record = SimpleNamespace(id=1, kind="audio", baserow_row_id=3302)
    proposal = {"baserow_row_id": 3302, "what": "BG-2-51", "date": "2011-08-29"}
    out = renamer.write_baserow(record, proposal, Path("/x/a.mp3"), get_settings(), dry_run=True)
    assert out["action"] == "create" and out["row_id"] == 77
    assert True in refreshed and record.baserow_row_id is None and calls


# ------------------------------------------- overwrite covers the name fields (2026-11-30)
OLD_ROW = {
    "title": "2008-01-04-2",
    "category": "Unknown",
    "date": "2008-01-05",
    "tag": "2.15",
    "place_location": "Radhadesh",
    "country": "Belgium",
    "themes": "Old theme",
    "media_description": "Old text.",
}


@pytest.fixture
def filed(prepared, monkeypatch):
    """A file whose Baserow row already holds other (partly wrong) values, as row 3146 did."""
    monkeypatch.setattr("mam.helpers.baserow.BaserowClient", RowClient)

    def make(what="BG-2-51", category="Bhagavad-gita", row=None):
        RowClient.row = dict(OLD_ROW if row is None else row)
        # the description names the place and year, or the run goes to review
        answer = {**GOOD, "description": "Recorded in Oslo in 2008.\n\nMore about humility."}
        rid, _ = prepared(what=what, category=category, answers=(json.dumps(answer),))
        with session_scope() as s:
            record = s.get(m.MediaFile, rid)
            record.baserow_row_id = 5
            proposal = {
                **record.meta["proposal"],
                "when": "2008-01-04",
                "verse_tag": "2.51" if what and what.startswith("BG") else None,
                "title": "BG 2.51" if what and what.startswith("BG") else what,
                "place_name": "Oslo",
                "cc": "no",
            }
            record.meta = {**record.meta, "proposal": proposal}
        return rid

    return make


def test_overwrite_replaces_category_and_the_other_fields(filed):
    set_baserow_writes(True)
    out = run(filed())
    assert out.state == "done", out.summary
    assert RowClient.row["category"] == "Bhagavad-gita"
    assert RowClient.row["title"] == "BG 2.51 - Dont Waste Time"
    assert (RowClient.row["date"], RowClient.row["tag"]) == ("2008-01-04", "2.51")
    assert (RowClient.row["place_location"], RowClient.row["country"]) == ("Oslo", "Norway")
    assert RowClient.row["themes"] != "Old theme"
    assert "replaced" in out.summary and "category" in out.summary


def test_with_overwrite_off_the_name_fields_stay(filed, monkeypatch):
    monkeypatch.setenv("CONTENT_OVERWRITE_BASEROW", "false")
    set_baserow_writes(True)
    rid = filed(row={**OLD_ROW, "themes": "", "media_description": ""})
    run(rid)
    for name in ("title", "category", "date", "tag", "place_location", "country"):
        assert RowClient.row[name] == OLD_ROW[name]


def test_overwrite_changes_nothing_while_the_writes_switch_is_off(filed):
    run(filed())
    assert RowClient.row == OLD_ROW


@pytest.mark.parametrize("general", ["Unknown", "Various", "Class"])
def test_a_general_category_never_replaces_the_one_in_baserow(filed, general):
    set_baserow_writes(True)
    rid = filed(what=general, category=general, row={**OLD_ROW, "category": "Festivals"})
    run(rid)
    assert RowClient.row["category"] == "Festivals"


def test_without_a_verse_the_title_in_baserow_stays(filed):
    set_baserow_writes(True)
    rid = filed(what="Vyasa-puja", category="Vyasa-puja", row={**OLD_ROW, "title": "My title"})
    run(rid)
    assert RowClient.row["title"] == "My title" and RowClient.row["category"] == "Vyasa-puja"


def test_a_title_already_in_the_filename_goes_to_baserow(filed):
    set_baserow_writes(True)
    rid = filed(what="BG-2-51-Ego-and-the-Guru")
    with session_scope() as s:
        record = s.get(m.MediaFile, rid)
        proposal = {**record.meta["proposal"], "title": "BG 2.51 - Ego and the Guru"}
        record.meta = {**record.meta, "proposal": proposal}
    run(rid)
    assert RowClient.row["title"] == "BG 2.51 - Ego and the Guru"


def test_approving_replaces_the_name_fields_when_overwrite_is_on(filed, monkeypatch):
    monkeypatch.setenv("CONTENT_REVIEW_FIRST", "1")
    set_baserow_writes(True)
    rid = filed()
    assert run(rid).state == "review" and RowClient.row["category"] == "Unknown"
    approve()
    assert RowClient.row["category"] == "Bhagavad-gita"
    assert RowClient.row["title"].startswith("BG 2.51 - ")


# ------------------------------------------- length counts main words (2026-11-30)
@pytest.mark.parametrize(
    "title,fits",
    [
        ("Ego and the Need for a Guru", True),  # 3 main words, 4 small ones
        ("Humble Questions Open the Heart to Sacred Knowledge", False),  # over 48 characters
        ("Humble Questions Open the Heart to Wisdom", True),
        ("Great Devotees Always Teach Humble Young People", False),  # 7 main words
        ("The Art of the Heart in the Age of Kali", False),  # 5 small words
    ],
)
def test_a_title_is_limited_by_its_main_and_small_words(title, fits):
    assert title_fits(title) is fits


def test_small_words_do_not_make_a_title_too_long():
    c = check({**GOOD, "title": "Ego and the need for a guru"})
    assert c.title_words == "Ego-and-the-Need-for-a-Guru" and not c.problems


def test_a_cut_title_never_ends_on_a_small_word():
    c = check({**GOOD, "title": "Great devotees always teach humble young people of the world"})
    assert c.title_words == "Great-Devotees-Always-Teach-Humble-Young"
    c = check({**GOOD, "title": "Faith Love Hope Grace Trust and the Mercy of Guru"})
    assert c.title_words == "Faith-Love-Hope-Grace-Trust-and-the-Mercy"


def test_the_prompts_ask_to_keep_the_small_words():
    for text in (P.SYSTEM, P.SHORTEN_SYSTEM):
        assert "main words" in text and "the Need for a Guru" in text
    assert "seventh word" not in P.SYSTEM
    assert (P.PROMPT_VERSION, P.SHORTEN_VERSION) == ("content-7", "shorten-3")
