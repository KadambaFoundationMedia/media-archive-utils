"""File list filtering, sorting and batch loading."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session

from mam.helpers.local_db import models as m
from mam.statuses import PROCESSING, QUEUED, SPLITTER_STATUSES

PAGE_SIZES = (50, 100, 200, 500)  # the "Show" choices; Load more adds this many each time
PAGE_SIZE = PAGE_SIZES[0]
MAX_SHOWN = 20000  # upper bound for re-rendering the already loaded rows
DEFAULT_STATUS = "__all"  # the file list opens on this unless Settings chooses another
LEGACY_STATUS = {"__attention": "__review"}  # old bookmarks of the removed view
VIEWS = ("__all", "__review", "__failed")  # the views above the single statuses


def _proposal(field: str):
    """A field of the last Renamer proposal (a dry run stores it before anything is renamed)."""
    return m.MediaFile.meta["proposal"][field].as_string()


# The category shown in the list: the saved one, else the one a dry run suggested.
# One entry per recording: a derived file is not a row of its own, and neither is a WAV that is
# the master of an MP3 (decided 2026-12-02): it shows on the MP3's file page.
TOP_LEVEL = and_(
    m.MediaFile.parent_id.is_(None), m.MediaFile.meta["master_of"].as_string().is_(None)
)
category_expr = func.coalesce(func.nullif(m.MediaFile.category, ""), _proposal("category"))
SORTS = {
    "path": m.MediaFile.original_path,
    "name": m.MediaFile.current_name,
    "date": m.MediaFile.rec_date,
    "status": m.MediaFile.status,
    "updated": m.MediaFile.updated_at,
    "category": category_expr,
}


@dataclass
class FileFilter:
    q: str = ""
    status: str = DEFAULT_STATUS
    kind: str = ""
    category: str = ""
    folder: str = ""
    audio: str = ""  # "poor": only recordings marked poor audio
    sort: str = "path"
    desc: bool = False
    size: int = PAGE_SIZE
    offset: int = 0  # rows already shown; Load more continues here
    limit: int = 0  # re-render this many rows from the top (used while polling)
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_params(
        cls, params: Any, default_status: str = DEFAULT_STATUS, default_size: int = PAGE_SIZE
    ) -> FileFilter:
        def get(name: str, default: str = "") -> str:
            return (params.get(name) or default).strip()

        def number(name: str) -> int:
            try:
                return max(0, min(int(get(name, "0")), MAX_SHOWN))
            except ValueError:
                return 0

        size = number("size")
        sort = get("sort", "path")
        return cls(
            q=get("q"),
            status=LEGACY_STATUS.get(get("status", default_status), get("status", default_status)),
            kind=get("kind"),
            category=get("category"),
            folder=get("folder"),
            audio="poor" if get("audio") == "poor" else "",
            sort=sort if sort in SORTS else "path",
            desc=get("desc") in ("1", "true", "on"),
            size=size if size in PAGE_SIZES else default_size,
            offset=number("offset"),
            limit=number("limit"),
        )

    def query_args(self, **overrides: Any) -> dict[str, Any]:
        args = {
            "q": self.q,
            "status": self.status,
            "kind": self.kind,
            "category": self.category,
            "folder": self.folder,
            "audio": self.audio,
            "sort": self.sort,
            "desc": "1" if self.desc else "",
            "size": self.size,
        }
        args.update(overrides)
        return {k: v for k, v in args.items() if v not in ("", None)}

    def apply(self, stmt: Select) -> Select:
        if self.q:
            like = f"%{self.q}%"
            stmt = stmt.where(
                or_(
                    m.MediaFile.original_path.ilike(like),
                    m.MediaFile.current_name.ilike(like),
                    m.MediaFile.title.ilike(like),
                    m.MediaFile.location.ilike(like),
                    _proposal("new_name").ilike(like),
                    _proposal("what").ilike(like),
                    _proposal("where").ilike(like),
                )
            )
        if self.status == "__all":
            pass
        elif self.status == "__review":
            stmt = stmt.where(m.MediaFile.status.like("% Review"))
        elif self.status == "__failed":
            stmt = stmt.where(m.MediaFile.status.like("% Failed"))
        elif self.status:
            stmt = stmt.where(m.MediaFile.status == self.status)
        if self.kind:
            stmt = stmt.where(m.MediaFile.kind == self.kind)
        if self.category:
            stmt = stmt.where(category_expr == self.category)
        if self.audio:
            stmt = stmt.where(m.MediaFile.meta["audio_quality"]["poor"].as_boolean().is_(True))
        if self.folder:
            stmt = stmt.where(m.MediaFile.original_path.like(f"{self.folder.rstrip('/')}/%"))
        return stmt


def list_files(session: Session, flt: FileFilter) -> tuple[list[m.MediaFile], int]:
    base = flt.apply(select(m.MediaFile).where(TOP_LEVEL))
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    column = SORTS[flt.sort]
    order = [column.desc() if flt.desc else column.asc(), m.MediaFile.id]
    rows = session.scalars(
        base.order_by(*order).offset(flt.offset).limit(flt.limit or flt.size)
    ).all()
    return list(rows), total


def matching_ids(session: Session, flt: FileFilter) -> list[int]:
    stmt = flt.apply(select(m.MediaFile.id).where(TOP_LEVEL))
    return list(session.scalars(stmt))


def all_statuses(present: dict[str, int] | None = None) -> list[str]:
    """Every status a file can have, in the order of the status guide (SPEC.md section 7).

    Per-tool statuses are listed for the pipeline tools that are built; a status in the
    database that is not in this list (an older tool name) is added at the end.
    """
    from mam.manager.tools import PIPELINE_ORDER, TOOLS

    ordered = ["Not processed", QUEUED, PROCESSING]
    for name in PIPELINE_ORDER:
        if name == "mp3-maker" and name in TOOLS:  # sets no status itself; its new MP3 has one
            ordered.append(f"{TOOLS[name].label} Done")
            continue
        if name in TOOLS and TOOLS[name].sets_status:
            label = TOOLS[name].label
            if name == "kirtan-splitter":  # it says what it found instead of "Done"
                ordered += [*SPLITTER_STATUSES, f"{label} Review", f"{label} Failed"]
                continue
            ordered += [f"{label} {state}" for state in ("Done", "Review", "Failed")]
    ordered += ["Skipped", "Excluded", "Deleted", "Corrupted", "Processing complete"]
    return ordered + sorted(set(present or {}) - set(ordered))


def facet_values(session: Session) -> dict[str, Any]:
    statuses = session.execute(
        select(m.MediaFile.status, func.count(m.MediaFile.id))
        .where(TOP_LEVEL)
        .group_by(m.MediaFile.status)
        .order_by(m.MediaFile.status)
    ).all()
    categories = session.scalars(
        select(category_expr)
        .where(TOP_LEVEL, category_expr.is_not(None))
        .distinct()
        .order_by(category_expr)
    )
    counts = dict(statuses)
    return {
        "statuses": [(s, counts.get(s, 0)) for s in all_statuses(counts)],
        "categories": list(categories),
        "review": sum(n for s, n in counts.items() if s.endswith(" Review")),
        "failed": sum(n for s, n in counts.items() if s.endswith(" Failed")),
        "all": sum(counts.values()),
    }


def counts(session: Session) -> dict[str, int]:
    def count(*where: Any) -> int:
        return session.scalar(select(func.count(m.MediaFile.id)).where(*where)) or 0

    active = session.scalar(
        select(func.count(m.Job.id)).where(m.Job.state.in_(("queued", "running")))
    )
    return {
        "files": count(TOP_LEVEL),
        "review": count(m.MediaFile.status.like("% Review")),
        "failed": count(m.MediaFile.status.like("% Failed")),
        "jobs": active or 0,
    }


_SHORT_STEPS = (
    ("Measuring and adjusting", "Loudness"),
    ("Transcribing: preparing", "Preparing audio"),
    ("Looking for the verse", "Verse check"),
    ("Listening to the end for", "Listening"),
    ("Listening", "Listening"),
    ("Cutting", "Cutting"),
    ("Keeping the untrimmed", "Keeping a copy"),
    ("Raising the audience", "Raising audience"),
    ("Identifying the speakers", "Speakers"),
    ("Downloading the speaker", "Downloading model"),
    ("Measuring the passages", "Measuring"),
    ("Checking the new", "Checking"),
    ("Checking the loudness", "Checking loudness"),
    ("Checking the untrimmed", "Checking"),
    ("Correcting the loudness", "Loudness"),
    ("Replacing the copy", "Replacing"),
    ("Putting the untrimmed", "Restoring"),
    ("Saving", "Saving"),
    ("Reading the name", "Reading"),
    ("Copying", "Copying"),
    ("Moving", "Moving"),
    ("Working out", "Naming"),
    ("Writing the ID3", "Tags"),
    ("Writing the Baserow", "Baserow"),
)


def short_step(step: str | None) -> str:
    """The step of a running job in a few words for the file list ("Transcribing 3/14")."""
    if not step:
        return "Working"
    match = re.match(r"Transcribing: part (\d+) of (\d+)", step)
    if match:
        return f"Transcribing {match.group(1)}/{match.group(2)}"
    match = re.match(r"Listening to the (opening|end) (\d+)/(\d+)", step)
    if match:
        return f"{match.group(1).title()} {match.group(2)}/{match.group(3)}"
    for prefix, short in _SHORT_STEPS:
        if step.startswith(prefix):
            return short
    return step if len(step) <= 20 else step[:19].rstrip() + "…"


def active_jobs(session: Session) -> dict[int, dict[str, Any]]:
    """The job each file is waiting for or busy with now: {file id: details for the file list}."""
    from mam.manager.tools import TOOLS

    out: dict[int, dict[str, Any]] = {}
    jobs = session.scalars(
        select(m.Job)
        .where(m.Job.state.in_(("queued", "running")), m.Job.media_file_id.is_not(None))
        .order_by(m.Job.id)
    )
    for job in jobs:
        label = TOOLS[job.tool].label if job.tool in TOOLS else job.tool
        running = job.state == "running"
        if job.media_file_id in out and out[job.media_file_id]["running"] and not running:
            continue
        step = job.step if running else "Waiting in the queue"
        percent = round(job.progress * 100) if running and job.progress is not None else None
        text = f"{label}: {step or 'Working'}" + (f" ({percent}%)" if percent is not None else "")
        short = short_step(step) if running else "Queued"
        out[job.media_file_id] = {
            "job": job.id,
            "tool": label,
            "running": running,
            "step": step,
            "percent": percent,
            "text": text,
            "short": short,
        }
    return out


ACTIVITY_LINES = 3  # running jobs named in the live message; the rest is counted


def activity(session: Session) -> dict[str, Any]:
    """What the queue is doing now, for the live message: "<Tool>: <step>" for the running
    jobs, and how many wait."""
    from mam.manager.tools import TOOLS

    jobs = session.scalars(
        select(m.Job)
        .where(m.Job.state.in_(("queued", "running")))
        .order_by(m.Job.started_at, m.Job.id)
    ).all()
    running = [job for job in jobs if job.state == "running"]
    lines = []
    for job in running[:ACTIVITY_LINES]:
        label = TOOLS[job.tool].label if job.tool in TOOLS else job.tool
        step = job.step or "Working"
        if not step[1:2].isupper():  # "Writing the tags" reads on after the tool's name
            step = step[0].lower() + step[1:]
        text = f"{label}{' (preview)' if job.dry_run else ''}: {step}"
        if job.progress is not None:
            text += f" ({round(job.progress * 100)}%)"
        record = session.get(m.MediaFile, job.media_file_id) if job.media_file_id else None
        name = None
        if record is not None:
            name = record.current_name or Path(record.original_path or "").name
        lines.append({"text": text, "file": name})
    return {
        "running": lines,
        "more": len(running) - len(lines),
        "waiting": len(jobs) - len(running),
    }


VIEW_LABELS = {"__all": "All files", "__review": "Review", "__failed": "Failed"}


def status_choices(counts: dict[str, int] | None = None) -> list[tuple[str, str, str]]:
    """The Status choices as (value, label, group): the views, then every single status.

    Used by the file list filter and by the default status on the Settings page.
    """
    return [(v, VIEW_LABELS[v], "") for v in VIEWS] + [
        (s, s, "One status") for s in all_statuses(counts)
    ]
