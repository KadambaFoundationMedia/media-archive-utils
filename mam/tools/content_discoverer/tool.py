"""Content discoverer job: themes, a title and a YouTube description from the transcript.

Decisions (Edwin, 2026-11-24, see SPEC.md section 4):
- The Claude API writes the text (pluggable provider, results cached by input and prompt version).
- Existing themes or descriptions in Baserow are never overwritten: a difference goes to review.
- The first N results (Settings: content_review_first, default 0 = never) go to review, then
  it works alone.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mam.config import Settings
from mam.errors import MamError, VedabaseError
from mam.helpers.llm import (
    LLMError,
    cached_reply,
    count_billed,
    get_provider,
    start_counting,
    store_reply,
)
from mam.helpers.local_db import models as m
from mam.helpers.local_db.repo import set_status
from mam.helpers.progress import report
from mam.helpers.transcriber import glossary as G
from mam.helpers.transcriber import load_transcript
from mam.helpers.transcriber.unclear import marked_transcript
from mam.helpers.vedabase import VedabaseClient, VerseRef
from mam.manager.tools import JobContext, ToolOutcome
from mam.tools.class_discoverer.tool import filename_verse, not_a_class
from mam.tools.content_discoverer import prompt as P
from mam.tools.content_discoverer.spelling import fix_content, terms_in
from mam.tools.content_discoverer.validate import (
    Content,
    broad_set,
    check,
    filename_words,
    title_fits,
    usable,
    youtube_description,
)

# The answer limit counts the model's thinking too; a long class needs room (4000 cut one off,
# seen 2026-12-05 on an 80 minute class). It is only a ceiling: the answer itself is short.
MAX_ANSWER_TOKENS = 16000

log = logging.getLogger(__name__)
TOOL = "content-discoverer"
PURPORT_WORDS = 400
MAX_NAME = 128


# ------------------------------------------------------------------ the filename
def current_what(record: m.MediaFile) -> str | None:
    proposal = (record.meta or {}).get("proposal") or {}
    return proposal.get("what") or None


def split_what(what: str | None) -> tuple[str, str]:
    """('SB-9-20-20', 'Dont-waste-time') for 'SB-9-20-20-Dont-waste-time'."""
    from mam.tools.renamer.parse import find_verse

    if not what:
        return "", ""
    verse = find_verse(what)
    if verse is None or verse.start != 0:
        return "", what
    return verse.code, what[verse.end :].strip(" -_")


def plan_name(
    what: str | None, category: str | None, title_words: str, ref: VerseRef | None = None
) -> tuple[str | None, str]:
    """The new WHAT with the title added, or None when the filename stays as it is.

    Decided 2026-11-24: only a class with a verse gets a title in its filename. A recording
    without a verse (a festival file named `Vyasa-puja`) keeps its name; its title is only
    stored with the results. A filename that already has a title keeps it.
    """
    verse, rest = split_what(what)
    if not verse and ref is not None:
        verse = ref.what  # the Renamer has not yet written the verse the class discoverer found
    if not verse:
        return None, "The recording has no verse, so the filename is not changed."
    if rest:
        return None, "The filename already has a title, so it is kept."
    if not title_words:
        return None, "No title was written."
    new = f"{verse}-{title_words}"
    return new, f"The title is added to the filename: {new}."


from mam.tools.renamer.titles import build_title  # noqa: E402


def evidence_for(new_what: str, verse: VerseRef | None, title: str) -> dict[str, Any]:
    spaced = " ".join(filename_words(title).split("-"))
    return {
        "what": new_what,
        "title": build_title(verse.readable if verse else None, spaced),
        "source": TOOL,
    }


# ---------------------------------------------------------------------- the model
def verse_context(client: VedabaseClient, ref: VerseRef | None) -> dict[str, Any] | None:
    if ref is None:
        return None
    first = ref.verses()[0]
    try:
        verse = client.fetch(first)
    except VedabaseError:
        log.warning("vedabase.io is not reachable: the verse text is left out", exc_info=True)
        return {"readable": ref.readable}
    if verse is None:
        return {"readable": ref.readable}
    return {
        "readable": ref.readable,
        "translation": verse.translation,
        "purport": P.excerpt(verse.purport, PURPORT_WORDS) if verse.purport else "",
    }


def place_aliases(place: str | None) -> list[str]:
    """Other spellings of the place from the Baserow place_country Aliases (best effort)."""
    if not place:
        return []
    try:
        from mam.tools.renamer.knowledge import get_reference

        ref = get_reference()
        target = ref.find_place(place)
        if target is None:
            return []
        return [k for k, v in ref.places.items() if v.name == target.name]
    except Exception:  # noqa: BLE001 - aliases only make the check more lenient
        return []


def recording_facts(record: m.MediaFile, ref: VerseRef | None) -> dict[str, str]:
    """Date, place and scripture of the recording, for the description's first sentence."""
    proposal = (record.meta or {}).get("proposal") or {}
    facts: dict[str, str] = {}
    when = P.spoken_date(record.rec_date or proposal.get("when"))
    if when:
        facts["date"] = when
        facts["year"] = when.split()[-1]
    place = P.place_text(proposal.get("place_name") or proposal.get("place"), proposal.get("cc"))
    if place:
        facts["place"] = place
        aliases = place_aliases(proposal.get("place_name") or proposal.get("place"))
        if aliases:
            facts["place_aliases"] = "|".join(aliases)
    if ref is not None:
        facts["scripture"] = f"{P.SCRIPTURES.get(ref.book, ref.book)} {ref.tag}"
    return facts


def cost_usd(settings: Settings, usage: dict[str, Any]) -> float | None:
    if usage.get("cached") or not usage.get("input_tokens"):
        return None
    from mam.helpers.llm.prices import prices_for

    price_in, price_out = prices_for(settings.llm_model)
    return round(
        usage["input_tokens"] * price_in / 1e6
        + (usage.get("output_tokens") or 0) * price_out / 1e6,
        4,
    )


def shorten_title(session: Session, provider: Any, title: str, usage: dict[str, Any]) -> str:
    """Ask the model for a shorter version of a title that does not fit a filename (cached). The
    original is kept when the answer is no better: it then goes to review as before."""
    cached = cached_reply(session, provider, P.SHORTEN_VERSION, P.SHORTEN_SYSTEM, title)
    try:
        # The limit counts the model's thinking too: 100 tokens cut the answer off (2026-12-05)
        reply = cached or provider.complete(P.SHORTEN_SYSTEM, title, max_tokens=2000)
    except LLMError as exc:
        log.warning("Shortening the title failed (%s); the title goes to review as it is", exc)
        return title
    short = reply.text.strip().splitlines()[0].strip().strip("\"'“”") if reply.text.strip() else ""
    if not short or not title_fits(short):
        return title
    if cached is None:
        store_reply(session, P.SHORTEN_VERSION, P.SHORTEN_SYSTEM, title, reply)
        session.commit()
    usage["shortened_from"] = title
    return short


def chunk_notes(session: Session, settings: Settings, text: str) -> tuple[str | None, int, int]:
    """Notes on each part of a long transcript (decided 2026-12-05: a model never gets a whole
    long recording in one go). A transcript that fits in one part is sent as it is: (None, 0, 0).
    Returns the notes, and the tokens in and out of the parts that were not cached."""
    chunks = P.split_chunks(text)
    if len(chunks) < 2:
        return None, 0, 0
    provider = get_provider(settings)
    start_counting(session)
    tokens_in = tokens_out = 0
    notes: list[str] = []
    try:
        for i, chunk in enumerate(chunks, 1):
            report(f"Reading part {i} of {len(chunks)}", 0.1 + 0.2 * i / len(chunks))
            user = P.notes_prompt(chunk, i, len(chunks))
            reply = cached_reply(session, provider, P.NOTES_VERSION, P.NOTES_SYSTEM, user)
            if reply is None:
                reply = provider.complete(P.NOTES_SYSTEM, user, max_tokens=MAX_ANSWER_TOKENS)
                store_reply(session, P.NOTES_VERSION, P.NOTES_SYSTEM, user, reply)
                session.commit()
                tokens_in += reply.input_tokens or 0
                tokens_out += reply.output_tokens or 0
            notes.append(f"Part {i} of {len(chunks)}:\n{reply.text.strip()}")
    finally:
        count_billed(session, provider)
    return "\n\n".join(notes), tokens_in, tokens_out


def ask(
    session: Session,
    settings: Settings,
    system: str,
    user: str,
    *,
    facts: dict[str, str] | None = None,
) -> tuple[Content, dict[str, Any]]:
    """Cached answer, else the model's; one more try when its answer cannot be used."""
    provider = get_provider(settings)
    glossary = G.load(settings.sanskrit_glossary_path)
    broad = broad_set(settings.content_broad_themes)
    check_facts = {
        k: v for k, v in (facts or {}).items() if k in ("place", "year", "place_aliases")
    }
    if check_facts.get("place"):
        check_facts["place"] = check_facts["place"].split(",")[0].strip()
    usage: dict[str, Any] = {"model": provider.model, "cached": False}
    last_problem = ""
    start_counting(session)
    try:
        for attempt in (1, 2):
            reply = cached_reply(session, provider, P.PROMPT_VERSION, system, user)
            if reply is not None:
                usage["cached"] = True
            else:
                reply = provider.complete(system, user, max_tokens=MAX_ANSWER_TOKENS)
            try:
                data = fix_content(P.parse_reply(reply.text), glossary)
                if data.get("title") and not title_fits(data["title"]):
                    # Too long for a filename: the model shortens it, no review for that
                    data["title"] = shorten_title(session, provider, str(data["title"]), usage)
                content = check(data, broad, check_facts)
            except ValueError as exc:
                last_problem = str(exc)
                log.warning("Content answer %s not usable: %s", attempt, exc)
                continue
            if not usable(content):
                last_problem = "; ".join(content.problems) or "empty answer"
                continue
            if not usage["cached"]:
                store_reply(session, P.PROMPT_VERSION, system, user, reply)
                session.commit()
            usage.update(input_tokens=reply.input_tokens, output_tokens=reply.output_tokens)
            usage["cost_usd"] = cost_usd(settings, usage)
            return content, usage
    finally:
        count_billed(session, provider)
    raise LLMError(f"The model's answer could not be used: {last_problem}")


# --------------------------------------------------------------------- Baserow
def content_values(content: Content, settings: Settings) -> dict[str, Any]:
    return {
        "themes": ", ".join(content.topics),
        "media_description": youtube_description(
            content.description, settings.content_footer_path, None, settings.content_footer
        ),
        "youtube_desc": True,
        "notes": f"Content discoverer: themes {', '.join(content.topics)}; title {content.title}",
    }


def write_content(
    record: m.MediaFile,
    values: dict[str, Any],
    settings: Settings,
    *,
    dry_run: bool,
    live: bool = False,
    overwrite: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Fill the media row's themes, description and youtube_desc. Everything follows the "Baserow
    writes" switch (decided 2026-11-25), approvals included; `live` forces a write. Only
    empty fields are filled; a field in `overwrite` was chosen by a person."""
    from sqlalchemy.orm import object_session

    from mam.helpers.baserow import BaserowClient
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    # The Baserow write log is written through its own session: release the caller's pending
    # changes first, or SQLite answers "database is locked" (seen on a file page Save, 2026-11-29).
    caller = object_session(record)
    if caller is not None:
        caller.commit()
    row_id = record.baserow_row_id
    if not row_id:
        return {
            "action": "none",
            "row_id": None,
            "dry_run": True,
            "conflicts": {},
            "note": "The file has no Baserow row yet (the Renamer writes it first).",
        }
    with BaserowClient(settings) as client:
        apply = (baserow_writes_enabled() or live) and not dry_run
        result = client.update_row(
            client.media_table,
            row_id,
            values,
            tool=TOOL,
            media_file_id=record.id,
            dry_run=not apply,
            overwrite=overwrite,
        )
    return {
        "action": "update",
        "row_id": result.row_id,
        "dry_run": result.dry_run,
        "conflicts": {k: list(v) for k, v in (result.conflicts or {}).items() if k != "notes"},
    }


def existing_conflicts(
    record: m.MediaFile, values: dict[str, Any], settings: Settings
) -> dict[str, list[Any]]:
    """The media row's own themes and description where they differ from the new ones, so a
    review can show them before anything is written. Reads only."""
    from mam.helpers.baserow import BaserowClient
    from mam.helpers.baserow.merge import merge_update

    if not record.baserow_row_id:
        return {}
    with BaserowClient(settings) as client:
        row = client.get_row(client.media_table, record.baserow_row_id)
    compared = {k: values[k] for k in ("themes", "media_description")}
    merged = merge_update(row, compared, multi_select_fields=set(), tool=TOOL)
    return {k: list(v) for k, v in merged.conflicts.items()}


FIELD_LABELS = {"themes": "themes", "media_description": "description"}


def kept_by_baserow(baserow: dict[str, Any]) -> list[str]:
    """'themes' and 'description' where the row's own value stayed."""
    conflicts = baserow.get("conflicts") or {}
    return [label for key, label in FIELD_LABELS.items() if key in conflicts]


def baserow_summary(baserow: dict[str, Any] | None) -> str:
    if not baserow or baserow.get("action") == "none":
        return "Baserow: no row yet, the results are kept with the file"
    if baserow.get("dry_run"):
        return "Baserow: themes and description logged only (Baserow writes are off)"
    kept = kept_by_baserow(baserow)
    row = baserow["row_id"]
    if not kept:
        return f"Baserow: themes and description written (row {row})"
    own = f"keeps its own {' and '.join(kept)} (not replaced)"
    written = [label for label in FIELD_LABELS.values() if label not in kept]
    if written:
        return f"Baserow: {written[0]} written (row {row}); it {own}"
    return f"Baserow: row {row} {own}"


# --------------------------------------------------------------------- the job
def review_count(session: Session) -> int:
    return (
        session.scalar(select(func.count()).select_from(m.Review).where(m.Review.tool == TOOL)) or 0
    )


def run_content_discoverer(ctx: JobContext) -> ToolOutcome:
    record, settings, session = ctx.media_file, ctx.settings, ctx.session
    if record is None:
        raise MamError("The content discoverer needs a file")
    skip = not_a_class(record)
    if skip:
        return ToolOutcome("skipped", skip.replace("class discoverer", "content discoverer"), {})
    started = time.monotonic()
    transcript = load_transcript(session, record.sha256) if record.sha256 else None
    if transcript is None or not transcript.segments:
        raise MamError("Run the Class discoverer first: there is no transcript to read")
    cd = (record.meta or {}).get("class_discoverer") or {}
    report("Reading the transcript", 0.05)
    session.commit()  # vedabase.io caches pages through its own session: no lock may be held

    ref = filename_verse(record)
    if ref is None and (cd.get("found") or {}).get("confirmed"):
        ref = VerseRef.from_what(cd["found"]["what"])
    verse = verse_context(VedabaseClient(settings), ref)
    proposal = (record.meta or {}).get("proposal") or {}
    what = current_what(record)
    category = proposal.get("category")
    text = P.plain_transcript(marked_transcript(transcript, settings), cd.get("class_start"))
    facts = recording_facts(record, ref)
    glossary = G.load(settings.sanskrit_glossary_path)
    broad_list = [w.strip() for w in settings.content_broad_themes.split(",") if w.strip()]
    ctx.session.commit()
    notes, notes_in, notes_out = chunk_notes(session, settings, text)
    user = P.build_user_prompt(
        transcript_text=text,
        notes=notes,
        verse=verse,
        category=category,
        what=what,
        languages=cd.get("languages") or [],
        facts=facts,
        broad=broad_list,
        terms=terms_in(text, glossary),
    )
    ctx.session.commit()  # the model takes a while; do not hold the database
    report("Asking the model", 0.3)
    content, usage = ask(session, settings, P.SYSTEM, user, facts=facts)
    if notes_in or notes_out:  # the parts read first were billed too
        usage["input_tokens"] = (usage.get("input_tokens") or 0) + notes_in
        usage["output_tokens"] = (usage.get("output_tokens") or 0) + notes_out
        usage["parts"] = len(P.split_chunks(text))
        usage["cost_usd"] = round(
            (usage.get("cost_usd") or 0)
            + (cost_usd(settings, {"input_tokens": notes_in, "output_tokens": notes_out}) or 0),
            4,
        )
    report("Checking the answer", 0.9)

    new_what, name_note = plan_name(what, category, content.title_words, ref)
    values = content_values(content, settings)
    data: dict[str, Any] = {
        "topics": content.topics,
        "title": content.title,
        "title_words": content.title_words,
        "description": content.description,
        "verse": ref.what if ref else None,
        "verse_url": f"{settings.vedabase_url.rstrip('/')}{ref.path}" if ref else None,
        "footer": values["media_description"][len(content.description) :].strip(),
        "new_what": new_what,
        "name_note": name_note,
        "problems": content.problems,
        "dropped_topics": content.dropped,
        "usage": usage,
        "took_s": round(time.monotonic() - started, 1),
        "prompt_version": P.PROMPT_VERSION,
    }
    cost = ""
    if usage.get("input_tokens"):
        cost = f" ({usage['input_tokens']:,} tokens in, {usage.get('output_tokens') or 0:,} out" + (
            ", from the cache)"
            if usage["cached"]
            else (
                f", about ${usage['cost_usd']:.3f})" if usage.get("cost_usd") is not None else ")"
            )
        )
    summary = f"Themes: {', '.join(content.topics)}. Title: {content.title}. {name_note}{cost}"
    if content.dropped:
        summary += f" Left out: {'; '.join(content.dropped)}."
    if ctx.dry_run:
        data["baserow"] = {"action": "none", "dry_run": True}
        return ToolOutcome("info", f"Would: {summary}", data)

    reasons: list[str] = []
    n_reviews = review_count(session)
    if n_reviews < settings.content_review_first:
        reasons.append(
            f"Trial: the first {settings.content_review_first} results are checked by a person "
            f"before the content discoverer works on its own ({n_reviews + 1} of "
            f"{settings.content_review_first})."
        )
    quality = cd.get("quality") or {}
    if quality.get("unreliable"):
        reasons.append("The transcript looks unreliable (many repeated or invented lines).")
    if content.problems:
        reasons.extend(content.problems)
    spot = False
    meta = dict(record.meta or {})
    meta["content_discoverer"] = {**data, "run_at": datetime.now(UTC).isoformat()}
    record.meta = meta
    if reasons:
        # Nothing is written yet: read the row, so the review can show what is there already.
        conflicts = existing_conflicts(record, values, settings)
        data["baserow"] = {"action": "none", "dry_run": True, "conflicts": conflicts}
        _open_review(session, record, data, "\n".join(reasons), spot)
        return ToolOutcome("review", f"{summary} (needs a review)", data)

    # Sure: write the themes and description; a different value already in Baserow is a conflict.
    replace = (
        frozenset({"themes", "media_description"})
        if settings.content_overwrite_baserow
        else frozenset()
    )
    baserow = write_content(record, values, settings, dry_run=False, overwrite=replace)
    data["baserow"] = baserow
    if baserow["conflicts"]:
        shown = ", ".join(baserow["conflicts"])
        _open_review(
            session,
            record,
            data,
            f"Baserow already has a different value for: {shown}. Nothing was overwritten.",
            False,
        )
        return ToolOutcome("review", f"{summary} Existing {shown} differ (needs a review)", data)
    # With "Overwrite existing Baserow values" the Renamer also runs when the filename stays, so
    # the row's title, category and the other name fields are replaced too.
    rename_what = new_what or (what if settings.content_overwrite_baserow else None)
    if rename_what:
        data["renamer_queued"] = queue_name(
            session, record, rename_what, ref, content.title, settings
        )
    data["kirtan_rows"] = update_kirtan_rows(session, record, ref, settings)
    return ToolOutcome("done", f"{summary} {baserow_summary(baserow)}.", data)


def update_kirtan_rows(
    session: Session, record: m.MediaFile, ref: VerseRef | None, settings: Settings
) -> list[int]:
    """The kirtan split off this class says which class it was sung before (`Jaya-radha-madhava -
    Class on BG 2.51`). When the split ran the verse was often unknown, so the kirtan only has the
    mantra: once the verse is known its title (and Baserow row) is completed (decided 2026-11-30).
    A title a person changed (anything but the mantra alone) is left alone."""
    from mam.tools.renamer.titles import SEPARATOR, is_dated_title, kirtan_title

    if ref is None:
        return []
    owners = {record.id, record.parent_id} - {None}
    kirtans = session.scalars(
        select(m.MediaFile).where(
            m.MediaFile.parent_id.in_(owners), m.MediaFile.derivation == "kirtan"
        )
    ).all()
    done: list[int] = []
    for kirtan in kirtans:
        old = (kirtan.title or "").strip()
        if not old:
            continue
        mantra, separator, rest = old.partition(SEPARATOR)
        if separator:
            # `Mantra - Janmastami 2015, Ljubljana` or `Mantra - 2015-09-05 Ljubljana` (made
            # before the verse was known) is completed; a title that says more is a person's
            place, _, cc = (kirtan.location or "").rpartition("-")
            if rest != (kirtan.meta or {}).get("title_tail") and not is_dated_title(
                old, mantra, kirtan.rec_date, place or cc, cc if place else None
            ):
                continue
        new = kirtan_title(mantra, ref.what, rest)
        if new == old:
            continue
        kirtan.title = new
        if kirtan.baserow_row_id:
            _write_title(kirtan, new, old, settings)
        done.append(kirtan.id)
    return done


def _write_title(kirtan: m.MediaFile, title: str, old: str, settings: Settings) -> None:
    """Baserow `title` of the kirtan row; follows the Baserow writes switch. The old title is
    the mantra alone, which this tool wrote, so it may be replaced."""
    from sqlalchemy.orm import object_session

    from mam.helpers.baserow import BaserowClient
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    caller = object_session(kirtan)
    if caller is not None:
        caller.commit()
    with BaserowClient(settings) as client:
        client.update_row(
            client.media_table,
            kirtan.baserow_row_id,
            {"title": title},
            tool=TOOL,
            media_file_id=kirtan.id,
            dry_run=not baserow_writes_enabled(),
            overwrite=frozenset({"title"}),
        )


def queue_name(
    session: Session,
    record: m.MediaFile,
    new_what: str,
    ref: VerseRef | None,
    title: str,
    settings: Settings | None = None,
) -> list[int]:
    from mam.manager.queue import enqueue

    if not record.original_path:
        return []
    # keep_status: adding the title must not turn "Content discoverer Done" into "Renamer Done".
    params = {"evidence": evidence_for(new_what, ref, title), "keep_status": True}
    if settings is not None and settings.content_overwrite_baserow:
        # "Overwrite existing Baserow values" also covers the name fields the Renamer writes
        # (title, category, tag, date, place, country; decided 2026-11-30).
        params["overwrite_baserow"] = True
    enqueue(session, "renamer", [record.id], dry_run=False, params=params)
    return [record.id]


def _open_review(
    session: Session, record: m.MediaFile, data: dict[str, Any], reason: str, spot_check: bool
) -> None:
    for old in session.scalars(
        select(m.Review).where(
            m.Review.media_file_id == record.id,
            m.Review.tool == TOOL,
            m.Review.outcome == "pending",
        )
    ):
        old.outcome = "superseded"
        old.decided_at = datetime.now(UTC)
    session.add(
        m.Review(
            media_file_id=record.id,
            tool=TOOL,
            reason=reason,
            proposal={
                k: data.get(k)
                for k in (
                    "topics",
                    "title",
                    "title_words",
                    "description",
                    "verse",
                    "verse_url",
                    "footer",
                    "new_what",
                    "name_note",
                    "problems",
                )
            }
            | {"conflicts": (data.get("baserow") or {}).get("conflicts") or {}},
            features={"usage": data.get("usage")},
            spot_check=spot_check,
        )
    )


# ------------------------------------------------------------------- file page
def stored_results(record: m.MediaFile) -> dict[str, Any] | None:
    """What the file details page shows: the approved values, else what the run wrote."""
    cd = (record.meta or {}).get("content_discoverer")
    if not cd:
        return None
    shown = {k: cd.get(k) for k in ("topics", "title", "description", "footer")}
    approved = cd.get("approved") or {}
    shown.update({k: v for k, v in approved.items() if v is not None})
    shown.setdefault("not_replaced", [])
    return shown


def save_content_edit(
    record: m.MediaFile, topics: str, description: str, operator: str, write: bool = True
) -> str | None:
    """A person's edit of the themes or description on the file details page: stored with the
    results and written to the media row live (a person's decision, like an approval). Returns
    a short message, or None when nothing changed or there are no results. With `write` false
    (the form's "Do not create row") only the stored results change."""
    from mam.config import get_settings
    from mam.helpers.local_db.app_settings import tuned

    shown = stored_results(record)
    if not shown:
        return None
    new_topics = [t.strip() for t in topics.replace("\n", ",").split(",") if t.strip()]
    body = description.strip()
    old_topics = list(shown.get("topics") or [])
    old_body = (shown.get("description") or "").strip()
    changed = {
        "themes": new_topics != old_topics and bool(new_topics),
        "media_description": body != old_body and bool(body),
    }
    if not any(changed.values()):
        return None
    settings = tuned(get_settings())
    meta = dict(record.meta or {})
    cd = dict(meta.get("content_discoverer") or {})
    approved = dict(cd.get("approved") or {})
    approved.update({"topics": new_topics or old_topics, "title": shown.get("title")})
    approved["description"] = body or old_body
    approved["not_replaced"] = []
    cd["approved"] = approved
    meta["content_discoverer"] = cd
    record.meta = meta
    values = {
        "themes": ", ".join(approved["topics"]),
        "media_description": youtube_description(
            approved["description"],
            settings.content_footer_path,
            None,
            settings.content_footer,
        ),
        "youtube_desc": True,
        "notes": f"Content discoverer: edited by {operator}",
    }
    if not write:
        return "Themes and description saved with the file, Baserow not changed"
    baserow = write_content(
        record,
        values,
        settings,
        dry_run=False,
        live=False,
        overwrite=frozenset(k for k, v in changed.items() if v),
    )
    return f"Themes and description: {baserow_summary(baserow)}"


# -------------------------------------------------------------------- reviews
def decide_review(
    session: Session,
    review: m.Review,
    *,
    topics: str,
    title: str,
    description: str,
    use_new: set[str],
    operator: str,
    note: str | None,
) -> str:
    """Approve the proposal, with the person's own edits. Approving always writes to Baserow;
    a conflicting existing value is replaced only when the person chose the new one."""
    from mam.config import get_settings
    from mam.helpers.local_db.app_settings import tuned

    settings = tuned(get_settings())
    record = session.get(m.MediaFile, review.media_file_id)
    proposal = review.proposal
    problems: list[str] = []
    from mam.tools.content_discoverer.validate import check_title, check_topics

    new_topics = check_topics([t for t in topics.split(",")], problems)
    new_title, words = check_title(title, problems)
    body = description.replace("\r\n", "\n").strip()  # a browser form sends CRLF
    if not new_topics or not words or not body:
        raise MamError("Topics, title and description cannot be empty. " + " ".join(problems))
    content = Content(new_topics, new_title, words, body)
    edited = (
        new_topics != proposal["topics"]
        or new_title != proposal["title"]
        or body != proposal["description"]
    )
    overwrite = frozenset(
        {"themes": "themes", "description": "media_description"}[k] for k in use_new
    )
    values = content_values(content, settings)
    baserow = write_content(
        record,
        values,
        settings,
        dry_run=False,
        live=False,
        overwrite=overwrite,
    )
    meta = dict(record.meta or {})
    meta["content_discoverer"] = {
        **(meta.get("content_discoverer") or {}),
        "approved": {
            "topics": new_topics,
            "title": new_title,
            "description": body,
            "footer": values["media_description"][len(body) :].strip(),
            "not_replaced": kept_by_baserow(baserow),
        },
    }
    record.meta = meta
    ref = VerseRef.from_what(proposal.get("verse"))
    what = current_what(record)
    category = ((record.meta or {}).get("proposal") or {}).get("category")
    new_what, _ = plan_name(what, category, words, ref)
    rename_what = new_what or (what if settings.content_overwrite_baserow else None)
    queued = (
        queue_name(session, record, rename_what, ref, new_title, settings) if rename_what else []
    )
    update_kirtan_rows(session, record, ref, settings)
    review.outcome = "edited" if edited else "approved"
    review.final = {"topics": new_topics, "title": new_title, "new_what": new_what}
    review.operator, review.note, review.decided_at = operator, note, datetime.now(UTC)
    set_status(session, record, "Content discoverer Done", TOOL, f"approved by {operator}")
    suffix = " The Renamer is queued with the title." if queued else ""
    return f"Approved. {baserow_summary(baserow)}.{suffix}"


__all__ = ["run_content_discoverer", "decide_review"]
