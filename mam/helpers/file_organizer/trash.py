"""Delete a file from the portal: the processed copy goes to the OS Trash (SPEC.md section 2).

Originals are never deleted: only a copy below the processed-files root is moved to the Trash
(macOS Trash, Windows Recycle Bin), so it can be put back by hand. The local record stays, with
the status `Deleted`, so a later import or scan does not bring the file back for processing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.config import Settings, get_settings
from mam.errors import MamError
from mam.helpers.local_db import models as m
from mam.helpers.local_db.app_settings import operator_name
from mam.helpers.local_db.repo import record_event

log = logging.getLogger(__name__)

DELETED = "Deleted"


@dataclass
class DeleteResult:
    deleted: bool
    trashed: Path | None
    message: str
    baserow: str = ""


def _send_to_trash(path: Path) -> None:
    from send2trash import send2trash

    send2trash(path)


def processed_copy(record: m.MediaFile, settings: Settings | None = None) -> Path | None:
    """The record's copy in processed-files if it exists on disk, else None.

    Raises ValueError for a path outside processed-files: only our own copy is ever removed.
    """
    settings = settings or get_settings()
    if not record.processed_path:
        return None
    path = Path(record.processed_path)
    if not any(path.resolve().is_relative_to(root) for root in settings.managed_roots):
        raise ValueError(f"Refusing to remove a file outside processed-files: {path}")
    return path if path.exists() else None


def sole_copy(record: m.MediaFile) -> bool:
    """True when the Renamer moved the original, so the processed file is the only copy."""
    meta = record.meta or {}
    return bool(meta.get("original_moved")) and not Path(record.original_path or "").exists()


def moved_duplicates(record: m.MediaFile) -> list[dict]:
    """Identical copies the Renamer moved to identical-files/ that are still there."""
    found = (record.meta or {}).get("duplicates") or []
    return [d for d in found if d.get("moved") and Path(d["to"]).exists()]


def forget_original_changes(record: m.MediaFile) -> None:
    meta = dict(record.meta or {})
    for key in ("original_moved", "original_now", "duplicates"):
        meta.pop(key, None)
    record.meta = meta


def put_original_back(
    session: Session, record: m.MediaFile, *, tool: str, settings: Settings | None = None
) -> None:
    """Undo what the Renamer did to the original, so a rejected or excluded file is as imported.

    - A moved original: the processed file (the only copy) goes back to where it was imported,
      with a verified copy if that is another volume. It is never trashed.
    - An original renamed with the postfix gets its own name back.
    If the way back is blocked (the folder is gone, or another file has that name) the file stays
    where it is and a MamError says so; nothing is deleted.
    """
    from mam.helpers.file_organizer.organizer import _move

    original = Path(record.original_path or "")
    meta = record.meta or {}
    for dup in moved_duplicates(record):
        place, kept = Path(dup["from"]), Path(dup["to"])
        if place.exists() or not place.parent.is_dir():
            raise MamError(
                f"Cannot put the identical copy back at {place}: that place is taken or the "
                f"folder is gone. It stays at {kept}."
            )
        if not _move(kept, place):
            raise MamError(f"Put back at {place}, but could not remove {kept}")
        record_event(
            session,
            action="restore",
            tool=tool,
            dry_run=False,
            media_file_id=record.id,
            src=kept,
            dst=place,
            detail={"duplicate": True},
        )
    if sole_copy(record):
        path = processed_copy(record, settings)
        if path is None:
            raise MamError("The moved file is missing from processed-files; nothing to put back")
        if original.exists() or not original.parent.is_dir():
            raise MamError(
                f"Cannot put the file back at {original}: that place is taken or the folder is "
                "gone. It stays in processed-files."
            )
        if not _move(path, original):
            raise MamError(f"Put back at {original}, but could not remove {path}")
        record_event(
            session,
            action="restore",
            tool=tool,
            dry_run=False,
            media_file_id=record.id,
            src=path,
            dst=original,
        )
        record.processed_path = None
    elif meta.get("original_now"):
        marked = Path(meta["original_now"])
        if marked.exists() and not original.exists():
            marked.rename(original)
            record_event(
                session,
                action="unmark_original",
                tool=tool,
                dry_run=False,
                media_file_id=record.id,
                src=marked,
                dst=original,
            )
    forget_original_changes(record)


def trash_processed_copy(
    session: Session, record: m.MediaFile, *, tool: str, settings: Settings | None = None
) -> Path | None:
    """Move the processed copy to the Trash, record a `delete` event and forget the path."""
    path = processed_copy(record, settings)
    if path is not None:
        _send_to_trash(path)
    from mam.helpers.master import trash_master

    trash_master(record, settings)  # the WAV master goes with its MP3
    record_event(
        session,
        action="delete",
        tool=tool,
        dry_run=False,
        media_file_id=record.id,
        src=record.processed_path,
        detail={"to": "trash" if path else "none (no processed copy on disk)"},
    )
    record.processed_path = None
    return path


def _baserow_step(
    session: Session, record: m.MediaFile, settings: Settings, *, apply: bool
) -> tuple[str, bool]:
    """Delete the linked Baserow row (decided 2026-12-06). Returns (note, ok).

    Follows the Baserow writes switch. A row another file of the portal still uses is kept, and a
    row that is already gone counts as done. A failure is `ok=False`: nothing else is deleted.
    """
    from mam.helpers.baserow import BaserowClient
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    row_id = record.baserow_row_id
    if not row_id:
        return "", True
    shared = session.scalar(
        select(m.MediaFile.id).where(
            m.MediaFile.baserow_row_id == row_id,
            m.MediaFile.id != record.id,
            m.MediaFile.status.not_in(("Excluded", DELETED)),
        )
    )
    if shared:
        return f"Baserow row {row_id} kept: another file still uses it", True
    if not baserow_writes_enabled():
        return f"Baserow row {row_id} kept: the Baserow writes switch is off", True
    if not apply:
        return f"Baserow row {row_id} would be deleted", True
    try:
        with BaserowClient(settings) as client:
            try:
                client.delete_row(client.media_table, row_id, tool="media-manager", dry_run=False)
            except MamError as error:
                if "404" not in str(error):
                    raise
                return f"Baserow row {row_id} was already gone", True
    except MamError as error:
        return f"Baserow row {row_id} could not be deleted: {error}", False
    return f"Baserow row {row_id} deleted", True


def purge_record(session: Session, record: m.MediaFile) -> None:
    """Remove the local record and what hangs on it. The write log and file events stay (for
    undo and the history) but no longer point at the record; derived files lose their parent."""
    from sqlalchemy import delete, update

    fid = record.id
    session.flush()
    session.execute(
        update(m.FileEvent).where(m.FileEvent.media_file_id == fid).values(media_file_id=None)
    )
    session.execute(
        update(m.BaserowWriteLog)
        .where(m.BaserowWriteLog.media_file_id == fid)
        .values(media_file_id=None)
    )
    session.execute(update(m.MediaFile).where(m.MediaFile.parent_id == fid).values(parent_id=None))
    for table in (m.FileAlias, m.StatusHistory, m.WEvidence, m.Review, m.Job):
        session.execute(delete(table).where(table.media_file_id == fid))
    session.delete(record)
    session.flush()


def delete_file(
    session: Session,
    record: m.MediaFile,
    *,
    dry_run: bool = True,
    delete_original: bool = False,
    settings: Settings | None = None,
) -> DeleteResult:
    """Delete a file from the portal (decided 2026-12-06): its copy in processed-files goes to the
    Trash, the linked Baserow row is deleted (when the writes switch is on), and the local record
    is removed. Originals are never touched. A record that an older version only marked `Deleted`
    is removed the same way. With `delete_original` (decided 2026-12-06, Edwin: "Delete original")
    the original on the NAS goes to the Trash too, the one place a tool deletes an original."""
    settings = settings or get_settings()
    busy = session.scalar(
        select(m.Job.id).where(
            m.Job.media_file_id == record.id, m.Job.state.in_(("queued", "running"))
        )
    )
    if busy:
        return DeleteResult(False, None, "A job for this file is queued or running")

    try:
        trashed = processed_copy(record, settings)
    except ValueError as error:
        return DeleteResult(False, None, str(error))
    original = None
    if delete_original:
        # the original, or the copy the postfix option renamed (a moved one is the processed copy)
        for candidate in ((record.meta or {}).get("original_now"), record.original_path):
            if candidate and Path(candidate).is_file():
                original = Path(candidate)
                break
        if original is not None and any(
            original.resolve().is_relative_to(root) for root in settings.managed_roots
        ):
            msg = f"Refusing to trash a file in processed-files: {original}"
            return DeleteResult(False, None, msg)
    baserow_note, ok = _baserow_step(session, record, settings, apply=not dry_run)
    if dry_run:
        return DeleteResult(False, trashed, "Dry run: nothing deleted", baserow_note)
    if not ok:
        return DeleteResult(False, None, baserow_note, baserow_note)
    if original is not None:
        try:
            _send_to_trash(original)
        except Exception as error:  # noqa: BLE001 - read-only share, permissions
            msg = f"The original could not be moved to the Trash: {error}"
            return DeleteResult(False, None, msg)
        record_event(
            session,
            action="delete_original",
            tool="media-manager",
            dry_run=False,
            media_file_id=record.id,
            src=original,
            detail={"to": "trash", "by": operator_name()},
        )

    was_sole_copy = sole_copy(record)
    name = record.current_name or Path(record.original_path or "").name
    if record.status != DELETED:
        trash_processed_copy(session, record, tool="media-manager", settings=settings)
    record_event(
        session,
        action="delete_record",
        tool="media-manager",
        dry_run=False,
        media_file_id=None,
        src=record.original_path,
        detail={"name": name, "by": operator_name(), "baserow": baserow_note},
    )
    log.info("Deleted file %s (%s); %s", record.id, name, baserow_note or "no Baserow row")
    purge_record(session, record)
    message = "Moved to the Trash" if trashed else "Removed from the media manager"
    if original is not None:
        message += f"; the original {original.name} went to the Trash too"
    if trashed and was_sole_copy:
        message += " (the Renamer had moved the original, so this was the only copy)"
    return DeleteResult(True, trashed, message, baserow_note)
