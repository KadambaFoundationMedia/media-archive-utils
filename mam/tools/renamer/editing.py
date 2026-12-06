"""Edit a file's name and media-table fields in one place (file page and review page).

The editable **filename** and the media table fields share their values:
- editing the filename fills Date, Place, Country, Tag, Category (and Title while it still
  holds the suggested text) from it;
- editing Date, Place or Country rewrites that part of the filename.

Saving renames the processed copy, writes the media row when the Baserow writes switch is on and
records the values as *confirmed*, so later Renamer runs keep them and only fill gaps.
"""

from __future__ import annotations

import contextlib
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.config import get_settings
from mam.errors import MamError
from mam.helpers import master as masters
from mam.helpers.audio_optimizer.formats import real_suffix
from mam.helpers.file_organizer import FileOrganizer
from mam.helpers.local_db import models as m
from mam.helpers.local_db.repo import set_status
from mam.tools.renamer.knowledge import (
    PLACEMENT_MAX_AGE_S,
    Place,
    Reference,
    get_reference,
    norm_key,
)
from mam.tools.renamer.naming import build_name, format_where, problems
from mam.tools.renamer.parse import parser_from_settings
from mam.tools.renamer.tags import apply_tags
from mam.tools.renamer.titles import build_title, is_stem_title, title_from_what

log = logging.getLogger(__name__)

FIELDS = (
    "filename",
    "when",
    "title",
    "category",
    "tag",
    "place",
    "cc",
    "baserow_row_id",
    "notes",
)


def _clean(value: Any) -> str:
    return str(value or "").strip()


def exact_place(text: str | None, ref: Reference) -> Place | None:
    """The Baserow place option with exactly this name (case and separators aside).

    In the edit form the typed place is taken literally: no spelling aliases and no
    'ISKCON-' shortcuts, so a new place such as 'Amsterdam' is never swapped for
    'ISKCON-Amsterdam'. (The automatic Renamer does use aliases.)
    """
    if not text:
        return None
    key = norm_key(text)
    for name in ref.place_options:
        if norm_key(name) == key:
            known = ref.places.get(key)
            if known and norm_key(known.name) == key:
                return known
            return Place(name, None, None)  # an option without travel-schedule country yet
    return None


def place_suggestion(text: str, ref: Reference) -> str | None:
    """A known place the typed text may mean (alias, short name or close spelling)."""
    import difflib

    known = ref.find_place(text)
    if known and norm_key(known.name) != norm_key(text):
        return known.name
    close = difflib.get_close_matches(norm_key(text), list(ref.places), n=1, cutoff=0.8)
    return ref.places[close[0]].name if close else None


def parse_filename(name: str, ref: Reference) -> dict[str, Any]:
    """Values a filename stands for: date, WHAT, place, country, tag, category, title."""
    stem = Path(name).stem
    parsed = parser_from_settings(ref).parse(stem)
    when = "YYYY-MM-DD"
    if parsed.dates and parsed.dates[0].readings:
        when = parsed.dates[0].readings[0].value.text()
    what_parts = ([parsed.verse.code] if parsed.verse else []) + parsed.what_words
    what = "-".join(what_parts) or None
    raw_place = parsed.where_raw or (parsed.places[0].display if parsed.places else "")
    place = exact_place(raw_place, ref)
    match = ref.matcher.match(what)
    title = build_title(parsed.verse.readable if parsed.verse else None, parsed.what_words)
    return {
        "when": when,
        "what": what,
        "place": place.name if place else raw_place,
        "cc": parsed.ccs[0][0] if parsed.ccs else (place.cc if place else ""),
        "tag": parsed.verse.tag if parsed.verse and parsed.verse.numbers else "",
        "category": match.category.name if match else "",
        "title": title,
    }


def record_ext(record: m.MediaFile) -> str:
    """The extension the recording's filename must keep: that of the file it is now. A WAV with
    an MP3 made from it (Convert to MP3) is the MP3, so the form must accept `.mp3`."""
    if (masters.master_info(record) or {}).get("generated"):
        return "mp3"
    return real_suffix(Path(record.original_path)).lstrip(".")


def compose_filename(values: dict[str, Any], ext: str, ref: Reference) -> str:
    """Filename from Date, the WHAT in the current filename, Place and Country."""
    current = parse_filename(_clean(values.get("filename")) or f"x.{ext}", ref)
    place_text = _clean(values.get("place"))
    place = exact_place(place_text, ref)
    where = format_where(
        place.display if place else (place_text or None), _clean(values.get("cc")) or None
    )
    return build_name(_clean(values.get("when")) or "YYYY-MM-DD", current["what"], where, ext)


def sync(values: dict[str, Any], changed: str, ext: str) -> dict[str, Any]:
    """Keep the filename and the table fields in step after one field changed."""
    ref = get_reference()
    out = {k: _clean(values.get(k)) for k in FIELDS}
    out["languages"] = list(values.get("languages") or [])
    out["auto_title"] = _clean(values.get("auto_title"))
    if changed == "filename":
        derived = parse_filename(out["filename"], ref)
        current = exact_place(out["place"], ref)
        if current and norm_key(current.display) == norm_key(derived["place"] or ""):
            derived["place"] = current.name  # 'Ljubljana' in the filename is the chosen place
        for key in ("when", "place", "cc", "tag", "category"):
            out[key] = derived[key] or ("" if key != "category" else out["category"])
        if not out["title"] or out["title"] == out["auto_title"]:
            out["title"] = derived["title"]  # only while the title is still the suggestion
        out["auto_title"] = derived["title"]
    elif changed in ("when", "place", "cc"):
        if changed == "place":
            place = exact_place(out["place"], ref)
            if place and place.cc:
                out["cc"] = place.cc  # a known place brings its country
        out["filename"] = compose_filename(out, ext, ref)
    return out | check(out, ext, ref)


def check(values: dict[str, Any], ext: str, ref: Reference | None = None) -> dict[str, Any]:
    """Problems that block saving, and hints about what will be written.

    The keys are `problems`, `hints`, `place_warning` and `country_warning` (not `notes`:
    that is a form field).
    """
    from mam.tools.renamer.tool import valid_when

    ref = ref or get_reference()
    issues, hints = [], []
    place_warning = ""
    name = _clean(values.get("filename"))
    if not name:
        issues.append("filename is empty")
    else:
        issues += [f"filename {p}" for p in problems(name)]
        if Path(name).suffix.lower().lstrip(".") != ext:
            issues.append(f"the extension must stay .{ext}")
    if not valid_when(_clean(values.get("when")) or "YYYY-MM-DD"):
        issues.append("date must be YYYY-MM-DD (YYYY, MM and DD may be placeholders)")
    place = _clean(values.get("place"))
    if place and not exact_place(place, ref):
        suggestion = place_suggestion(place, ref)
        place_warning = (
            f"'{place}' is not a place in Baserow, so place_location stays empty. Choose a place "
            "from the list, or add it as an option in Baserow (media table, place_location) and "
            "save again." + (f" Did you mean {suggestion}?" if suggestion else "")
        )
    country_warning = ""
    known = exact_place(place, ref) if place else None
    cc = _clean(values.get("cc")).lower()
    if known and known.cc and cc and cc != known.cc:
        country_warning = (
            f"Baserow place_country has {known.name} in {known.country}. The media row gets "
            f"'{cc}', but place_country is not changed; correct it in Baserow if it is wrong."
        )
    category = _clean(values.get("category"))
    if category and category not in ref.category_options:
        issues.append(f"'{category}' is not a Baserow category")
    return {
        "problems": issues,
        "hints": hints,
        "place_warning": place_warning,
        "country_warning": country_warning,
    }


def remember_place_country(
    place: Place | None, cc: str | None, ref: Reference, write: bool = True
) -> dict[str, Any]:
    """Add a place and its country to the Baserow place_country table (a person's save).

    No row yet: create it. A row without a country: fill it in. A row with another country
    is never changed (the warning at the Country field said so). General places
    (the place_country no_country checkbox, e.g. Zoom-livestream) keep an empty country on purpose.
    """
    from mam.helpers.baserow import BaserowClient

    if not place or not cc or place.name not in ref.place_options:
        return {"action": "none"}
    key = norm_key(place.name)
    if key in {norm_key(p) for p in ref.aliases.get("no_country") or []}:
        return {"action": "none", "reason": "general place"}
    country = ref.country_option(cc)
    if not country:
        return {"action": "none", "reason": f"'{cc}' is not a Baserow country"}
    row = ref.place_rows.get(key)
    if row and row.get("cc"):
        return {"action": "none" if row["cc"] == cc else "kept", "row_id": row["id"]}
    values = {"place_location": place.name, "country": country, "ccTLD": cc}
    if not write:
        return {"action": "none", "reason": "Baserow writes are off", **values}
    try:
        with BaserowClient() as client:
            table = client.place_country_table
            if row:
                result = client.update_row(
                    table, row["id"], values, tool="manual-edit", dry_run=False
                )
            else:
                result = client.create_row(table, values, tool="manual-edit", dry_run=False)
    except Exception as exc:  # the save itself is done; report, never fail it
        log.warning("place_country not updated for %s: %s", place.name, exc)
        return {"action": "failed", "error": str(exc)}
    with contextlib.suppress(Exception):
        get_reference(refresh=True)  # the new country is known at once
    return {"action": "update" if row else "create", "row_id": result.row_id, **values}


def _with_new_evidence(
    confirmed: dict[str, Any] | None, proposal: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The confirmed values, but where they have no WHAT and a later run found one (another
    tool's evidence), the later WHAT, filename, category, tag and title: otherwise approving a
    review would rename the file back to the older name (seen on 2008-01-04-2, 2026-11-29)."""
    if not confirmed or not proposal:
        return confirmed or proposal
    if confirmed.get("what") or not proposal.get("what"):
        return confirmed
    merged = dict(confirmed)
    for key in ("what", "category", "verse_tag", "title", "languages"):
        if proposal.get(key):
            merged[key] = proposal[key]
    name = proposal.get("new_name")
    if name:
        merged["final_name"] = merged["new_name"] = name
    return merged


def initial_values(record: m.MediaFile) -> dict[str, Any]:
    """Form values: the confirmed values, else the last Renamer proposal, else the filename."""
    meta = record.meta or {}
    source = _with_new_evidence(meta.get("confirmed"), meta.get("proposal"))
    ref = get_reference()
    if not source and record.original_path:
        from mam.tools.renamer.tool import resolver

        source = resolver().propose(Path(record.original_path)).to_dict()  # read-only
    source = source or {}
    filename = (
        source.get("final_name")
        or source.get("new_name")
        or record.current_name
        or Path(record.original_path or "").name
    )
    ext = record_ext(record)
    if ext and Path(filename).suffix.lower().lstrip(".") != ext:
        # an MP3 made from a WAV inherits the WAV's saved name; the file is the MP3
        filename = str(Path(filename).with_suffix(f".{ext}"))
    derived = parse_filename(filename, ref)
    title = source.get("title") or derived["title"]
    if source.get("what") and is_stem_title(title, record.original_path):
        title = title_from_what(source["what"]) or title  # the file stem is no title
    # A title the Renamer suggested may follow the filename; a title someone saved may not.
    auto_title = derived["title"] if meta.get("confirmed") else title
    return {
        "filename": filename,
        "when": source.get("when") or derived["when"],
        "title": title,
        "auto_title": auto_title,
        "category": source.get("category") or derived["category"] or "",
        "tag": source.get("verse_tag") or derived["tag"] or "",
        "place": source.get("place_name") or source.get("place") or derived["place"] or "",
        "cc": source.get("cc") or derived["cc"] or "",
        "languages": source.get("languages") or ["English"],
        "baserow_row_id": source.get("baserow_row_id") or record.baserow_row_id or "",
        "notes": source.get("notes_text") or "",
    }


def _media_row(ref: Reference, row_id: str):
    """The media row with this id from the reference data, or None."""
    if not row_id.isdigit():
        return None
    for rows in ref.media_by_date.values():
        for row in rows:
            if row.id == int(row_id):
                return row
    return None


SKIP_ROW = "skip"  # value of the "Do not create row" choice on the edit form


def save(
    session: Session,
    record: m.MediaFile,
    values: dict[str, Any],
    operator: str,
    review: m.Review | None = None,
) -> dict[str, Any]:
    """Rename the copy, write the media row (if the switch is on), and confirm the values."""
    from mam.tools.renamer.tool import (
        _apply_display,
        _learn_alias,
        reserve_name,
        source_path,
        write_baserow,
    )

    twin = (record.meta or {}).get("master_of")
    if twin:
        raise MamError(
            f"This WAV is the master of file {twin} and follows its name: change the MP3 instead"
        )
    ref = get_reference(max_age=PLACEMENT_MAX_AGE_S)
    if _clean(values.get("place")) and not exact_place(_clean(values.get("place")), ref):
        with contextlib.suppress(Exception):  # an option just added in Baserow counts at once
            ref = get_reference(refresh=True)
    ext = record_ext(record)
    result = check(values, ext, ref)
    if result["problems"]:
        raise MamError("; ".join(result["problems"]))
    settings = get_settings()
    parsed = parse_filename(_clean(values["filename"]), ref)
    category = _clean(values.get("category")) or parsed["category"] or None
    place_text = _clean(values.get("place")) or None
    place = exact_place(place_text, ref)
    cc = _clean(values.get("cc")).lower() or None
    old = dict((record.meta or {}).get("proposal") or {})

    session.commit()  # release before helpers write through their own sessions
    organizer = FileOrganizer(ref.matcher, settings)
    origin = Path(record.original_path) if record.original_path else None
    folder, _ = organizer.target_folder(parsed["what"], category, origin)
    name, _ = reserve_name(record.id, folder, _clean(values["filename"]))
    placed = organizer.organize(
        source_path(record),
        name,
        parsed["what"],
        tool="manual-edit",
        dry_run=False,
        media_file_id=record.id,
        category=category,
        origin=origin,
    )
    masters.follow_rename(session, record, placed.dst, tool="manual-edit", settings=settings)
    session.commit()  # the master's rename wrote here; tags and Baserow use other sessions
    row_id = _clean(values.get("baserow_row_id"))
    title, tag = _clean(values.get("title")), _clean(values.get("tag"))
    row = _media_row(ref, row_id)
    if row:
        # A row the person picked keeps its own title and tag unless they typed another title:
        # the suggestion in the form is only the Renamer's guess from the filename.
        guesses = {_clean(values.get("auto_title")), _clean(old.get("title"))} - {""}
        if row.title and row.title.strip() and (not title or title in guesses):
            title = row.title.strip()
        if row.tag and row.tag.strip() and not tag:
            tag = row.tag.strip()
    # follow_rename wrote through this session; write_baserow and apply_tags write through their
    # own connections, and SQLite would make them wait 30 s for this one, then "database is locked"
    session.commit()
    skip_row = row_id == SKIP_ROW  # "Do not create row": the file is renamed, Baserow untouched
    data = {
        **old,
        "original_path": record.original_path,
        "ext": ext,
        "when": _clean(values.get("when")) or "YYYY-MM-DD",
        "what": parsed["what"],
        "place": place.display if place else place_text,
        "place_name": place.name if place else None,
        "cc": cc,
        "where": format_where(place.display if place else place_text, cc),
        "category": category,
        "verse_tag": tag or None,
        "title": title or parsed["title"] or Path(name).stem,
        "languages": list(values.get("languages") or ["English"]),
        "notes_text": _clean(values.get("notes")) or None,
        "notes_by": operator,
        "baserow_row_id": int(row_id) if row_id.isdigit() else None,
        "new_name": name,
        "final_name": placed.dst.name,
        "target": str(placed.dst),
        "flags": [],
        "dry_run": False,
    }
    # Baserow is written only when the "Baserow writes" switch is on (decided 2026-11-25), and
    # not when the person chose not to create or change a row. A person's own values win then.
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    writes = baserow_writes_enabled()
    if skip_row:
        data["baserow"] = {"action": "skip", "row_id": None, "dry_run": True, "skipped": True}
    elif not data["what"] and not data["baserow_row_id"] and not record.baserow_row_id:
        # No row without a WHAT (decided 2026-11-30); a row the person links is still updated.
        data["baserow"] = {"action": "none", "dry_run": True, "held": True}
    else:
        data["baserow"] = write_baserow(
            record, data, placed.dst, settings, dry_run=False, live=writes
        )
    data["place_country"] = remember_place_country(place, cc, ref, write=writes)
    session.commit()
    tagged = apply_tags(
        placed.dst, data, ref, dry_run=False, media_file_id=record.id, tool="manual-edit"
    )
    data["tags"] = tagged["tags"]
    if tagged["warning"]:
        data["notes"] = [*(data.get("notes") or []), tagged["warning"]]

    now = datetime.now(UTC)
    meta = dict(record.meta or {})
    meta["proposal"] = data
    meta["confirmed"] = {**data, "by": operator, "at": now.isoformat()}
    meta["reserved"] = str(placed.dst)
    record.meta = meta
    _apply_display(record, data, placed.dst)
    if data["baserow"].get("row_id"):
        record.baserow_row_id = data["baserow"]["row_id"]

    pending = list(
        session.scalars(
            select(m.Review).where(
                m.Review.media_file_id == record.id,
                m.Review.outcome == "pending",
                m.Review.tool != "kirtan-splitter",  # the splitter's review is decided on its own
            )
        )
    )
    other_open = session.scalar(
        select(m.Review.id).where(
            m.Review.media_file_id == record.id,
            m.Review.outcome == "pending",
            m.Review.tool == "kirtan-splitter",
        )
    )
    if review is not None and review not in pending:
        pending.append(review)
    for r in pending:
        before = r.proposal or {}
        changed = any(
            str(before.get(k) or "") != str(data.get(k) or "")
            for k in ("when", "what", "place", "cc")
        )
        _learn_alias(session, before.get("place"), data.get("place"))
        r.outcome = "edited" if changed else "approved"
        r.final, r.operator, r.decided_at = data, operator, now
    if not other_open:
        set_status(session, record, "Renamer Done", "manual-edit", f"saved by {operator}")
    return data
