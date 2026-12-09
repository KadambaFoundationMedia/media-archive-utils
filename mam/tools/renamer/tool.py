"""Renamer job: propose, copy into processed-files, record evidence, flag or write Baserow."""

from __future__ import annotations

import logging
import re
import threading
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from mam.config import Settings, get_settings
from mam.errors import BaserowError, MamError
from mam.helpers import master as masters
from mam.helpers.file_organizer import FileOrganizer
from mam.helpers.file_organizer.organizer import DuplicateResult
from mam.helpers.local_db import models as m
from mam.helpers.local_db.app_settings import (
    baserow_writes_enabled,
    renamer_move_files,
    renamer_postfix,
    tuned,
)
from mam.helpers.local_db.db import session_scope
from mam.helpers.local_db.repo import set_status
from mam.helpers.progress import report
from mam.helpers.transcriber import follow_audio
from mam.manager.tools import JobContext, ToolOutcome
from mam.tools.renamer.dates import DateValue, set_min_year
from mam.tools.renamer.knowledge import (
    PLACEMENT_MAX_AGE_S,
    Reference,
    get_reference,
    norm_key,
)
from mam.tools.renamer.naming import build_name, format_where
from mam.tools.renamer.resolve import Proposal, Resolver
from mam.tools.renamer.tags import apply_tags
from mam.tools.renamer.titles import (
    differs_only_in_separator,
    is_dated_title,
    is_placeholder_title,
    is_stem_title,
    title_from_what,
)

log = logging.getLogger(__name__)
TOOL = "renamer"
ALIAS_ACTIVATION = 3  # a correction made this many times becomes a rule (SPEC.md section 10)


def resolver(settings: Settings | None = None) -> Resolver:
    settings = tuned(settings or get_settings())
    set_min_year(settings.min_year)
    return Resolver(
        get_reference(max_age=PLACEMENT_MAX_AGE_S),
        [p for _, p in settings.import_roots],
        settings.recorder_prefixes,
        settings.recorder_albums,
        settings.other_speakers,
        settings.noise_words,
        settings.renamer_flag_no_what,
    )


def source_path(record: m.MediaFile) -> Path:
    """The file to rename: the processed copy if there is one, otherwise the original."""
    if record.processed_path and Path(record.processed_path).exists():
        return Path(record.processed_path)
    return current_original(record)


def current_original(record: m.MediaFile) -> Path:
    """Where the original is now: its import path, or the postfix name after a copy marked it."""
    renamed = (record.meta or {}).get("original_now")
    if renamed and Path(renamed).exists():
        return Path(renamed)
    return Path(record.original_path)


def archive_path(path: Path, settings: Settings) -> str:
    resolved = path.resolve()
    for root in (settings.media_processed_files_path, settings.media_unprocessed_files_path):
        try:
            rel = resolved.relative_to(root.resolve()).as_posix()
        except ValueError:
            continue
        return "/" + (rel if root == settings.media_processed_files_path else f"{root.name}/{rel}")
    return str(path)


# ------------------------------------------------------------------ Baserow
def baserow_values(
    proposal: dict[str, Any],
    final_path: Path,
    kind: str,
    ref: Reference,
    settings: Settings,
    clear_unknown_place: bool = False,
    master: Path | None = None,
) -> dict[str, Any]:
    """Media row values. With `clear_unknown_place` (a person's save) a place that is not a
    place_location option clears the old place_location instead of leaving it as it was."""
    values: dict[str, Any] = {
        "title": proposal["title"],
        "tag": proposal.get("verse_tag"),
        "language": [lang for lang in proposal["languages"] if lang in ref.language_options],
        ("video_file_location" if kind == "video" else "audio_file_location"): archive_path(
            final_path, settings
        ),
        "notes": f"Renamer: {Path(proposal['original_path']).name} -> {final_path.name}",
    }
    if master is not None:  # the WAV master of this recording (same row, other column)
        values["audio_wav_location"] = archive_path(master, settings)
    note = (proposal.get("notes_text") or "").strip()
    if note:  # the person's own note, e.g. where and on what it was recorded
        by = proposal.get("notes_by")
        values["notes"] += f"\nNote{f' ({by})' if by else ''}: {note}"
    when = DateValue(*_date_parts(proposal["when"]))
    if when.is_full:
        values["date"] = when.text()
    if proposal.get("category") in ref.category_options:
        values["category"] = proposal["category"]
    if proposal.get("place_name") in ref.place_options:
        values["place_location"] = proposal["place_name"]
    country = ref.country_option(proposal.get("cc"))
    if country:
        values["country"] = country
    values = {k: v for k, v in values.items() if v not in (None, "", [])}
    if clear_unknown_place and proposal.get("place") and "place_location" not in values:
        values["place_location"] = None  # e.g. was ISKCON-Amsterdam, now the new place Amsterdam
    return values


def _date_parts(text: str) -> tuple[int | None, int | None, int | None]:
    parts = text.split("-")
    return tuple(int(p) if p.isdigit() else None for p in parts)  # type: ignore[return-value]


LOCATION_FIELDS = frozenset({"audio_file_location", "audio_wav_location", "video_file_location"})
PERSON_FIELDS = frozenset({"title", "date", "category", "tag", "place_location", "country"})


def write_baserow(
    record: m.MediaFile,
    proposal: dict[str, Any],
    final_path: Path,
    settings: Settings,
    dry_run: bool,
    live: bool = False,
    overwrite_person: bool = False,
    master: Path | None = None,
) -> dict[str, Any]:
    """Create or update the media row. Runs follow the "Baserow writes" switch; `live` (a
    person's save, only passed while the switch is on) makes their values win."""
    from mam.helpers.audio_quality import row_values
    from mam.helpers.baserow import BaserowClient

    ref = get_reference()
    values = baserow_values(
        proposal,
        final_path,
        record.kind,
        ref,
        settings,
        clear_unknown_place=live,
        master=master or masters.master_path(record),
    )
    with BaserowClient(settings) as client:
        # the audio quality, when the file was transcribed before its row was written
        measured = (getattr(record, "meta", None) or {}).get("audio_quality") or {}
        quality = row_values(client, measured.get("score"))
        values.update(quality)
        apply = (baserow_writes_enabled() or live) and not dry_run
        row_id = proposal.get("baserow_row_id") or record.baserow_row_id

        def update(rid):
            return client.update_row(
                client.media_table,
                rid,
                values,
                tool=TOOL,
                media_file_id=record.id,
                dry_run=not apply,
                # The file location always follows the file; a person's own save (live) also
                # replaces the other values they set. Tools only fill empty fields.
                overwrite=LOCATION_FIELDS
                | frozenset(quality)  # a measurement: the newest counts
                | (PERSON_FIELDS if live or overwrite_person else frozenset()),
                # A title that only says the type ("SB 3.6.6 class") is completed with the
                # content discoverer's title; a title that says more is a person's. The same words
                # with another separator (`SB 3.6.6 Title`) are only corrected.
                replaceable={
                    "title": lambda old: (
                        is_placeholder_title(old, proposal.get("original_path"), ref.matcher)
                        or differs_only_in_separator(old, values.get("title"))
                        or is_dated_title(
                            old,
                            proposal.get("category"),
                            proposal.get("when"),
                            proposal.get("place_name") or proposal.get("place"),
                            proposal.get("cc"),
                        )
                    )
                },
            )

        result = None
        if row_id:
            try:
                result = update(row_id)
            except BaserowError as exc:
                if "ERROR_ROW_DOES_NOT_EXIST" not in str(exc):
                    raise
                # The row was deleted in Baserow, but the remembered match came from the cached
                # media index (a reset keeps it): refresh it and create a new row instead.
                log.warning("Baserow row %s no longer exists; creating a new row", row_id)
                get_reference(refresh=True)
                proposal["baserow_row_id"] = None
                record.baserow_row_id = None
        if result is not None:
            action = "update"
        else:
            values.update(
                {
                    "status_media": "Not-started",
                    "status_thumb": "Not-started",
                    "status_transcript": "Not-started",
                    "imported_on": date.today().isoformat(),
                }
            )
            values = {k: v for k, v in values.items() if v is not None}  # nothing to clear
            result = client.create_row(
                client.media_table, values, tool=TOOL, media_file_id=record.id, dry_run=not apply
            )
            action = "create"
    return {
        "action": action,
        "row_id": result.row_id,
        "dry_run": result.dry_run,
        "conflicts": {k: list(v) for k, v in (result.conflicts or {}).items()},
    }


# ------------------------------------------------------------- unique names
_names_lock = threading.Lock()


def _with_suffix(name: str, suffix: str) -> str:
    stem, dot, ext = name.rpartition(".")
    return f"{stem}{suffix}.{ext}" if dot else f"{name}{suffix}"


def reserve_name(record_id: int, folder: Path, name: str) -> tuple[str, str | None]:
    """Give `name` to this recording, or the next free `-2`, `-3`, ... in `folder`.

    Names are taken by other recordings' processed copies and by their (dry-run) proposals,
    so two different recordings never get the same proposed name. The reservation is saved
    at once, so parallel jobs see it. Returns (name, original path of the recording that
    already had the name, if any).
    """
    with _names_lock, session_scope() as s:
        prefix = f"{folder}/"
        target = func.json_extract(m.MediaFile.meta, "$.reserved")
        rows = s.execute(
            select(m.MediaFile.original_path, m.MediaFile.processed_path, target).where(
                m.MediaFile.id != record_id,
                or_(m.MediaFile.processed_path.like(f"{prefix}%"), target.like(f"{prefix}%")),
            )
        ).all()
        taken: dict[str, str] = {}
        for original, processed, reserved in rows:
            for path in (processed, reserved):
                if path and Path(path).parent == folder:
                    taken.setdefault(Path(path).name.lower(), original)
        chosen, n = name, 2
        while chosen.lower() in taken:
            chosen = _with_suffix(name, f"-{n}")
            n += 1
        s.execute(
            update(m.MediaFile)
            .where(m.MediaFile.id == record_id)
            .values(
                meta=func.json_set(
                    func.coalesce(m.MediaFile.meta, "{}"), "$.reserved", str(folder / chosen)
                )
            )
        )
    return chosen, taken.get(name.lower()) if chosen != name else None


def latest_approval(session: Session, file_id: int) -> m.Review | None:
    """The reviewer's decision for this file, if its latest decided review approved a name."""
    review = session.scalar(
        select(m.Review)
        .where(
            m.Review.media_file_id == file_id,
            m.Review.tool == TOOL,
            m.Review.outcome.in_(("approved", "edited", "rejected", "excluded")),
        )
        .order_by(m.Review.decided_at.desc(), m.Review.id.desc())
    )
    return review if review is not None and review.outcome in ("approved", "edited") else None


def baserow_summary(baserow: dict | None, flagged: bool = False) -> str:
    """One line for the job result: what happened in Baserow."""
    if baserow and baserow.get("held"):
        return "Baserow: no row yet; it is written once the recording has a WHAT"
    if flagged or not baserow:
        return "Baserow: written when you approve the review"
    if baserow.get("skipped"):
        return "Baserow: no row created or changed (you chose not to)"
    what = "new row" if baserow.get("action") == "create" else "row update"
    if baserow.get("dry_run"):
        return f"Baserow: {what} logged only (Baserow writes are off)"
    row = baserow.get("row_id")
    return f"Baserow: {what} written (row {row})" if row else f"Baserow: {what} written"


# ------------------------------------------------------- confirmed values
MERGED_FIELDS = ("when", "what", "place", "place_name", "cc", "category", "verse_tag", "title")


def _empty(field: str, value: Any) -> bool:
    if value in (None, "", []):
        return True
    return field == "when" and value == "YYYY-MM-DD"


def apply_tool_evidence(proposal: Proposal, evidence: dict[str, Any], ref: Reference) -> None:
    """Values another tool discovered take precedence over the Renamer's own guesses."""
    from mam.tools.renamer.parse import find_verse

    for field_name, value in evidence.items():
        if field_name == "source" or value in (None, ""):
            continue
        setattr(proposal, field_name, value)
        if field_name == "what":
            match = ref.matcher.match(value)
            if match:
                proposal.category = match.category.name
            verse = find_verse(value)
            if verse and verse.numbers:
                proposal.verse_tag = verse.tag
    if evidence.get("what") and not evidence.get("title"):
        proposal.title = title_from_what(evidence["what"]) or proposal.title
    if evidence:
        source = evidence.get("source", "another tool")
        proposal.notes.append(
            f"New evidence from {source}: "
            + ", ".join(f"{k} {v}" for k, v in evidence.items() if k != "source")
        )
    _rebuild_name(proposal)


def apply_kirtan_title(proposal: Proposal, ref: Reference, event_hint: str | None) -> None:
    """Give a kirtan recording without verse a distinctive title (`Kirtan - Janmastami 2015,
    Ljubljana`), unless a person's or a row's title stands (decided 2026-12-03)."""
    from mam.tools.renamer.titles import kirtan_recording_title

    new = kirtan_recording_title(proposal, ref, event_hint)
    if new:
        proposal.title = new


def apply_recording_kind(proposal: Proposal, record: m.MediaFile, ref: Reference) -> bool:
    """A recording the Kirtan splitter found to be singing throughout is filed under Kirtan.

    A name such as `Radhastami-Bhajanas` matches the category Radhastami, but only classes go in
    the Radhastami or Nrsimha-caturdasi folders (decided 2026-11-23). A WHAT that is itself a
    kirtan category (`Nrsimha-pranama`, `Jaya-radha-madhava`) is left alone. True when the
    category was changed to Kirtan."""
    from mam.tools.kirtan_splitter.phrases import MAHA_MANTRA

    if (record.meta or {}).get("recording_kind") != "kirtan":
        return False
    match = ref.matcher.match(proposal.what)
    if match and match.category.kind == "kirtan":
        proposal.category = match.category.name
        return False
    if ref.matcher.is_kirtan(proposal.category):
        return False
    kirtan = ref.matcher.by_name(MAHA_MANTRA)
    if kirtan is None:
        return False
    old = proposal.category or "no category"
    proposal.category = kirtan.name
    proposal.notes.append(
        f"Singing throughout (Kirtan splitter): filed under {kirtan.name}, not {old}."
    )
    return True


def merge_confirmed(
    proposal: Proposal,
    confirmed: dict[str, Any],
    evidence: dict[str, Any],
    matcher: Any = None,
) -> list[str]:
    """Keep what a person confirmed; fill only what is still missing.

    A confirmed value is never replaced by the Renamer's own guess. New evidence from another
    tool fills empty fields (and completes a date with placeholders); when it contradicts a
    confirmed value the file is flagged for review instead. Returns the enriched fields.
    """
    who = confirmed.get("by", "a reviewer")
    enriched: list[str] = []
    conflicts: list[str] = []
    for field_name in MERGED_FIELDS:
        kept, found = confirmed.get(field_name), getattr(proposal, field_name)
        if field_name == "title" and is_stem_title(kept, proposal.original_path):
            kept = None  # the filename stem the Renamer used as a title is nobody's decision
        if _empty(field_name, kept):
            if not _empty(field_name, found):
                enriched.append(field_name)
            continue
        if field_name == "when" and _completes(kept, found):
            enriched.append(field_name)
            continue
        if field_name in evidence and str(found) != str(kept):
            conflicts.append(
                f"{evidence.get('source', 'Another tool')} found {field_name} '{found}', but "
                f"{who} set it to '{kept}'. Check which is right."
            )
        setattr(proposal, field_name, kept)
    proposal.flags = conflicts  # the person's decision settles the Renamer's own questions
    proposal.baserow_row_id = confirmed.get("baserow_row_id") or proposal.baserow_row_id
    proposal.notes.insert(0, f"Values confirmed by {who} are kept.")
    if enriched:
        proposal.notes.append("Filled in from new evidence: " + ", ".join(enriched) + ".")
    _rebuild_name(proposal)
    return enriched


def _completes(kept: str, found: str) -> bool:
    """A date with placeholders that the found date agrees with and makes more complete."""
    k, f = DateValue(*_date_parts(kept)), DateValue(*_date_parts(found or "YYYY-MM-DD"))
    known = lambda d: sum(x is not None for x in (d.year, d.month, d.day))  # noqa: E731
    return k.agrees_with(f) and known(f) > known(k)


def _rebuild_name(proposal: Proposal) -> None:
    proposal.where = format_where(proposal.place, proposal.cc)
    proposal.new_name = build_name(proposal.when, proposal.what, proposal.where, proposal.ext)


# ------------------------------------------------------------------- the job
def place_duplicates(
    ctx: JobContext, organizer: FileOrganizer, record: m.MediaFile, move: bool
) -> list[DuplicateResult]:
    """Copy or move the file's byte-identical copies (its aliases) to the identical-files folder.

    Each copy is handled once (it is remembered in `meta["duplicates"]`), and a copy that is no
    longer at its path (moved earlier, or the share is gone) is skipped.
    """
    done = {d["from"] for d in (record.meta or {}).get("duplicates") or []}
    placed: list[DuplicateResult] = []
    for alias in sorted(record.aliases, key=lambda a: a.path):
        src = Path(alias.path)
        if alias.path in done or not src.is_file():
            continue
        placed.append(
            organizer.place_duplicate(
                src, tool=TOOL, dry_run=ctx.dry_run, move=move, media_file_id=record.id
            )
        )
    return placed


def run_renamer(ctx: JobContext) -> ToolOutcome:
    record = ctx.media_file
    if record is None or not record.original_path:
        raise MamError("The Renamer needs an original file")
    settings = ctx.settings
    if (record.meta or {}).get("master_of"):
        return follow_twin(ctx, record)
    info = masters.master_info(record)
    # The Renamer only renames. An MP3 made from a WAV is the MP3 maker's work (`generated`):
    # its record is then the MP3, with the WAV as its master.
    generated = bool(info and info.get("generated"))
    if record.kind == "audio" and info is None and masters.is_wav(source_path(record)):
        twin = masters.find_companion(ctx.session, record, current_original(record))
        if twin is not None:  # the same recording as an MP3: this WAV is its master
            ctx.session.commit()
            return keep_as_master(ctx, record, twin)
    confirmed = (record.meta or {}).get("confirmed")
    if confirmed is None:  # approvals made before confirmed values were stored
        approved = latest_approval(ctx.session, record.id)
        if approved is not None:
            confirmed = {**approved.final, "by": approved.operator}
    report("Reading the name, folders and tags")
    res = resolver(settings)
    # The name evidence comes from the import path; the file itself (ID3 tags) is read from
    # wherever it is now, because a move or the postfix may have changed its location.
    proposal = res.propose(Path(record.original_path), tags_from=source_path(record))
    if generated:  # the recording is distributed as MP3 (the WAV is its master)
        proposal.ext = "mp3"
        proposal.new_name = build_name(proposal.when, proposal.what, proposal.where, "mp3")
    # Other tools pass what they discovered, e.g. {"what": "BG-2-51", "source": "class-discoverer"}.
    evidence = dict(ctx.params.get("evidence") or {})
    apply_tool_evidence(proposal, evidence, res.ref)
    enriched: list[str] = []
    if confirmed:
        enriched = merge_confirmed(proposal, confirmed, evidence, res.ref.matcher)
        if not enriched and not proposal.flags and not waiting_for_master(ctx, record):
            unchanged = confirmed.get("final_name")
            if unchanged and record.current_name == unchanged:
                return ToolOutcome(
                    "info",
                    f"Kept {unchanged} (confirmed by {confirmed.get('by', 'a reviewer')}); "
                    "no new information",
                    {"kept": unchanged, "continue_pipeline": True},
                )

    linked = (confirmed or {}).get("baserow_row_id") or record.baserow_row_id
    if linked:  # a file is never moved to another row by a name that matches it better
        res.keep_row(proposal, linked)
    elif any(evidence.get(k) for k in ("what", "verse_tag", "title")):
        others = ctx.session.scalars(
            select(m.MediaFile.baserow_row_id).where(
                m.MediaFile.id != record.id, m.MediaFile.baserow_row_id.is_not(None)
            )
        )
        res.match_row_again(proposal, set(others), keep_title=bool(evidence.get("title")))

    other_wav = None  # the master of a lossy file: the same recording as a WAV
    if (
        record.kind == "audio"
        and not generated
        and masters.master_info(record) is None
        and not masters.is_wav(source_path(record))
    ):
        other_wav = masters.find_companion(ctx.session, record, current_original(record))
    old_category = proposal.category
    kirtan_only = apply_recording_kind(proposal, record, res.ref)
    apply_kirtan_title(proposal, res.ref, old_category if kirtan_only else None)
    # With a kirtan recording the folder comes from the Kirtan category, not from the WHAT.
    folder_what = None if kirtan_only else proposal.what
    # Release the session before helpers write through their own sessions (SQLite locking).
    ctx.session.commit()
    organizer = FileOrganizer(res.ref.matcher, settings)
    move_files, postfix = renamer_move_files(), renamer_postfix()
    if ctx.dry_run:
        report("Working out the new name")
    else:  # the last point where a stopped job may end: nothing has been changed yet
        report(f"{'Moving' if move_files else 'Copying'} and renaming the file")
    origin = Path(record.original_path)
    folder, _ = organizer.target_folder(folder_what, proposal.category, origin)
    unique, other = reserve_name(record.id, folder, proposal.new_name)
    if other and proposal.stand_in:
        # A recorder file (ZOOM0002) gives no WHAT of its own: its own name tells it apart from
        # the others until a later tool finds the verse or title (decided 2026-12-09).
        what = f"{proposal.what}-{proposal.stand_in}" if proposal.what else proposal.stand_in
        named = build_name(proposal.when, what, proposal.where, proposal.ext)
        unique2, other2 = reserve_name(record.id, folder, named)
        proposal.notes.append(
            f"Another recording had the name {Path(proposal.new_name).name}; the source name "
            f"{proposal.stand_in} was added as a stand-in title. A later tool replaces it."
        )
        proposal.what = what
        proposal.new_name = unique2
        unique, other = unique2, other2
    if other:
        # A note, not a review (decided 2026-12-09, Edwin): files from one event or camp often
        # share date, WHAT and place (two versions of one class), and a flag would only block
        # the later tools, which tell them apart.
        proposal.notes.append(
            f"Same name as another recording ({Path(other).name}); named {unique} instead. "
            "A later tool's title or verse tells them apart."
        )
        proposal.new_name = unique
    placed = organizer.organize(
        source_path(record),
        proposal.new_name,
        folder_what,
        tool=TOOL,
        dry_run=ctx.dry_run,
        media_file_id=record.id,
        category=proposal.category,
        move_original=move_files,
        postfix=postfix,
        origin=origin,
    )
    master_dst: Path | None = None
    final_dst = placed.dst
    for warning in placed.warnings:
        proposal.notes.append(warning)
    if placed.clash:
        proposal.flags.append(
            f"Another file already has the name {proposal.new_name}; saved as {final_dst.name}."
        )
    if placed.duplicate:
        proposal.notes.append(f"Same name and size as an existing file; saved as {final_dst.name}.")
    marked_wav: Path | None = None
    if other_wav is not None:
        if not ctx.dry_run:
            report("Keeping the WAV as the master", safe_to_stop=False)
        master_dst, marked_wav = masters.place_master(
            current_original(other_wav),
            final_dst,
            move=False,  # a WAV master is always copied: Reject must be able to undo it
            postfix=postfix,
            dry_run=ctx.dry_run,
            tool=TOOL,
            media_file_id=other_wav.id,
            settings=settings,
        )
    elif not ctx.dry_run and masters.master_info(record):
        masters.follow_rename(ctx.session, record, final_dst, tool=TOOL, settings=settings)
        master_dst = masters.master_path(record)
    data = proposal.to_dict(dry_run=ctx.dry_run, final_name=final_dst.name, target=str(final_dst))
    if master_dst is not None:
        data["master"] = str(master_dst)
    if not ctx.dry_run:
        # follow_rename / place_master may have written through this session; the tag step and
        # the persist step below write through their own sessions, and SQLite would make them
        # wait 30 s for this one (and every other job with them), then fail "database is locked".
        ctx.session.commit()
        report("Writing the ID3 tags", safe_to_stop=False)
    tagged = apply_tags(
        final_dst, data, res.ref, dry_run=ctx.dry_run, media_file_id=record.id, tool=TOOL
    )
    data["tags"] = tagged["tags"]
    if tagged["warning"]:
        proposal.notes.append(tagged["warning"])
        data["notes"] = list(proposal.notes)
    dupes = place_duplicates(ctx, organizer, record, move_files)
    if dupes:
        data["duplicates"] = [
            {"from": str(d.src), "to": str(d.dst), "moved": d.moved_original} for d in dupes
        ]
        for d in dupes:
            proposal.notes.extend(d.warnings)

    if not ctx.dry_run:
        ctx.session.commit()  # place_duplicates may have written; see above
        # Persist the new location at once, so a retry after a Baserow error renames in place.
        with session_scope() as s:
            s.execute(
                update(m.MediaFile)
                .where(m.MediaFile.id == record.id)
                .values(processed_path=str(final_dst), current_name=final_dst.name)
            )
            if other_wav is not None and master_dst is not None:
                master_of = s.get(m.MediaFile, other_wav.id)
                master_of.current_name = master_dst.name
                master_of.meta = {
                    **(master_of.meta or {}),
                    "master_of": record.id,
                    **({"original_now": str(marked_wav)} if marked_wav else {}),
                }
                set_status(
                    s, master_of, "Skipped", TOOL, f"kept as the WAV master of {final_dst.name}"
                )
                masters.set_master(s.get(m.MediaFile, record.id), master_dst, generated=False)
            if dupes:  # remember each copy at once, so Reject can put moved ones back
                row = s.get(m.MediaFile, record.id)
                row.meta = {
                    **(row.meta or {}),
                    "duplicates": [
                        *((row.meta or {}).get("duplicates") or []),
                        *data["duplicates"],
                    ],
                }
            if placed.moved_original or placed.marked_original:
                moved = placed.moved_original and not any(
                    "could not be removed" in w for w in placed.warnings
                )
                s.execute(
                    update(m.MediaFile)
                    .where(m.MediaFile.id == record.id)
                    .values(
                        meta=func.json_set(
                            func.json_set(
                                func.coalesce(m.MediaFile.meta, "{}"),
                                "$.original_moved",
                                moved,
                            ),
                            "$.original_now",
                            str(placed.marked_original) if placed.marked_original else None,
                        )
                    )
                )
        held = (
            not proposal.what
            and not record.baserow_row_id
            and (record.meta or {}).get("recording_kind") != "kirtan"
        )
        if not proposal.flags and held:
            # A recording with no WHAT cannot be matched to an existing row (date alone never
            # decides), so a row would only become a duplicate: the row waits until a later
            # tool has found the WHAT (decided 2026-11-30).
            data["baserow"] = {"action": "none", "dry_run": True, "held": True}
        elif not proposal.flags:
            report("Writing the Baserow row", safe_to_stop=False)
            extra = {"overwrite_person": True} if ctx.params.get("overwrite_baserow") else {}
            data["baserow"] = write_baserow(
                record, data, final_dst, settings, dry_run=False, master=master_dst, **extra
            )
    else:
        data["baserow"] = {
            "action": "update" if proposal.baserow_row_id else "create",
            "dry_run": True,
        }

    meta = dict(record.meta or {})
    if not ctx.dry_run:
        with session_scope() as s:  # keep what the persist step above wrote
            meta.update(
                {
                    k: v
                    for k, v in (s.get(m.MediaFile, record.id).meta or {}).items()
                    if k in ("original_moved", "original_now", "duplicates", "master")
                }
            )
    meta["proposal"] = data
    meta["reserved"] = str(final_dst)
    record.meta = meta
    verb = "Would rename" if ctx.dry_run else "Renamed"
    if placed.moved_original:
        verb = "Would move and rename" if ctx.dry_run else "Moved and renamed"
    summary = f"{verb} to {final_dst.name}"
    if placed.marked_original:
        summary += (
            f"; original {'would be ' if ctx.dry_run else ''}renamed {placed.marked_original.name}"
        )
    for warning in placed.warnings:
        summary += f"; {warning}"
    if master_dst is not None and other_wav is not None:
        summary += f"; WAV {'would be kept' if ctx.dry_run else 'kept'} as {master_dst.name}"
    if tagged["tags"] and (ctx.dry_run or tagged["written"]):
        summary += "; tags " + ("would be written" if ctx.dry_run else "written")
    if tagged["warning"]:
        summary += f"; {tagged['warning']}"
    if dupes:
        verb = "move" if move_files else "copy"
        past = verb[:-1] + "ed" if verb == "move" else "copied"
        would = f"would {verb}" if ctx.dry_run else past
        summary += (
            f"; {len(dupes)} identical cop{'y' if len(dupes) == 1 else 'ies'} {would} "
            "to identical-files"
        )
        for d in dupes:
            summary += "".join(f"; {w}" for w in d.warnings)
    if proposal.flags and ctx.dry_run:
        summary += (
            f" — would need a review ({len(proposal.flags)} item(s)); "
            "run without dry run to open it"
        )
    elif proposal.flags:
        summary += f" — {len(proposal.flags)} item(s) to review"
    if ctx.dry_run:
        return ToolOutcome("info", summary, {"new_name": final_dst.name, "flags": proposal.flags})
    summary += " — " + baserow_summary(data.get("baserow"), flagged=bool(proposal.flags))

    _store_evidence(ctx.session, record, proposal)
    _apply_display(record, data, final_dst)
    if data.get("baserow", {}).get("row_id"):
        record.baserow_row_id = data["baserow"]["row_id"]
    if proposal.flags:
        _open_review(ctx.session, record, data, proposal)
        return ToolOutcome("review", summary, {"new_name": final_dst.name, "flags": proposal.flags})
    return ToolOutcome("done", summary, {"new_name": final_dst.name})


def write_wav_location(
    record: m.MediaFile, master: Path, settings: Settings, dry_run: bool
) -> dict[str, Any]:
    """Put the WAV master's path in the recording's media row (follows the writes switch)."""
    from mam.helpers.baserow import BaserowClient

    if not record.baserow_row_id:
        return {"action": "none", "dry_run": True}
    apply = baserow_writes_enabled() and not dry_run
    with BaserowClient(settings) as client:
        result = client.update_row(
            client.media_table,
            record.baserow_row_id,
            {"audio_wav_location": archive_path(master, settings)},
            tool=TOOL,
            media_file_id=record.id,
            dry_run=not apply,
            overwrite=frozenset({"audio_wav_location"}),
        )
    return {"action": "update", "dry_run": not apply, "result": result}


def waiting_for_master(ctx: JobContext, record: m.MediaFile) -> bool:
    """A lossy recording whose WAV twin is not yet kept as its master (the early "nothing new"
    return must not skip that)."""
    if record.kind != "audio" or masters.master_path(record) is not None:
        return False
    source = source_path(record)
    if masters.is_wav(source):
        return False
    return masters.find_companion(ctx.session, record, current_original(record)) is not None


def follow_twin(ctx: JobContext, wav: m.MediaFile) -> ToolOutcome:
    """A WAV that was noted as the master of an MP3: place it now when that did not happen yet
    (the MP3 was renamed first, or earlier code left it half done)."""
    other = ctx.session.get(m.MediaFile, (wav.meta or {}).get("master_of"))
    if other is None:
        meta = {k: v for k, v in (wav.meta or {}).items() if k != "master_of"}
        wav.meta = meta  # its MP3 is gone: this WAV is a recording of its own again
        return ToolOutcome("info", "Its MP3 is gone; run the Renamer again")
    if masters.master_path(other) is not None:
        return ToolOutcome(
            "skipped", f"The WAV master of {Path(other.processed_path or '').name} (done)"
        )
    ctx.session.commit()
    return keep_as_master(ctx, wav, other)


def keep_as_master(ctx: JobContext, wav: m.MediaFile, mp3: m.MediaFile) -> ToolOutcome:
    """This WAV is the same recording as another file (its MP3): it becomes that recording's
    master. When the MP3 is already renamed the WAV is placed next to it now, otherwise the
    MP3's own Renamer run places it."""
    settings = ctx.settings
    target = Path(mp3.processed_path) if mp3.processed_path else None
    if target is None or not target.exists() or masters.master_path(mp3) is not None:
        return ToolOutcome(
            "skipped",
            f"The same recording as {Path(mp3.original_path).name}; this WAV is kept as its "
            "master when that file is renamed",
        )
    postfix = renamer_postfix()
    dst, marked = masters.place_master(
        current_original(wav),
        target,
        move=False,  # a WAV master is always copied
        postfix=postfix,
        dry_run=ctx.dry_run,
        tool=TOOL,
        media_file_id=wav.id,
        settings=settings,
    )
    if ctx.dry_run:
        return ToolOutcome("skipped", f"Would keep this WAV as the master of {target.name}")
    with session_scope() as s:
        masters.set_master(s.get(m.MediaFile, mp3.id), dst, generated=False)
    wav.meta = {
        **(wav.meta or {}),
        "master_of": mp3.id,
        **({"original_now": str(marked)} if marked else {}),
    }
    wav.current_name = dst.name  # the file list shows the name it was given as master
    row = write_wav_location(mp3, dst, settings, dry_run=False)
    verb = "row updated" if not row.get("dry_run") else "row logged only"
    return ToolOutcome("skipped", f"Kept as the WAV master of {target.name} ({verb})")


def _store_evidence(session: Session, record: m.MediaFile, proposal: Proposal) -> None:
    session.execute(
        delete(m.WEvidence).where(m.WEvidence.media_file_id == record.id, m.WEvidence.tool == TOOL)
    )
    for e in proposal.evidence:
        session.add(
            m.WEvidence(
                media_file_id=record.id,
                field=e.field,
                value=e.value,
                source=e.source,
                score=e.score,
                tool=TOOL,
                selected=e.selected,
                detail=e.detail,
            )
        )


def _apply_display(record: m.MediaFile, data: dict[str, Any], final: Path) -> None:
    old = Path(record.processed_path) if record.processed_path else None
    record.processed_path = str(final)
    if old is not None and old != final:
        try:  # the transcript follows its audio (SPEC.md section 5)
            follow_audio(get_settings(), old, final)
        except OSError:
            log.warning("Could not move the transcript of %s", old, exc_info=True)
    record.current_name = final.name
    record.rec_date = data["when"]
    record.title = data.get("what")
    record.location = data.get("where")
    record.category = data.get("category")


def _open_review(session: Session, record: m.MediaFile, data: dict[str, Any], proposal) -> None:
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
            reason="\n".join(proposal.flags),
            proposal=data,
            features={"evidence": [e.__dict__ for e in proposal.evidence]},
        )
    )


# ------------------------------------------------------------------ reviews
WHEN_RE = re.compile(r"^(\d{4}|YYYY)-(\d{2}|MM)-(\d{2}|DD)$")


def valid_when(text: str) -> bool:
    match = WHEN_RE.match(text)
    if not match:
        return False
    y, mo, d = (int(g) if g.isdigit() else None for g in match.groups())
    if (mo is not None and not 1 <= mo <= 12) or (d is not None and not 1 <= d <= 31):
        return False
    if None not in (y, mo, d):
        try:
            date(y, mo, d)
        except ValueError:
            return False
    return True


def _learn_alias(session: Session, old: str | None, new: str | None) -> None:
    """Count a reviewer's place correction; after ALIAS_ACTIVATION times it becomes a rule."""
    if not old or not new or norm_key(old) == norm_key(new):
        return
    token = norm_key(old)
    rule = session.scalar(
        select(m.AliasRule).where(
            m.AliasRule.field == "where", m.AliasRule.token == token, m.AliasRule.replacement == new
        )
    )
    if rule is None:
        rule = m.AliasRule(field="where", token=token, replacement=new, occurrences=0)
        session.add(rule)
    rule.occurrences += 1
    rule.active = rule.occurrences >= ALIAS_ACTIVATION


def reject_review(session: Session, review: m.Review, operator: str, note: str | None) -> None:
    """Discard the Renamer result: remove the processed copy and return to Not processed."""
    record = session.get(m.MediaFile, review.media_file_id)
    settings = get_settings()
    from mam.helpers.file_organizer.trash import put_original_back, sole_copy

    copy = Path(record.processed_path) if record.processed_path else None
    if sole_copy(record):
        # The original was moved: the processed file is the only copy, so it goes back.
        put_original_back(session, record, tool="renamer-review", settings=settings)
    else:
        if (
            copy
            and copy.exists()
            and any(r in copy.resolve().parents for r in settings.managed_roots)
        ):
            copy.unlink()  # a processed copy, never an original
        masters.trash_master(record, settings)  # and its WAV master
        put_original_back(session, record, tool="renamer-review", settings=settings)
    record.processed_path = None
    record.current_name = None
    record.meta = {k: v for k, v in (record.meta or {}).items() if k != "reserved"}
    record.rec_date = record.title = record.location = record.category = None
    review.outcome, review.operator, review.note = "rejected", operator, note
    review.decided_at = datetime.now(UTC)
    set_status(session, record, "Not processed", "renamer-review", f"rejected by {operator}")


def exclude_file(session: Session, review: m.Review, operator: str, note: str | None) -> None:
    record = session.get(m.MediaFile, review.media_file_id)
    review.outcome, review.operator, review.note = "excluded", operator, note
    review.decided_at = datetime.now(UTC)
    # The original stays where it was imported. A copy the Renamer already made goes to the
    # Trash, so an excluded file is not left in processed-files (decided 2026-11-19).
    from mam.helpers.file_organizer.trash import (
        put_original_back,
        sole_copy,
        trash_processed_copy,
    )

    if sole_copy(record):  # the original was moved: put it back, never trash the only copy
        put_original_back(session, record, tool="renamer-review")
    else:
        trash_processed_copy(session, record, tool="renamer-review")
        put_original_back(session, record, tool="renamer-review")
    record.current_name = None
    set_status(session, record, "Excluded", "renamer-review", note or f"excluded by {operator}")
