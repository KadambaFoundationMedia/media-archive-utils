"""Reset the media manager to a clean start (Settings page and `mam reset`).

Originals are never touched: only the local database and the copies in processed-files are
removed. A full backup of the database is made first. Baserow is not changed, except for the
optional deletion of the rows the portal created (decided 2026-11-30).
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sqlalchemy import delete, func, select

from mam.config import Settings, get_settings
from mam.errors import BaserowError, MamError
from mam.helpers.local_db import models as m
from mam.helpers.local_db.app_settings import BASEROW_WRITES
from mam.helpers.local_db.db import get_engine, session_scope
from mam.helpers.local_db.repo import export_db

log = logging.getLogger(__name__)

# What a reset can clear, beyond the always-cleared processing data.
LEARNED_TABLES = (m.AliasRule, m.Calibration, m.VoiceProfile)
CACHE_TABLES = (m.VedabaseCache, m.LlmCache, m.TranscriptSegment, m.TranscriptRun)
KEEP_FILES = {".gitkeep"}


@dataclass
class ResetOptions:
    processed_files: bool = True
    learned: bool = False  # alias rules, calibration, voice profile
    caches: bool = False  # vedabase, LLM, transcripts, Baserow reference data
    old_backups: bool = False  # earlier database backups in the backups folder
    baserow_rows: bool = False  # delete the media rows the portal created in Baserow


@dataclass
class ResetResult:
    backup: str
    rows_deleted: dict[str, int] = field(default_factory=dict)
    files_deleted: int = 0
    folders_deleted: int = 0
    backups_deleted: int = 0
    baserow_deleted: int = 0
    baserow_gone: int = 0  # created rows that were already deleted by hand

    def to_dict(self) -> dict:
        return asdict(self)


BACKUP_PREFIX = "mam-export-"


def old_backups(settings: Settings, keep: Path | None = None) -> list[Path]:
    """Earlier export folders in the backups folder (never the one in `keep`)."""
    backup_dir = settings.local_db_path.parent / "backups"
    if not backup_dir.is_dir():
        return []
    return sorted(
        p
        for p in backup_dir.iterdir()
        if p.is_dir() and not p.is_symlink() and p.name.startswith(BACKUP_PREFIX) and p != keep
    )


def created_rows(settings: Settings | None = None) -> list[tuple[int, int]]:
    """(write log id, row id) of the media rows the portal created in Baserow and that still
    stand: live creates in the media table that were not undone."""
    settings = settings or get_settings()
    table = settings.baserow_media_table_id
    with session_scope() as s:
        stmt = select(m.BaserowWriteLog.id, m.BaserowWriteLog.row_id).where(
            m.BaserowWriteLog.action == "create",
            m.BaserowWriteLog.dry_run.is_(False),
            m.BaserowWriteLog.undone.is_(False),
            m.BaserowWriteLog.row_id.is_not(None),
        )
        if table:
            stmt = stmt.where(m.BaserowWriteLog.table_id == table)
        return [
            (log_id, row_id) for log_id, row_id in s.execute(stmt.order_by(m.BaserowWriteLog.id))
        ]


def delete_created_rows(settings: Settings, result: ResetResult) -> None:
    """Delete the media rows the portal created (each through the write log's undo). A row that
    is already gone counts as done. Needs the Baserow writes switch on."""
    from mam.helpers.baserow import BaserowClient
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    if not baserow_writes_enabled():
        raise MamError(
            "The Baserow writes switch is off, so no Baserow rows can be deleted. Switch it on "
            "or reset without that option."
        )
    with BaserowClient(settings) as client:
        for log_id, row_id in created_rows(settings):
            try:
                client.undo(log_id, dry_run=False)
                result.baserow_deleted += 1
            except BaserowError as exc:
                if "ERROR_ROW_DOES_NOT_EXIST" not in str(exc):
                    raise
                with session_scope() as s:
                    s.get(m.BaserowWriteLog, log_id).undone = True
                result.baserow_gone += 1
                log.info("Baserow row %s was already deleted", row_id)


def _dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def summary(settings: Settings | None = None) -> dict:
    """What a reset would remove, for the Settings page."""
    settings = settings or get_settings()
    with session_scope() as s:

        def count(model) -> int:
            return s.scalar(select(func.count()).select_from(model)) or 0

        data = {
            "files": count(m.MediaFile),
            "jobs": count(m.Job),
            "reviews": count(m.Review),
            "baserow_log": count(m.BaserowWriteLog),
            "baserow_live": s.scalar(
                select(func.count())
                .select_from(m.BaserowWriteLog)
                .where(m.BaserowWriteLog.dry_run.is_(False), m.BaserowWriteLog.undone.is_(False))
            )
            or 0,
            "learned": sum(count(t) for t in LEARNED_TABLES),
            "cached": sum(count(t) for t in CACHE_TABLES),
            "active_jobs": s.scalar(
                select(func.count())
                .select_from(m.Job)
                .where(m.Job.state.in_(("queued", "running")))
            )
            or 0,
        }
    backups = old_backups(settings)
    created = created_rows(settings)
    data["baserow_created"] = len(created)
    data["baserow_created_ids"] = [row_id for _, row_id in created]
    data["backups"] = len(backups)
    data["backup_bytes"] = sum(_dir_size(b) for b in backups)
    files, size = 0, 0
    for root in settings.managed_roots:
        files, size = _count_files(root, files, size)
    data["processed_files"] = files
    data["transcript_files"], data["transcript_bytes"] = _count_files(
        settings.transcriptions_path.resolve(), 0, 0
    )
    data["sole_copies"] = sole_copies()
    data["processed_bytes"] = size
    return data


def _count_files(root: Path, files: int, size: int) -> tuple[int, int]:
    if root.is_dir():
        for path in root.rglob("*"):
            if path.is_file() and path.name not in KEEP_FILES:
                files += 1
                size += path.stat().st_size
    return files, size


def sole_copies() -> int:
    """Files the Renamer moved: the copy in processed-files is the only one there is."""
    from mam.helpers.file_organizer.trash import moved_duplicates, sole_copy

    with session_scope() as s:
        return sum(
            1
            for record in s.scalars(select(m.MediaFile))
            if (record.processed_path and sole_copy(record)) or moved_duplicates(record)
        )


def _check_processed_roots(settings: Settings) -> list[Path]:
    # the transcripts are derived from the processed copies and go with them
    roots = [*settings.managed_roots, settings.transcriptions_path.resolve()]
    for root in roots:
        for original in settings.read_only_roots:
            if root == original or original in root.parents or root in original.parents:
                raise MamError(
                    f"Refusing to clear {root}: it overlaps an originals folder ({original})"
                )
        if root == Path(root.anchor) or root == Path.home().resolve():
            raise MamError(f"Refusing to clear {root}")
        from mam.config import REPO_ROOT

        protected = [REPO_ROOT.resolve(), settings.local_db_path.parent.resolve()]
        for keep in protected:
            if root == keep or root in keep.parents:
                raise MamError(f"Refusing to clear {root}: it is or contains {keep}")
    return roots


def clear_trimmer_work(settings: Settings, options: ResetOptions, result: ResetResult) -> None:
    """The class trimmer's work files belong to file records that are gone now. The untrimmed
    copies go with the processed copies (kept while those are kept), what was heard with the
    caches. Never below an originals folder."""
    folder = (settings.work_dir / "class-trimmer").resolve()
    if any(folder == o or o in folder.parents for o in settings.read_only_roots):
        log.warning("Not clearing %s: it lies in an originals folder", folder)
        return
    if options.processed_files and folder.is_dir():
        for copy in folder.glob("*-untrimmed.*"):
            if copy.is_file() or copy.is_symlink():
                copy.unlink()
                result.files_deleted += 1
    heard = folder / "heard"
    if options.caches and heard.is_dir() and not heard.is_symlink():
        result.files_deleted += sum(1 for p in heard.rglob("*") if p.is_file())
        shutil.rmtree(heard)


def reset(options: ResetOptions, settings: Settings | None = None) -> ResetResult:
    settings = settings or get_settings()
    roots = _check_processed_roots(settings) if options.processed_files else []
    if options.processed_files and (only := sole_copies()):
        raise MamError(
            f"{only} file(s) were moved by the Renamer, so their copy in processed-files is the "
            "only one. Put them back first (Reject or Exclude in their review), or reset without "
            "deleting the processed copies."
        )
    with session_scope() as s:
        active = s.scalar(
            select(func.count()).select_from(m.Job).where(m.Job.state.in_(("queued", "running")))
        )
    if active:
        raise MamError(f"{active} job(s) are queued or running. Cancel them or wait, then reset.")

    if options.baserow_rows:
        from mam.helpers.local_db.app_settings import baserow_writes_enabled

        if not baserow_writes_enabled():
            raise MamError(
                "The Baserow writes switch is off, so no Baserow rows can be deleted. Switch it "
                "on or reset without that option."
            )

    backup_dir = settings.local_db_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = export_db(get_engine(), backup_dir)
    result = ResetResult(backup=str(backup))
    if options.baserow_rows:  # before the write log is cleared
        delete_created_rows(settings, result)
    if options.old_backups:
        for old in old_backups(settings, keep=backup):
            shutil.rmtree(old)
            result.backups_deleted += 1

    keep = set()
    if not options.learned:
        keep |= {t.__tablename__ for t in LEARNED_TABLES}
    if not options.caches:
        keep |= {t.__tablename__ for t in CACHE_TABLES}
    with session_scope() as s:
        for table in reversed(m.Base.metadata.sorted_tables):  # children before parents
            if table.name in keep:
                continue
            stmt = delete(table)
            if table.name == m.AppSetting.__tablename__:
                # the Settings page values stay (decided 2026-11-24); only the Baserow writes
                # switch goes back to off
                stmt = stmt.where(m.AppSetting.key == BASEROW_WRITES)
            outcome = s.execute(stmt)
            result.rows_deleted[table.name] = outcome.rowcount or 0
    with get_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("VACUUM")

    # A reset is a clean start: the copy of the Baserow reference data (media index, places,
    # categories) is always dropped and fetched again (decided 2026-11-30), because rows may have
    # been deleted in Baserow, and a stale match would point at a row that is gone.
    cache_file = settings.local_db_path.parent / "cache" / "baserow_reference.json"
    cache_file.unlink(missing_ok=True)
    from mam.tools.renamer.knowledge import get_reference, reset_cache

    reset_cache()
    try:
        get_reference(refresh=True)
    except Exception as exc:  # noqa: BLE001 - Baserow may be down; the next run fetches it
        log.warning("Could not refresh the Baserow reference data after the reset: %s", exc)

    for root in roots:
        if not root.is_dir():
            continue
        for child in root.iterdir():
            if child.name in KEEP_FILES:
                continue
            if child.is_dir() and not child.is_symlink():
                result.files_deleted += sum(1 for p in child.rglob("*") if p.is_file())
                shutil.rmtree(child)
                result.folders_deleted += 1
            else:
                child.unlink()
                result.files_deleted += 1
    clear_trimmer_work(settings, options, result)
    log.warning("Media manager reset: %s", result.to_dict())
    return result
