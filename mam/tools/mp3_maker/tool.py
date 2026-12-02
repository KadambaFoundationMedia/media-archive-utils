"""MP3 maker job (decided 2026-12-02, SPEC.md section 2 "WAV masters").

The Renamer only renames, so a recording that exists only as a WAV is renamed as a WAV. This
step comes right after it in the pipeline: the processed WAV stays as the **master** and the MP3
(CBR 320 kbps) is made next to it with the same base name. From then on the MP3 is the
recording (`processed_path`), the WAV its master (`meta["master"]`, `generated`), and the
Renamer is queued once to tag the MP3 and write both locations to the Baserow row.

A file that is not a WAV, or whose WAV has an MP3 twin, needs nothing: the step reports that
and lets the pipeline go on.
"""

from __future__ import annotations

import logging
from pathlib import Path

from mam.errors import MamError
from mam.helpers import master as masters
from mam.helpers.audio_optimizer import probe
from mam.helpers.local_db.hashing import fingerprint, sha256
from mam.helpers.progress import report
from mam.manager.tools import JobContext, ToolOutcome

log = logging.getLogger(__name__)
TOOL = "mp3-maker"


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
    if ctx.dry_run:
        return ToolOutcome(
            "info", f"Would keep {processed.name} as the master and make {mp3.name} (320 kbps)"
        )

    ctx.session.commit()  # encoding takes a while; do not hold the database
    report("Making the MP3 from the WAV (320 kbps)", 0.1)
    masters.encode_mp3(processed, mp3, dry_run=False, settings=settings)
    wrote = probe(mp3).duration
    master_length = probe(processed).duration
    if abs(wrote - master_length) > masters.DURATION_MARGIN_S:
        mp3.unlink(missing_ok=True)
        raise MamError(
            f"The MP3 is {wrote:.1f} s but the WAV is {master_length:.1f} s; it was removed"
        )

    masters.set_master(record, processed, generated=True)
    stat = mp3.stat()
    record.processed_path = str(mp3)
    record.current_name = mp3.name
    record.size, record.mtime = stat.st_size, stat.st_mtime
    record.fingerprint = fingerprint(mp3)
    record.sha256 = sha256(mp3)
    ctx.session.commit()

    # The Renamer tags the MP3 and writes audio_file_location and audio_wav_location.
    from mam.manager.queue import enqueue

    enqueue(ctx.session, "renamer", [record.id], dry_run=False, params={"keep_status": True})
    return ToolOutcome(
        "info",
        f"Kept {processed.name} as the master and made {mp3.name} (320 kbps)",
        {"continue_pipeline": True, "made": True, "mp3": str(mp3), "master": str(processed)},
    )
