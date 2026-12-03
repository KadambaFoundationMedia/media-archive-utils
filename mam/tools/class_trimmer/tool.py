"""Class trimmer job: find the sections, snap the cuts into silences, trim by stream copy.

Decided with Edwin 2026-11-30 (SPEC.md section 4, Class-trimmer):
- Step two (audience-question gain, one re-encode, loudness checked afterwards) runs with the trim.
- It cuts on its own when the verse announcement, the chanting and the translation are all
  found; anything else goes to `Class-trimmer Review`, where the sections can be edited.
- The trimmed class replaces the processed copy (same name, row and place). The untrimmed copy
  is kept in the work folder so the trim can be undone.
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.config import Settings, get_settings
from mam.errors import CorruptedMedia, MamError
from mam.helpers import master as masters
from mam.helpers.audio_optimizer import measure, normalize_whole, probe, stream_cut, verify_decode
from mam.helpers.audio_optimizer.intervals import Interval, apply_gains, decode_mono
from mam.helpers.file_organizer.organizer import assert_writable
from mam.helpers.local_db import models as m
from mam.helpers.local_db.hashing import fingerprint, sha256
from mam.helpers.local_db.repo import record_event, set_status
from mam.helpers.progress import report, uninterruptible
from mam.helpers.timecode import parse_time
from mam.helpers.transcriber import (
    Transcript,
    load_transcript,
    save_transcript,
    transcript_file,
    write_srt,
)
from mam.helpers.transcriber.unclear import marked_transcript
from mam.helpers.vedabase import VedabaseClient, Verse
from mam.manager.tools import JobContext, ToolOutcome
from mam.tools.class_discoverer.tool import filename_verse, not_a_class
from mam.tools.class_trimmer import anchors, focus, listen
from mam.tools.class_trimmer.audience import RAMP_S, AudiencePlan, plan_gain
from mam.tools.class_trimmer.sections import (
    LABELS,
    Detection,
    Section,
    detect_sections,
    keep_ranges,
    remap_segments,
    validate,
)

log = logging.getLogger(__name__)
TOOL = "class-trimmer"
SNAP_S = 1.5  # a cut is moved into a silence at most this far
VOICE_END_S = 600.0  # the voice model listens to this much of the end


def format_time(seconds: float) -> str:
    ms = round(seconds * 1000)
    h, ms = divmod(ms, 3_600_000)
    minutes, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{minutes:02d}:{s:02d}.{ms:03d}"


# ------------------------------------------------------------------ the input
def source_audio(record: m.MediaFile, *, dry_run: bool) -> Path:
    path = Path(record.processed_path) if record.processed_path else None
    if path is not None and path.exists():
        return path
    if dry_run and record.original_path and Path(record.original_path).exists():
        return Path(record.original_path)
    raise MamError("Run the Renamer first: the class trimmer works on the renamed copy")


def snap(t: float, silences: list[tuple[float, float]], limit: float) -> float:
    """Move a cut into the middle of the nearest silence within `limit` seconds."""
    best, distance = t, limit + 1.0
    for a, b in silences:
        if a <= t <= b:
            return (a + b) / 2 if (b - a) < 2 * SNAP_S else min(max(t, a + 0.3), b - 0.3)
        d = min(abs(a - t), abs(b - t))
        if d < distance and d <= limit:
            best, distance = (a + b) / 2, d
    return best


def snap_sections(sections: list[Section], silences: list[tuple[float, float]]) -> list[Section]:
    """Move every boundary between a kept and a trimmed section into a silence."""
    ordered = sorted(sections, key=lambda s: s.start)
    for a, b in zip(ordered, ordered[1:], strict=False):
        if abs(a.end - b.start) < 0.001 and a.keep != b.keep:
            cut = snap(a.end, silences, SNAP_S)
            cut = min(max(cut, a.start + 0.1), b.end - 0.1)
            a.end = b.start = cut
    return ordered


def load_verses(settings: Settings, record: m.MediaFile) -> list[Verse] | None:
    """The first and last verse page of the class's verse (cached; none when it has none)."""
    ref = filename_verse(record)
    if ref is None:
        return None
    client = VedabaseClient(settings)
    verses = ref.verses()
    pages = [client.fetch(v) for v in {verses[0], verses[-1]}]
    return [p for p in pages if p is not None] or None


def discovered(record: m.MediaFile) -> dict[str, Any]:
    return (record.meta or {}).get("class_discoverer") or {}


def listened(
    audio: Path,
    spans: list[tuple[float, float]],
    wanted: list[tuple[float, float]] | None,
    settings: Settings,
    language: str,
    sha: str,
) -> list[listen.Heard]:
    """The short-piece listening within `spans` (all of it, or the `wanted` stretches), kept in
    the work folder: a dry run and a run listen once, and a piece is never transcribed twice."""
    path = settings.work_dir / "class-trimmer" / "heard" / f"{sha}.json"
    asked = {
        "spans": [[round(a, 1), round(b, 1)] for a, b in spans],
        "language": language,
        "wanted": None if wanted is None else [[round(a, 1), round(b, 1)] for a, b in wanted],
    }
    results = []
    if path.exists():
        results = json.loads(path.read_text(encoding="utf-8")).get("results", [])
    known: dict = {}
    for kept in results:
        before = [listen.Heard.from_dict(h) for h in kept["heard"]]
        if kept["asked"] == asked:
            return before
        if kept["asked"]["language"] == language:
            known.update(listen.known_pieces(before))
    heard = listen.listen(audio, spans, settings, language, wanted=wanted, known=known)
    path.parent.mkdir(parents=True, exist_ok=True)
    results.append({"asked": asked, "heard": [h.to_dict() for h in heard]})
    path.write_text(json.dumps({"results": results}, ensure_ascii=False), encoding="utf-8")
    return heard


def end_voice(audio: Path, duration: float) -> anchors.Voice:
    """Who speaks at the end of the recording: lines Whisper made up over applause or noise
    must not count as talk."""
    from mam.tools.kirtan_splitter.features import profile_from_samples

    start = max(0, int(duration - VOICE_END_S))
    samples = listen.decode(audio)[start * listen.SR :]
    profile = profile_from_samples(samples.astype("float32") / 32768.0)
    return anchors.Voice(float(start), [p or 0.0 for p in profile])


def analyse(
    session: Session, record: m.MediaFile, audio: Path, settings: Settings
) -> tuple[Detection, float, Transcript]:
    # a dry run does not link the transcript to the file: look it up by the audio's hash
    sha = record.sha256 or sha256(audio)
    transcript = load_transcript(session, sha)
    if transcript is None:
        raise MamError("Run the Class discoverer first: there is no transcript to read")
    duration = probe(audio).duration
    announce_at = discovered(record).get("class_start")
    verses = load_verses(settings, record)
    session.commit()  # listening takes a minute or more; do not hold the database
    report("Listening to the opening and the end", 0.1)
    spans = listen.windows(
        transcript.segments, duration, announce_at=announce_at, has_verse=bool(verses)
    )
    # first only around the places where a cut is decided, as the transcript places them
    wanted = focus.wanted(transcript.segments, duration, verses=verses, announce_at=announce_at)

    try:
        voice, deaf = end_voice(audio, duration), None
    except (MamError, OSError, RuntimeError) as exc:
        log.warning("The voice model could not listen to %s: %s", audio.name, exc)
        voice, deaf = None, f"The end could not be checked for speech ({exc})."

    def attempt(stretches):
        heard, problem = None, None
        try:
            language = transcript.language or "en"
            heard = listened(audio, spans, stretches, settings, language, sha)
        except MamError as exc:
            log.warning("Listening to %s failed: %s", audio.name, exc)
            problem = (
                f"The opening could not be listened to again ({exc}), so the boundaries come "
                "from the transcript alone and are less exact."
            )
        report("Finding the sections", 0.35)
        found = detect_sections(
            transcript.segments,
            duration,
            verses=verses,
            announce_at=announce_at,
            heard=heard,
            voice=voice,
        )
        return found, problem

    detection, problem = attempt(wanted)
    if wanted is not None and problem is None and focus.incomplete(detection):
        report("Listening to the rest of the opening", 0.2)
        detection, problem = attempt(None)
    for trouble in (deaf, problem):
        if trouble:
            detection.sure = False
            detection.reasons.insert(0, trouble)
    if (discovered(record).get("quality") or {}).get("unreliable"):
        detection.sure = False
        detection.reasons.append("The transcript looks unreliable (repeated or invented text).")
    return detection, duration, transcript


def run_class_trimmer(ctx: JobContext) -> ToolOutcome:
    record, settings = ctx.media_file, ctx.settings
    if record is None:
        raise MamError("The class trimmer needs a file")
    skip = not_a_class(record)
    if skip:
        return ToolOutcome("skipped", skip.replace("class discoverer", "class trimmer"), {})
    audio = source_audio(record, dry_run=ctx.dry_run)
    report("Reading the transcript", 0.05)
    try:
        detection, duration, transcript = analyse(ctx.session, record, audio, settings)
    except CorruptedMedia as exc:
        return ToolOutcome("corrupted", str(exc), {})
    report("Looking for audience questions", 0.38)
    audience = plan_audience(audio, transcript, duration)
    report("Looking for silences at the cuts", 0.4)
    from mam.tools.kirtan_splitter.audio import find_silences

    silences = find_silences(audio, duration) if any(not s.keep for s in detection.sections) else []
    sections = snap_sections(detection.sections, silences)
    data: dict[str, Any] = {
        **detection.to_dict(),
        "sections": [s.to_dict() for s in sections],
        "duration": duration,
        "audio": str(audio),
        "trimmed_s": round(sum(s.length for s in sections if not s.keep), 3),
        "audience": audience.to_dict(),
    }
    trimmed = data["trimmed_s"]
    raised = len(audience.applied)
    what = (
        "nothing to trim"
        if trimmed < 0.5
        else f"{format_time(trimmed)} would be trimmed in "
        f"{sum(1 for s in sections if not s.keep)} section(s)"
    )
    if raised:
        what += f"; {raised} audience question(s) would be raised"
    summary = f"{what}. " + " ".join([*detection.reasons, *audience.reasons])
    if ctx.dry_run:
        return ToolOutcome("info", f"Would: {summary}", data)

    meta = dict(record.meta or {})
    work = trimmed >= 0.5 or raised > 0
    if not settings.class_trim_without_review and work and detection.sure:
        # decided 2026-11-30: no cut on its own until the detection is tuned on real classes
        data["reasons"] = [
            *detection.reasons,
            "Cutting without a review is off (Settings, Class trimmer), so the sections wait "
            "for your approval.",
        ]
        _open_review(ctx.session, record, data, "\n".join(data["reasons"]))
        return ToolOutcome("review", f"{summary} (waiting for your approval)", data)
    if detection.sure or not work:
        if not work:
            earlier = meta.get("class_trimmer") or {}
            meta["class_trimmer"] = {
                **data,
                **{k: earlier[k] for k in BACKUP_KEYS if k in earlier},  # Undo trim stays
                "run_at": datetime.now(UTC).isoformat(),
            }
            record.meta = meta
            return ToolOutcome("done", f"Nothing to trim. {' '.join(detection.reasons)}", data)
        result = apply_trim(
            ctx.session, record, audio, sections, settings, operator=None, audience=audience
        )
        data.update(result)
        return ToolOutcome("done", f"{result['summary']} {' '.join(detection.reasons)}", data)
    _open_review(ctx.session, record, data, "\n".join(detection.reasons))
    return ToolOutcome("review", f"{summary} (needs a review)", data)


# ------------------------------------------------------------------ applying
BACKUP_KEYS = ("backup", "backup_sha256", "sha256_before", "master_backup")


def backup_path(settings: Settings, record: m.MediaFile, audio: Path, content: str) -> Path:
    """Named after what it holds: file numbers start again after a reset, so a number alone
    would find the copy of another recording."""
    name = f"{record.id}-{content[:16]}-untrimmed{audio.suffix.lower()}"
    return settings.work_dir / "class-trimmer" / name


def is_the_kept_copy(info: dict[str, Any]) -> bool:
    """The untrimmed copy a trim noted is there and holds what was put in it. Trims made
    before `backup_sha256` was noted must match the file's hash from before the trim."""
    path = Path(info.get("backup") or "")
    expected = info.get("backup_sha256") or info.get("sha256_before")
    return bool(info.get("backup")) and path.is_file() and sha256(path) == expected


def keep_untrimmed(
    settings: Settings, record: m.MediaFile, audio: Path
) -> tuple[Path, dict[str, Any]]:
    """The untrimmed copy of this file: the one of its first trim, else a new one. Returns
    the path and what to note with the file."""
    earlier = (record.meta or {}).get("class_trimmer") or {}
    if is_the_kept_copy(earlier):  # a second trim keeps the very first, untrimmed copy
        note = {k: earlier[k] for k in BACKUP_KEYS if k in earlier}
        return Path(earlier["backup"]), note
    content = sha256(audio)
    backup = backup_path(settings, record, audio, content)
    backup.parent.mkdir(parents=True, exist_ok=True)
    if not (backup.is_file() and sha256(backup) == content):
        report("Keeping the untrimmed copy", 0.5)
        shutil.copy2(audio, backup)
    return backup, {
        "backup": str(backup),
        "backup_sha256": content,
        "sha256_before": record.sha256 or content,
    }


def keep_master(
    settings: Settings, record: m.MediaFile, master: Path, earlier: dict[str, Any]
) -> Path:
    """The untrimmed WAV master, kept like the untrimmed MP3 (a second trim keeps the first)."""
    kept = Path(earlier.get("master_backup") or "")
    if earlier.get("master_backup") and kept.is_file():
        return kept
    backup = settings.work_dir / "class-trimmer" / f"{record.id}-master-untrimmed.wav"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(master, backup)
    return backup


def apply_trim(
    session: Session,
    record: m.MediaFile,
    audio: Path,
    sections: list[Section],
    settings: Settings,
    *,
    operator: str | None,
    audience: AudiencePlan | None = None,
) -> dict[str, Any]:
    """Cut `audio` (the processed copy) to the kept sections, then raise the audience
    questions (step two); the result replaces the copy."""
    root = settings.media_processed_files_path.resolve()
    if not audio.resolve().is_relative_to(root):
        raise MamError(f"Refusing to cut {audio}: it is not a processed copy")
    duration = probe(audio).duration
    problems = validate(sections, duration)
    if problems:
        raise MamError("; ".join(problems))
    keep = keep_ranges(sections)
    removed = duration - sum(b - a for a, b in keep)
    raise_questions = audience is not None and bool(audience.applied)
    if removed < 0.5 and not raise_questions:
        return {"summary": "Nothing to trim.", "trimmed_s": 0.0}
    old_sha = record.sha256
    assert_writable(audio, settings)
    backup, kept = keep_untrimmed(settings, record, audio)
    result: dict[str, Any] = {"summary": "Nothing to trim.", "trimmed_s": 0.0}
    if removed >= 0.5:
        report("Cutting the class", 0.6)
        master = masters.master_path(record)
        if master is not None:  # the WAV master is cut with the same times (decided 2026-12-02)
            kept = {**kept, "master_backup": str(keep_master(settings, record, master, kept))}
        stream_cut(audio, audio, [(a, b) for a, b in keep], dry_run=False)
        if master is not None:
            report("Cutting the WAV master", 0.8)
            try:
                masters.cut_like(master, master, [(a, b) for a, b in keep])
            except BaseException as exc:
                raise MamError(
                    f"The MP3 was cut but the WAV master was not ({exc}); Undo trim puts the "
                    "MP3 back"
                ) from exc
        with uninterruptible():  # the file is replaced: the bookkeeping must finish
            result = _register_trim(
                session, record, audio, backup, keep, sections, duration, old_sha, settings,
                operator,
            )  # fmt: skip
    if raise_questions and audience is not None:
        result = _raise_questions(
            session, record, audio, backup, keep, audience, old_sha, settings, operator, result
        )
    meta = dict(record.meta or {})
    if meta.get("class_trimmer"):  # where Undo trim finds the untrimmed copy
        meta["class_trimmer"] = {**meta["class_trimmer"], **kept}
        record.meta = meta
    return result


def _raise_questions(
    session, record, audio, backup, keep, audience, old_sha, settings, operator, result
) -> dict[str, Any]:  # noqa: ANN001
    """Step two: gain on the audience questions in one re-encode, then a check of the whole
    class (-18 LUFS +/-1 LU, -1 dBTP) that corrects only when the result is outside it."""
    intervals = [
        Interval(_moved(iv.start, keep), _moved(iv.end, keep), iv.gain_db, RAMP_S)
        for iv in audience.intervals()
    ]
    before_gain = audio.with_name(f".{audio.stem}.before-gain{audio.suffix}")
    shutil.copy2(audio, before_gain)
    try:
        report("Raising the audience questions", 0.8)
        apply_gains(audio, audio, intervals, dry_run=False)
        problems = verify_decode(audio)
        if problems:
            raise MamError("The file did not decode after the gain: " + "; ".join(problems[:3]))
        report("Checking the loudness", 0.92)
        loud = measure(audio)
        corrected = False
        if not loud.meets_target():
            normalize_whole(audio, audio, dry_run=False, before=loud)
            corrected = True
            problems = verify_decode(audio)
            if problems:
                raise MamError("The file did not decode after leveling: " + "; ".join(problems[:3]))
    except BaseException:
        shutil.copy2(before_gain, audio)  # never leave a half-processed copy
        raise
    finally:
        before_gain.unlink(missing_ok=True)
    with uninterruptible():
        sha_now = record.sha256
        stat = audio.stat()
        record.size, record.mtime = stat.st_size, stat.st_mtime
        record.fingerprint = fingerprint(audio)
        record.sha256 = sha256(audio)
        words = load_transcript(session, sha_now) if sha_now else None
        if words is not None and record.sha256 != sha_now:
            words.content_sha256 = record.sha256
            save_transcript(session, words)
        record_event(
            session,
            action="gain",
            tool=TOOL,
            dry_run=False,
            media_file_id=record.id,
            src=backup,
            dst=audio,
            detail={
                "intervals": [(i.start, i.end, i.gain_db) for i in intervals],
                "reference_lufs": audience.reference,
                "loudness_corrected": corrected,
                "operator": operator,
            },
        )
        meta = dict(record.meta or {})
        info = dict(meta.get("class_trimmer") or {})
        info.setdefault("backup", str(backup))
        info.setdefault("sha256_before", old_sha)
        info["audience"] = audience.to_dict()
        meta["class_trimmer"] = info
        record.meta = meta
    note = f"Raised {len(intervals)} audience question(s)."
    result["summary"] = f"{result.get('summary', '')} {note}".strip()
    result["audience_raised"] = len(intervals)
    result["loudness"] = {"integrated": loud.integrated, "true_peak": loud.true_peak}
    return result


def plan_audience(audio: Path, transcript: Transcript, duration: float) -> AudiencePlan:
    try:
        return plan_gain(transcript.segments, decode_mono(audio), duration)
    except MamError as exc:
        log.warning("Audience questions of %s could not be measured: %s", audio.name, exc)
        plan = AudiencePlan()
        plan.reasons.append(f"The audience questions could not be measured ({exc}).")
        return plan


def _register_trim(
    session, record, audio, backup, keep, sections, duration, old_sha, settings, operator
) -> dict[str, Any]:  # noqa: ANN001
    new_duration = probe(audio).duration
    record_event(
        session,
        action="trim",
        tool=TOOL,
        dry_run=False,
        media_file_id=record.id,
        src=backup,
        dst=audio,
        detail={
            "sections": [s.to_dict() for s in sections],
            "duration_before": duration,
            "duration_after": new_duration,
            "operator": operator,
        },
    )
    stat = audio.stat()
    record.size, record.mtime = stat.st_size, stat.st_mtime
    record.fingerprint = fingerprint(audio)
    record.sha256 = sha256(audio)
    # the transcript follows the audio: the same words on the new timeline
    old = load_transcript(session, old_sha) if old_sha else None
    if old is not None:
        mapped = Transcript(
            segments=remap_segments(old.segments, keep),
            language=old.language,
            engine=old.engine,
            engine_version=old.engine_version,
            model=old.model,
            model_hash=old.model_hash,
            backend=old.backend,
            fallback=old.fallback,
            content_sha256=record.sha256,
            languages=old.languages,
        )
        save_transcript(session, mapped)
        write_srt(marked_transcript(mapped, settings), transcript_file(settings, audio))
    meta = dict(record.meta or {})
    disc = dict(meta.get("class_discoverer") or {})
    if disc.get("class_start") is not None:
        disc["class_start"] = _moved(float(disc["class_start"]), keep)
        meta["class_discoverer"] = disc
    meta["class_trimmer"] = {
        "sections": [s.to_dict() for s in sections],
        "duration_before": duration,
        "duration_after": new_duration,
        "backup": str(backup),
        "sha256_before": old_sha,
        "operator": operator,
        "run_at": datetime.now(UTC).isoformat(),
    }
    record.meta = meta
    removed = duration - new_duration
    return {
        "summary": f"Trimmed {format_time(removed)} ({format_time(duration)} to "
        f"{format_time(new_duration)}).",
        "trimmed_s": round(removed, 3),
        "duration_after": new_duration,
        "backup": str(backup),
    }


def _moved(t: float, keep: list[tuple[float, float]]) -> float:
    offset = 0.0
    for a, b in keep:
        if t < a:
            return offset
        if t <= b:
            return offset + t - a
        offset += b - a
    return offset


def undo_trim(session: Session, record: m.MediaFile, settings: Settings | None = None) -> str:
    """Put the untrimmed copy back (it is the processed copy that was replaced)."""
    settings = settings or get_settings()
    info = (record.meta or {}).get("class_trimmer") or {}
    backup = Path(info.get("backup") or "")
    if not info.get("backup") or not backup.exists():
        raise MamError("There is no untrimmed copy to put back")
    if not is_the_kept_copy(info):
        raise MamError(
            "The kept untrimmed copy is not this recording (its content does not match what "
            "was kept), so nothing was put back."
        )
    audio = Path(record.processed_path or "")
    assert_writable(audio, settings)
    tmp = audio.with_name(f".{audio.stem}.restore{audio.suffix}")
    try:
        shutil.copy2(backup, tmp)
        tmp.replace(audio)
    finally:
        tmp.unlink(missing_ok=True)
    stat = audio.stat()
    record.size, record.mtime = stat.st_size, stat.st_mtime
    record.fingerprint = fingerprint(audio)
    record.sha256 = info.get("sha256_before") or sha256(audio)
    old = load_transcript(session, record.sha256)
    if old is not None:
        write_srt(marked_transcript(old, settings), transcript_file(settings, audio))
    master = masters.master_path(record)
    master_backup = Path(info.get("master_backup") or "")
    if master is not None and info.get("master_backup") and master_backup.is_file():
        tmp_master = master.with_name(f".{master.stem}.restore.wav")
        try:
            shutil.copy2(master_backup, tmp_master)
            tmp_master.replace(master)
        finally:
            tmp_master.unlink(missing_ok=True)
        master_backup.unlink(missing_ok=True)
    meta = dict(record.meta or {})
    meta.pop("class_trimmer", None)
    record.meta = meta
    backup.unlink(missing_ok=True)
    record_event(
        session, action="untrim", tool=TOOL, dry_run=False, media_file_id=record.id,
        src=backup, dst=audio,
    )  # fmt: skip
    return "The untrimmed copy is back"


# ------------------------------------------------------------------- reviews
def _open_review(session: Session, record: m.MediaFile, data: dict[str, Any], reason: str) -> None:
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
            features={"found": data.get("found")},
            score=None,
            spot_check=False,
        )
    )


def sections_from_form(
    starts: list[str], ends: list[str], labels: list[str], keeps: set[str]
) -> list[Section]:
    out = []
    for i, (a, b, label) in enumerate(zip(starts, ends, labels, strict=True)):
        if label not in LABELS:
            raise MamError(f"Unknown section '{label}'")
        out.append(Section(parse_time(a), parse_time(b), label, str(i) in keeps))
    return out


CONTIGUOUS_S = 0.05  # neighbouring rows of the review form must meet this closely
MUCH_SHARE = 0.5  # a hand edit that cuts more than this needs a tick


def edit_problems(
    sections: list[Section], original: list[Section], duration: float, *, cut_much: bool
) -> list[str]:
    """What is wrong with the sections a person approves. The rows cover the recording from
    the first to the last without holes: a hole would be cut away without anyone seeing it."""
    problems = validate(sections, duration)
    for a, b in zip(sections, sections[1:], strict=False):
        if abs(b.start - a.end) > CONTIGUOUS_S:
            problems.append(
                f"'{LABELS[b.label]}' does not start where '{LABELS[a.label]}' ends "
                f"({format_time(b.start)} and {format_time(a.end)})"
            )
    if sections[0].start > original[0].start + CONTIGUOUS_S:
        problems.append(f"The first section must start at {format_time(original[0].start)}")
    if sections[-1].end < original[-1].end - CONTIGUOUS_S:
        problems.append(f"The last section must end at {format_time(original[-1].end)}")
    if problems:
        return problems
    cut = duration - sum(b - a for a, b in keep_ranges(sections))
    proposed = duration - sum(b - a for a, b in keep_ranges(original))
    if not cut_much and cut > duration * MUCH_SHARE and cut > proposed + 1.0:
        problems.append(
            f"These times would cut more than half of the recording ({format_time(cut)} of "
            f"{format_time(duration)}). Check them, or tick 'Cut more than half' to go ahead"
        )
    return problems


def decide_review(
    session: Session,
    review: m.Review,
    *,
    sections: list[Section] | None,
    operator: str,
    note: str | None,
    cut_much: bool = False,
) -> str:
    """Approve the (possibly edited) sections and trim, or approve with no trim (`None`)."""
    settings = get_settings()
    record = session.get(m.MediaFile, review.media_file_id)
    proposal = review.proposal
    audio = Path(proposal.get("audio") or source_audio(record, dry_run=False))
    if sections is not None:
        problems = edit_problems(
            sections,
            [Section.from_dict(x) for x in proposal["sections"]],
            probe(audio).duration,
            cut_much=cut_much,
        )
        if problems:
            raise MamError("Nothing was cut. " + "; ".join(problems))
    review.operator, review.note, review.decided_at = operator, note, datetime.now(UTC)
    if sections is None:
        review.outcome = "edited"
        review.final = {"trim": False}
        set_status(session, record, "Class trimmer Done", TOOL, f"not trimmed ({operator})")
        return "Approved: the class is not trimmed"
    original = [Section.from_dict(s) for s in proposal["sections"]]
    same = [(round(s.start, 1), round(s.end, 1), s.keep) for s in sections] == [
        (round(s.start, 1), round(s.end, 1), s.keep) for s in original
    ]
    audience = AudiencePlan.from_dict(proposal["audience"]) if proposal.get("audience") else None
    result = apply_trim(
        session, record, audio, sections, settings, operator=operator, audience=audience
    )
    review.outcome = "approved" if same else "edited"
    review.final = {"sections": [s.to_dict() for s in sections]}
    set_status(session, record, "Class trimmer Done", TOOL, f"trimmed, approved by {operator}")
    return f"Approved. {result['summary']}"
