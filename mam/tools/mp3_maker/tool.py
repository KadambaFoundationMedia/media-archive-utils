"""MP3 maker job (decided 2026-12-02, SPEC.md section 2 "WAV masters").

The Renamer only renames, so a recording that exists only as a WAV is renamed as a WAV. This
step comes right after it in the pipeline: the processed WAV stays as the **master** and the MP3
(CBR 320 kbps) is made next to it with the same base name. From then on the MP3 becomes
a file of its own (derivation `mp3`, with the WAV's values and Baserow row), the WAV record its
master (`meta["master"]` on the MP3, `master_of` on the WAV, status Skipped), and the Renamer is
queued once to tag the MP3 and write both locations to the Baserow row.

A file that is not a WAV, or whose WAV has an MP3 twin, needs nothing: the step reports that
and lets the pipeline go on.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from sqlalchemy import select

from mam.errors import CorruptedMedia, MamError
from mam.helpers import master as masters
from mam.helpers import wav_repair
from mam.helpers.audio_optimizer import probe
from mam.helpers.local_db import models as m
from mam.helpers.local_db.hashing import fingerprint, sha256
from mam.helpers.local_db.repo import record_event, set_status
from mam.helpers.progress import report
from mam.manager.tools import JobContext, ToolOutcome

log = logging.getLogger(__name__)
TOOL = "mp3-maker"
CONVERT_DONE = "Convert to MP3 Done"


def _nothing(summary: str) -> ToolOutcome:
    return ToolOutcome("info", summary, {"continue_pipeline": True, "made": False})


def run_mp3_maker(ctx: JobContext) -> ToolOutcome:
    record, settings = ctx.media_file, ctx.settings
    if record is None:
        raise MamError("The MP3 maker needs a file")
    if record.kind != "audio":
        return _nothing("Not an audio file; no MP3 needed")
    if masters.master_info(record):
        return _nothing("Already has a WAV master; the MP3 is the recording")
    if (record.meta or {}).get("master_of"):
        # noted as the master of an MP3 but maybe never placed next to it: finish that now
        from mam.tools.renamer.tool import follow_twin

        outcome = follow_twin(ctx, record)
        return ToolOutcome(
            "info", outcome.summary, {"continue_pipeline": True, "made": False, **outcome.data}
        )
    processed = Path(record.processed_path) if record.processed_path else None
    if processed is None or not processed.exists() or not masters.is_wav(processed):
        return _nothing("Not a WAV recording; no MP3 needed")
    if not any(processed.resolve().is_relative_to(r.resolve()) for r in settings.managed_roots):
        raise MamError(f"Refusing to write next to {processed}: it is not a processed copy")

    mp3 = processed.with_suffix(".mp3")
    if mp3.exists():
        raise MamError(f"{mp3.name} already exists; the MP3 was not made")
    diag = wav_repair.diagnose(processed, readable=_readable(processed))
    if ctx.dry_run:
        fix = (
            f"Would repair the damaged WAV ({diag.summary()}), then " if diag.damaged else "Would "
        )
        return ToolOutcome(
            "info",
            f"{fix}keep {processed.name} as the master and make {mp3.name} (320 kbps)",
        )
    if diag.damaged:
        report("Repairing the damaged WAV", 0.05)
        _repair(ctx, record, processed, diag)

    ctx.session.commit()  # encoding takes a while; do not hold the database
    report("Converting to MP3", 0.1)
    masters.encode_mp3(processed, mp3, dry_run=False, settings=settings)
    wrote = probe(mp3).duration
    master_length = probe(processed).duration
    if abs(wrote - master_length) > masters.DURATION_MARGIN_S:
        mp3.unlink(missing_ok=True)
        raise MamError(
            f"The MP3 is {wrote:.1f} s but the WAV is {master_length:.1f} s; it was removed"
        )

    try:
        mp3_id = _new_recording(ctx, record, processed, mp3)
        ctx.session.commit()
    except Exception:
        # a failed job must not leave the MP3 behind: a retry would stop at "already exists"
        ctx.session.rollback()
        mp3.unlink(missing_ok=True)
        raise

    # The Renamer tags the MP3 and writes audio_file_location and audio_wav_location; in a
    # pipeline the MP3's own row goes on with the next tool (the WAV row is finished).
    from mam.manager.queue import enqueue
    from mam.manager.tools import next_in_pipeline

    enqueue(ctx.session, "renamer", [mp3_id], dry_run=False, params={"keep_status": True})
    job = ctx.session.get(m.Job, ctx.job_id)
    following = next_in_pipeline(TOOL) if job is not None and job.pipeline else None
    if following:
        enqueue(ctx.session, following, [mp3_id], dry_run=False, pipeline=True)
    return ToolOutcome(
        "skipped",
        f"Kept {processed.name} as the master and made {mp3.name} (320 kbps) as its own file",
        {"made": True, "mp3": str(mp3), "master": str(processed), "mp3_file_id": mp3_id},
        status="Skipped",
    )


def _readable(path: Path) -> bool:
    try:
        probe(path)
    except CorruptedMedia:
        return False
    return True


def repair_dir(settings) -> Path:
    return settings.work_dir / "wav-repair"


def _repair(ctx: JobContext, record: m.MediaFile, processed: Path, diag) -> None:
    """Replace the damaged processed copy by a repaired one (decided 2026-12-06). The damaged
    copy is kept in the work folder first, so nothing is lost; the original is never touched."""
    settings = ctx.settings
    kept = repair_dir(settings) / f"{record.id}-{processed.stat().st_size}-damaged.wav"
    kept.parent.mkdir(parents=True, exist_ok=True)
    if kept.exists():
        kept.unlink()
    shutil.move(str(processed), str(kept))
    try:
        wav_repair.write_repaired(kept, processed, diag)
        info = probe(processed)
        if abs(info.duration - diag.duration_s) > masters.DURATION_MARGIN_S:
            raise MamError(
                f"The repaired WAV is {info.duration:.1f} s, expected {diag.duration_s:.1f} s"
            )
    except Exception:
        processed.unlink(missing_ok=True)
        shutil.move(str(kept), str(processed))  # put the damaged copy back
        raise
    stat = processed.stat()
    record.size, record.mtime = stat.st_size, stat.st_mtime
    record.fingerprint, record.sha256 = fingerprint(processed), sha256(processed)
    record.meta = {
        **(record.meta or {}),
        "wav_repair": {
            "kind": diag.kind,
            "damaged_copy": str(kept),
            "lead_removed_s": round(diag.lead_s, 1),
            "format": [diag.rate, diag.channels, diag.bits],
            "format_source": diag.format_source,
        },
    }
    record_event(
        ctx.session, action="repair_wav", tool=TOOL, dry_run=False, media_file_id=record.id,
        src=kept, dst=processed, detail=record.meta["wav_repair"],
    )  # fmt: skip
    log.info("Repaired %s: %s", processed.name, diag.summary())


def _free_original_path(session, wav_original: Path) -> str:
    """The virtual import path of the MP3 (its WAV's, with `.mp3`), so the file list groups it
    in the same folder. Nothing exists there; it only has to be unique."""
    stem, n = wav_original.stem, 0
    while True:
        name = f"{stem}.mp3" if n == 0 else f"{stem}-mp3-{n + 1}.mp3"
        candidate = str(wav_original.with_name(name))
        taken = session.scalar(select(m.MediaFile.id).where(m.MediaFile.original_path == candidate))
        if taken is None and not Path(candidate).exists():
            return candidate
        n += 1


def _new_recording(ctx: JobContext, wav: m.MediaFile, wav_path: Path, mp3: Path) -> int:
    """The MP3 becomes a file of its own (decided 2026-12-02): it takes the WAV's name evidence,
    values and Baserow row; the WAV record becomes its master and is finished."""
    session = ctx.session
    stat = mp3.stat()
    meta = dict(wav.meta or {})
    confirmed = dict(meta.get("confirmed") or {})
    confirmed.pop("final_name", None)  # the new name differs: the Renamer must run through
    new_meta = {k: v for k, v in meta.items() if k in ("proposal", "recording_kind", "evidence")}
    if confirmed:
        new_meta["confirmed"] = confirmed
    new_meta["virtual_original"] = True
    record = m.MediaFile(
        fingerprint=fingerprint(mp3),
        sha256=sha256(mp3),
        size=stat.st_size,
        mtime=stat.st_mtime,
        kind="audio",
        original_path=_free_original_path(session, Path(wav.original_path)),
        processed_path=str(mp3),
        current_name=mp3.name,
        derivation="mp3",
        baserow_row_id=wav.baserow_row_id,
        rec_date=wav.rec_date,
        title=wav.title,
        location=wav.location,
        category=wav.category,
        meta=new_meta,
    )
    session.add(record)
    session.flush()
    masters.set_master(record, wav_path, generated=True)
    # through the history, so a stopped job can restore it
    # the status names the tool that was run (decided 2026-12-06), not the Renamer that follows
    set_status(session, record, CONVERT_DONE, TOOL, f"made from {wav_path.name}")
    wav.baserow_row_id = None  # the row belongs to the MP3 now
    wav.meta = {**meta, "master_of": record.id}
    set_status(session, wav, "Skipped", TOOL, f"kept as the WAV master of {mp3.name}")
    return record.id
