"""Kirtan splitter job: listen (no transcript), find the boundary, cut, name, flag when unsure."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.config import Settings, get_settings
from mam.errors import JobCancelled, MamError
from mam.helpers import master as masters
from mam.helpers.audio_optimizer import probe, stream_cut
from mam.helpers.audio_optimizer.formats import real_suffix
from mam.helpers.file_organizer import FileOrganizer
from mam.helpers.file_organizer.organizer import assert_writable
from mam.helpers.local_db import models as m
from mam.helpers.local_db.hashing import fingerprint, sha256
from mam.helpers.local_db.repo import record_event, register_derived, set_status
from mam.helpers.progress import check_cancelled, report, uninterruptible
from mam.helpers.timecode import parse_time
from mam.manager.tools import JobContext, ToolOutcome
from mam.statuses import SPLITTER_CLASS, SPLITTER_KIRTAN, SPLITTER_NOT_SPLIT, SPLITTER_SPLIT
from mam.tools.kirtan_splitter import phrases
from mam.tools.kirtan_splitter.audio import extract_audio
from mam.tools.kirtan_splitter.detect import Decision, detect, format_time
from mam.tools.kirtan_splitter.features import Analysis, analyse_audio
from mam.tools.renamer.titles import kirtan_tail, kirtan_title

log = logging.getLogger(__name__)
TOOL = "kirtan-splitter"
TOLERANCE_S = 1.5  # SPEC.md section 9


# --------------------------------------------------------------------- the job
def _processed_root(settings: Settings) -> Path:
    return settings.media_processed_files_path.resolve()


def _in_processed(path: Path, settings: Settings) -> bool:
    return any(root in path.resolve().parents for root in settings.managed_roots)


def combined_source(record: m.MediaFile, *, dry_run: bool = False) -> Path:
    """The renamed copy. A dry run may read the original, since it writes nothing."""
    path = Path(record.processed_path) if record.processed_path else None
    if path is not None and path.exists():
        return path
    if dry_run and record.original_path and Path(record.original_path).exists():
        return Path(record.original_path)
    raise MamError("Run the Renamer first: the splitter works on the renamed copy")


_executor: ProcessPoolExecutor | None = None


def run_analysis(
    audio: Path, duration: float, settings: Settings, early_stop: bool | None = None
) -> Analysis:
    """The audio analysis, in a separate process so that several files run truly in parallel.

    The speech model is a Python loop: threads of one process stop scaling at about 3 (2.6x
    with 8 on a 10-core Mac), separate processes reach 5.3x with 8.
    """
    global _executor
    if early_stop is None:
        early_stop = settings.analysis_early_stop
    if not settings.analysis_in_processes:
        return analyse_audio(audio, duration, early_stop)
    if _executor is None:
        # `spawn` is the same on macOS, Windows and Linux, and starts clean without our threads
        _executor = ProcessPoolExecutor(
            max_workers=max(1, settings.workers_cpu), mp_context=get_context("spawn")
        )
    future = _executor.submit(analyse_audio, audio, duration, early_stop)
    while True:
        try:
            return future.result(timeout=0.5)
        except TimeoutError:
            try:
                check_cancelled()  # the Stop button: leave at once (the other process finishes)
            except JobCancelled:
                future.cancel()
                raise


def analyse(
    record: m.MediaFile, audio: Path, settings: Settings | None = None
) -> tuple[Decision, float]:
    """Local audio analysis (no transcript). Returns (decision, duration)."""
    info = probe(audio)
    mantra = phrases.RADHA_MADHAVA  # the one kirtan sung in full before a class (2026-11-24)
    settings = settings or get_settings()
    plausible = (settings.kirtan_min_minutes * 60.0, settings.kirtan_max_minutes * 60.0)
    found = run_analysis(audio, info.duration, settings)
    decision = detect(found.speech, info.duration, found.silences, mantra, found.sound, plausible)
    if not found.complete:
        if decision.mode == "split" and decision.sure:
            decision.features["analysed_seconds"] = len(found.speech)  # the rest cannot matter
        else:  # not clear-cut: analyse the whole recording, so a review has all the evidence
            found = run_analysis(audio, info.duration, settings, early_stop=False)
            decision = detect(
                found.speech, info.duration, found.silences, mantra, found.sound, plausible
            )
    return decision, info.duration


def run_kirtan_splitter(ctx: JobContext) -> ToolOutcome:
    record, settings = ctx.media_file, ctx.settings
    if record is None:
        raise MamError("The kirtan splitter needs a file")
    if masters.is_master_record(record):
        return ToolOutcome("skipped", masters.MASTER_SKIP, {})
    src = combined_source(record, dry_run=ctx.dry_run)
    work_audio = src
    if record.kind == "video":
        # Video first (SPECS.md): the audio is saved as mp3 in its original quality.
        stem = (settings.work_dir / "split" if ctx.dry_run else src.parent) / src.stem
        work_audio = extract_audio(src, stem, dry_run=False)
    ctx.session.commit()  # the analysis takes a while; do not hold the database
    report("Listening to the recording (music or speech)", 0.1)
    try:
        decision, duration = analyse(record, work_audio, settings)
    finally:
        if ctx.dry_run and work_audio != src:
            work_audio.unlink(missing_ok=True)
    data = {**decision.to_dict(), "duration": duration}
    summary = describe(decision)

    if ctx.dry_run:
        return ToolOutcome("info", f"Would: {summary}", data)

    meta = dict(record.meta or {})
    meta["splitter"] = {"proposal": data, "audio": str(work_audio)}
    record.meta = meta
    if not decision.sure:
        reason = "\n".join(decision.reasons)
        _open_review(ctx.session, record, data, reason, decision.score, False)
        return ToolOutcome(
            "review", f"{summary} (score {decision.score:.2f}, needs a review)", data
        )
    if decision.mode == "class_only":  # no kirtan to split: the class itself goes on
        return ToolOutcome(
            "skipped", summary, {**data, "continue_pipeline": True}, status=SPLITTER_CLASS
        )
    if decision.mode == "kirtan_only":
        mark_kirtan_recording(ctx.session, record)
        return ToolOutcome("skipped", summary, data, status=SPLITTER_KIRTAN)
    report("Cutting the recording", 0.9)
    result = apply_split(ctx.session, record, work_audio, data, settings, dry_run=False)
    return ToolOutcome(
        "done", f"{summary} {result['summary']}", {**data, **result}, status=SPLITTER_SPLIT
    )


def mark_kirtan_recording(session: Session, record: m.MediaFile) -> None:
    """A recording that is singing throughout is a kirtan, not a class (decided 2026-11-23).

    It is marked, and the Renamer is queued to move its copy to the Kirtan folder: the name may
    say Radhastami or Nrsimha-caturdasi, but only classes go in those folders. The file keeps
    the splitter's status when the Renamer is done."""
    meta = dict(record.meta or {})
    meta["recording_kind"] = "kirtan"
    record.meta = meta
    if record.original_path:
        from mam.manager.queue import enqueue

        enqueue(session, "renamer", [record.id], dry_run=False, params={"keep_status": True})


def describe(d: Decision) -> str:
    if d.mode == "split" and d.split_at is not None:
        return f"{d.mantra} until {format_time(d.split_at)}, then the class (score {d.score:.2f})."
    if d.mode == "kirtan_only":
        return "Singing throughout: kirtan recording, not split."
    if d.mode == "class_only":
        return "No kirtan before the class: not split."
    return "Could not decide: " + (d.reasons[0] if d.reasons else "unclear.")


def _open_review(
    session: Session,
    record: m.MediaFile,
    data: dict[str, Any],
    reason: str,
    score: float,
    spot_check: bool,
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
            proposal=data,
            features=data.get("features"),
            score=score,
            spot_check=spot_check,
        )
    )


# --------------------------------------------------------------------- naming
def kirtan_name(parent_name: str, proposal: dict[str, Any] | None, mantra: str, ext: str) -> str:
    """The kirtan keeps the date and place of the recording; its WHAT is the mantra type."""
    from mam.tools.renamer.naming import build_name

    if proposal and proposal.get("when"):
        return build_name(proposal["when"], mantra, proposal.get("where"), ext)
    parts = Path(parent_name).stem.split("_")
    when = (
        parts[0]
        if parts and re.fullmatch(r"[\dYMD]{4}-[\dMD]{2}-[\dMD]{2}", parts[0])
        else "YYYY-MM-DD"
    )
    return build_name(when, mantra, None, ext)


# ----------------------------------------------------------------- the split
def apply_split(
    session: Session,
    record: m.MediaFile,
    audio: Path,
    decision: dict[str, Any],
    settings: Settings,
    *,
    dry_run: bool,
    operator: str | None = None,
    span: tuple[float, float] = (0.9, 1.0),
    decided: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Cut `audio` at `decision['split_at']` into a kirtan file and the class file.

    The kirtan goes to its category folder; the class replaces the combined processed copy
    (which is a copy, never the original) and keeps its row. The kirtan gets a new row.
    `span` is the part of the job's progress the cut takes. `decided` records an approval with
    the first commit after the files are written, so it can never be applied twice.
    """

    def at(fraction: float) -> float:
        return span[0] + (span[1] - span[0]) * fraction

    split_at = float(decision["split_at"])
    start = float(decision.get("kirtan_start") or 0.0)
    mantra = decision.get("mantra") or phrases.MAHA_MANTRA
    if not (start < split_at):
        raise MamError("The kirtan would be empty: the cut must be after its start")
    if not _in_processed(audio, settings):
        raise MamError(f"Refusing to cut {audio}: it is not a processed copy")
    duration = probe(audio).duration
    if split_at >= duration - 1:
        raise MamError("The cut is at the end of the recording; there is no class after it")

    ext = real_suffix(audio)
    proposal = (record.meta or {}).get("proposal")
    new_kirtan = kirtan_name(audio.name, proposal, mantra, ext)
    from mam.tools.renamer.knowledge import get_reference

    ref = get_reference()
    organizer = FileOrganizer(ref.matcher, settings)
    folder, match = organizer.target_folder(mantra)
    kirtan_dst = _free_name(folder, new_kirtan)
    class_dst = audio  # the class takes the place (and name) of the combined copy
    video = record.kind == "video"
    assert_writable(kirtan_dst, settings)

    master = None if video else masters.master_path(record)
    kirtan_master: Path | None = None
    class_master_tmp: Path | None = None
    try:
        if not dry_run:
            report("Cutting out the kirtan", at(0.1))
        cmds = stream_cut(audio, kirtan_dst, [(start, split_at)], dry_run=dry_run)
        if master is not None and not dry_run:
            # The WAV master is cut with the same times (decided 2026-12-02); the class master
            # is made beside the old one and takes its place once the class MP3 is cut.
            report("Cutting the WAV master", at(0.25))
            kirtan_master = masters.master_name(kirtan_dst)
            masters.cut_like(master, kirtan_master, [(start, split_at)])
            class_master_tmp = master.with_name(f".{master.stem}.class.wav")
            masters.cut_like(master, class_master_tmp, [(split_at, None)])
    except BaseException:  # also a stopped job: no kirtan file without a record
        if not dry_run:
            kirtan_dst.unlink(missing_ok=True)
            if kirtan_master is not None:
                kirtan_master.unlink(missing_ok=True)
            if class_master_tmp is not None:
                class_master_tmp.unlink(missing_ok=True)
        raise
    result: dict[str, Any] = {
        "kirtan_file": kirtan_dst.name,
        "class_file": class_dst.name,
        "commands": cmds,
    }
    if dry_run:
        result["summary"] = f"Would write {kirtan_dst.name} and {class_dst.name}."
        return result
    try:
        report("Cutting out the class", at(0.5))
        stream_cut(audio, class_dst, [(split_at, None)], dry_run=False)
    except BaseException:  # the combined copy is still whole: drop the kirtan cut too
        kirtan_dst.unlink(missing_ok=True)
        if kirtan_master is not None:
            kirtan_master.unlink(missing_ok=True)
        if class_master_tmp is not None:
            class_master_tmp.unlink(missing_ok=True)
        raise
    if master is not None and class_master_tmp is not None:
        class_master_tmp.replace(masters.master_name(class_dst))
        if master != masters.master_name(class_dst):
            master.unlink(missing_ok=True)
        masters.set_master(record, masters.master_name(class_dst), generated=False)
        result["master"] = masters.master_name(class_dst).name
    with uninterruptible():  # the files are written: the bookkeeping must finish
        report("Saving the kirtan and the class", at(0.8), safe_to_stop=False)
        return _register_split(
            session, record, audio, kirtan_dst, class_dst, split_at, start, mantra, match,
            operator, video, result, proposal, settings, decided,
        )  # fmt: skip


def _register_split(
    session, record, audio, kirtan_dst, class_dst, split_at, start, mantra, match, operator,
    video, result, proposal, settings, decided=None,
):  # fmt: skip
    record_event(
        session,
        action="split",
        tool=TOOL,
        dry_run=False,
        media_file_id=record.id,
        src=audio,
        dst=kirtan_dst,
        detail={"split_at": split_at, "kirtan_start": start, "operator": operator},
    )
    kirtan = register_derived(session, record, kirtan_dst, "kirtan")
    if masters.master_path_of(kirtan_dst) is not None:  # its WAV master, cut from the recording's
        masters.set_master(kirtan, masters.master_name(kirtan_dst), generated=False)
    kirtan.rec_date = record.rec_date
    tail = _title_tail(record, proposal)
    kirtan.title = kirtan_title(mantra, (proposal or {}).get("what"), tail)
    kirtan.meta = {**(kirtan.meta or {}), "title_tail": tail}
    kirtan.location = record.location
    kirtan.category = match.category.name if match else None
    kirtan.sha256 = sha256(kirtan_dst)
    set_status(
        session, kirtan, "Processing complete", TOOL, "kirtan file; later steps do not apply"
    )
    # The combined row becomes the class row.
    stat = class_dst.stat()
    class_id = record.id
    if video:  # the video copy stays as it is; the class audio becomes its own row
        class_rec = register_derived(session, record, class_dst, "class")
        class_rec.rec_date, class_rec.title = record.rec_date, record.title
        class_rec.location, class_rec.category = record.location, record.category
        class_rec.sha256 = sha256(class_dst)
        set_status(session, class_rec, SPLITTER_SPLIT, TOOL, "class audio of a video")
        class_id = class_rec.id
    else:
        record.size, record.mtime = stat.st_size, stat.st_mtime
        record.fingerprint = fingerprint(class_dst)
        record.sha256 = sha256(class_dst)
        record.current_name = class_dst.name
        record.processed_path = str(class_dst)
    meta = dict(record.meta or {})
    meta.pop("recording_kind", None)  # no longer a kirtan recording
    meta["split"] = {
        "kirtan_id": kirtan.id,
        "class_id": class_id,
        "kirtan_file": kirtan_dst.name,
        "kirtan_start": start,
        "split_at": split_at,
        "mantra": mantra,
        "operator": operator,
    }
    record.meta = meta
    if decided is not None:
        decided()
    # Baserow writes log through their own database session: release ours first (SQLite lock).
    session.commit()
    baserow = _write_kirtan_row(record, kirtan, kirtan_dst, mantra, proposal, settings)
    result.update(kirtan_id=kirtan.id, baserow=baserow)
    queued = _queue_class_name(session, record, proposal)
    if queued:
        result["renamer_queued"] = queued
    result["summary"] = f"Wrote {kirtan_dst.name} and kept {class_dst.name} as the class."
    return result


def _title_tail(record: m.MediaFile, proposal: dict[str, Any] | None) -> str:
    """What a split kirtan's title says while the class has no verse: the folder's event, else
    the date, and the place."""
    found = proposal or {}
    return kirtan_tail(
        found.get("when") or record.rec_date,
        found.get("place_name") or found.get("place"),
        found.get("event"),
    )


def _queue_class_name(
    session: Session, record: m.MediaFile, proposal: dict[str, Any] | None
) -> bool:
    """After a split the class is no longer a combination recording: ask the Renamer to drop
    a "with Radha Madhava" phrase from the WHAT (the splitter never renames itself)."""
    from mam.tools.renamer.knowledge import get_reference

    cleaned = phrases.without_combination((proposal or {}).get("what"), get_reference().matcher)
    if not cleaned or not record.original_path:
        return False
    from mam.manager.queue import enqueue

    evidence = {"what": cleaned, "source": TOOL}
    enqueue(
        session,
        "renamer",
        [record.id],
        dry_run=False,
        params={"evidence": evidence, "keep_status": True},
    )
    return True


def _free_name(folder: Path, name: str) -> Path:
    dst = folder / name
    n = 2
    while dst.exists():
        stem, dot, ext = name.rpartition(".")
        dst = folder / f"{stem}-{n}.{ext}"
        n += 1
    return dst


def _write_kirtan_row(
    record: m.MediaFile,
    kirtan: m.MediaFile,
    path: Path,
    mantra: str,
    proposal: dict[str, Any] | None,
    settings: Settings,
) -> dict[str, Any] | None:
    """New Baserow row for the kirtan (the class keeps the original row)."""
    if not proposal:
        return None
    from mam.tools.renamer.tool import write_baserow

    row = dict(proposal)
    row.update(
        what=mantra,
        title=kirtan.title,
        verse_tag=None,
        baserow_row_id=None,
        notes_text=None,
        category=kirtan.category,
        original_path=record.original_path or str(path),
    )
    result = write_baserow(kirtan, row, path, settings, dry_run=False)
    if result.get("row_id"):
        kirtan.baserow_row_id = result["row_id"]
    return result


# ------------------------------------------------------------------- reviews
def review_audio(record: m.MediaFile) -> Path:
    return Path((record.meta or {}).get("splitter", {}).get("audio") or combined_source(record))


def check_approval(session: Session, review: m.Review, split_at: str | None) -> float:
    """Refuse a cut that cannot be made. Quick, so the review page can say so at once.
    Returns the cut in seconds."""
    record = session.get(m.MediaFile, review.media_file_id)
    if not split_at:
        raise MamError("Enter the time where the kirtan ends")
    cut = parse_time(split_at)
    start = float(review.proposal.get("kirtan_start") or 0.0)
    if cut <= start:
        raise MamError("The kirtan would be empty: the cut must be after its start")
    if cut >= probe(review_audio(record)).duration - 1:
        raise MamError("The cut is at the end of the recording; there is no class after it")
    return cut


def run_split_approval(ctx: JobContext) -> ToolOutcome:
    """An approved Kirtan splitter review, cut in the background."""
    params = ctx.params
    review = ctx.session.get(m.Review, params["review_id"])
    if review is None or review.outcome != "pending":
        raise MamError("This review is already decided")
    message = decide_review(
        ctx.session,
        review,
        action="approve",
        split_at=params["split_at"],
        mantra=params.get("mantra"),
        operator=params["operator"],
        note=params.get("note"),
    )
    return ToolOutcome("done", message, {}, status=SPLITTER_SPLIT)


def decide_review(
    session: Session,
    review: m.Review,
    *,
    action: str,
    split_at: str | None,
    mantra: str | None,
    operator: str,
    note: str | None,
) -> str:
    """Approve with the (possibly edited) cut, or as 'do not split'. Returns the message."""
    settings = get_settings()
    record = session.get(m.MediaFile, review.media_file_id)
    proposal = review.proposal
    if action == "no_split":
        review.outcome = "edited" if proposal.get("mode") == "split" else "approved"
        review.final = {"mode": "no_split"}
        review.operator, review.note, review.decided_at = operator, note, datetime.now(UTC)
        mode = proposal.get("mode")
        if mode == "kirtan_only":
            mark_kirtan_recording(session, record)
            status = SPLITTER_KIRTAN
        else:
            status = SPLITTER_CLASS if mode == "class_only" else SPLITTER_NOT_SPLIT
        set_status(session, record, status, TOOL, f"not split (approved by {operator})")
        return "Approved: the recording is not split"
    cut = check_approval(session, review, split_at)
    audio = review_audio(record)
    decision = dict(proposal)
    decision.update(mode="split", split_at=cut, mantra=mantra or proposal.get("mantra"))
    if proposal.get("split_at") is None or proposal.get("mode") != "split":
        decision["kirtan_start"] = float(proposal.get("kirtan_start") or 0.0)
    moved = proposal.get("split_at") is None or abs(cut - float(proposal["split_at"])) > TOLERANCE_S

    def decided() -> None:
        changed = moved or decision["mantra"] != proposal.get("mantra")
        review.outcome = "edited" if changed else "approved"
        review.final = {"mode": "split", "split_at": cut, "mantra": decision["mantra"]}
        review.operator, review.note, review.decided_at = operator, note, datetime.now(UTC)
        set_status(session, record, SPLITTER_SPLIT, TOOL, f"split at {format_time(cut)}")

    result = apply_split(
        session, record, audio, decision, settings, dry_run=False, operator=operator,
        span=(0.0, 1.0), decided=decided,
    )  # fmt: skip
    return f"Approved and split at {format_time(cut)}: {result['summary']}"
