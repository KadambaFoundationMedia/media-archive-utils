"""Class discoverer job: gain, transcribe, find the verse, confirm it on vedabase.io.

Decisions (Edwin, 2026-11-21, see SPEC.md section 4):
- Rules first: the spoken announcement, confirmed by the verse's translation on vedabase.io.
- Sure = announced and confirmed. A sure verse that the filename lacks goes to the Renamer as
  evidence at once; a different verse than the filename's is flagged; everything else (and a
  nothing else) goes to review.
- No title here (the content-discoverer adds it) and no cutting (only the class-trimmer trims).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.config import Settings, get_settings
from mam.errors import CorruptedMedia, JobCancelled, MamError, VedabaseError
from mam.helpers import master as masters
from mam.helpers.audio_quality import COLUMN as QUALITY_COLUMN
from mam.helpers.audio_quality import Quality, assess, row_values
from mam.helpers.local_db import models as m
from mam.helpers.local_db.hashing import sha256
from mam.helpers.local_db.repo import set_status
from mam.helpers.progress import report
from mam.helpers.transcriber import (
    Transcript,
    save_transcript,
    transcribe,
    transcript_file,
    transcript_quality,
    write_srt,
)
from mam.helpers.transcriber.unclear import marked_transcript
from mam.helpers.vedabase import VedabaseClient, VerseRef
from mam.helpers.vedabase.corpus import cached_verses
from mam.manager.tools import JobContext, ToolOutcome
from mam.tools.class_discoverer import chant
from mam.tools.class_discoverer.announce import (
    Announcement,
    bare_numbers,
    best_announcement,
    find_announcements,
    set_extra_words,
)
from mam.tools.class_discoverer.gain import apply_gain
from mam.tools.class_discoverer.match import (
    VerseMatch,
    match_translation,
)
from mam.tools.class_discoverer.search import chant_hint, find_verse, find_verse_by_chant

log = logging.getLogger(__name__)
TOOL = "class-discoverer"
# A WHAT or category that says nothing about the content (decided 2026-11-24): with only these,
# a recording in which no verse is heard goes to review.
GENERIC_CATEGORIES = {"class", "various", "unknown"}

# Fallback while the Baserow `language_terms.whisper_code` column is empty (decided 2026-11-24:
# the codes live in that column).
FALLBACK_LANGUAGE_NAMES = {
    "en": "English", "nl": "Dutch", "de": "German", "es": "Spanish", "hi": "Hindi",
    "fr": "French", "cs": "Czech", "sk": "Slovak", "ru": "Russian", "pt": "Portuguese",
    "it": "Italian", "pl": "Polish", "hr": "Croatian", "sl": "Slovenian", "sr": "Serbian",
    "hu": "Hungarian", "lt": "Lithuanian", "lv": "Latvian", "et": "Estonian", "fi": "Finnish",
    "sv": "Swedish", "no": "Norwegian", "da": "Danish", "bn": "Bengali", "ta": "Tamil",
    "uk": "Ukrainian", "ro": "Romanian", "bg": "Bulgarian", "tr": "Turkish", "zh": "Chinese",
}  # fmt: skip


# ---------------------------------------------------------------- the filename
def filename_verse(record: m.MediaFile) -> VerseRef | None:
    """The complete verse the filename (as the Renamer read it) already has, if any."""
    from mam.tools.renamer.parse import find_verse

    proposal = (record.meta or {}).get("proposal") or {}
    for text in (proposal.get("what"), record.current_name, Path(record.original_path or "").name):
        if not text:
            continue
        ref = VerseRef.from_what(text)
        if ref is None:
            found = find_verse(text)
            ref = VerseRef.from_what(found.code) if found else None
        if ref is not None:
            return ref
    return None


PREFIX_RE = re.compile(
    r"(?<![A-Za-z])(?P<book>BG|SB)[-_. ]*(?P<a>\d{1,2})(?:[-_.,; ]+(?P<b>\d{1,2}))?(?![\d])"
)


def filename_prefix(record: m.MediaFile) -> tuple[str | None, tuple[int, ...]]:
    """The book and the first numbers a filename names without a complete verse (`SB 3` is
    canto 3, `BG 6` chapter 6), to narrow the search by what is said."""
    proposal = (record.meta or {}).get("proposal") or {}
    for text in (proposal.get("what"), record.current_name, Path(record.original_path or "").name):
        found = PREFIX_RE.search(text or "")
        if found:
            nums = tuple(int(n) for n in (found.group("a"), found.group("b")) if n)
            limit = {"BG": 1, "SB": 2}[found.group("book")]
            return found.group("book"), nums[:limit]
    return None, ()


def source_audio(record: m.MediaFile, *, dry_run: bool) -> Path:
    path = Path(record.processed_path) if record.processed_path else None
    if path is not None and path.exists():
        return path
    if dry_run and record.original_path and Path(record.original_path).exists():
        return Path(record.original_path)
    raise MamError("Run the Renamer first: the class discoverer works on the renamed copy")


def not_a_class(record: m.MediaFile) -> str | None:
    """Kirtan-only outputs are Skipped for this step (CONTRACTS.md)."""
    if masters.is_master_record(record):
        return masters.MASTER_SKIP
    if record.derivation == "kirtan":
        return "A kirtan file: the class discoverer does not apply"
    splitter = ((record.meta or {}).get("splitter") or {}).get("proposal") or {}
    if splitter.get("mode") == "kirtan_only":
        return "A kirtan recording (singing throughout): the class discoverer does not apply"
    return None


# ------------------------------------------------------------------ discovery
def _confirm(
    client: VedabaseClient,
    ref: VerseRef,
    transcript: Transcript,
    announced_at: float | None = None,
    heard: chant.Heard | None = None,
) -> tuple[bool, VerseMatch | None, str]:
    """(page exists, how well the verse's translation was heard, note) for the first and last
    verse of `ref`. A first verse that is not on vedabase.io is a mishearing; the last verse of
    a range may have no page of its own, because texts explained together share one page
    (BG 14.22-25)."""
    segments = [(s.start, s.text) for s in transcript.segments]
    span = chant.span(announced_at)  # where the verse is chanted
    best: VerseMatch | None = None
    verses = ref.verses()
    for single in dict.fromkeys((verses[0], verses[-1])):
        verse = client.fetch(single)
        if verse is None:
            if single != verses[0]:
                continue
            return False, None, f"{single.readable} is not on vedabase.io"
        got = match_translation(verse, segments, span)
        if heard is not None:  # the Sanskrit model's hearing of the chanting
            share, at = chant.chant_score(verse, heard.around())
            if share >= chant.CHANT_CONFIRM or share > got.sanskrit:
                got = replace(
                    got,
                    sanskrit=max(share, got.sanskrit),
                    sanskrit_at=at,
                    confirmed=got.confirmed or share >= chant.CHANT_CONFIRM,
                )
        if best is None or got.share > best.share:
            best = got
    assert best is not None
    return True, best, ""


Listen = Callable[[float], chant.Heard]


def discover(
    transcript: Transcript,
    file_ref: VerseRef | None,
    client: VedabaseClient,
    listen_sanskrit: Listen | None = None,
    prefix: tuple[str | None, tuple[int, ...]] = (None, ()),
) -> dict[str, Any]:
    """The verse evidence, without side effects on files or the database (but fetching and
    caching the verse pages)."""
    found = find_announcements(transcript)
    best, votes = best_announcement(found)
    data: dict[str, Any] = {
        "announcements": [a.to_dict() for a in found[:10]],
        "found": None,
        "file": file_ref.what if file_ref else None,
        "quality": transcript_quality(transcript.segments, transcript.fallback),
    }
    bare_tried = False
    if best is None and file_ref is not None:
        # no 'reading from ...': the speaker may only say the numbers ('Ok, six five')
        candidates = bare_numbers(transcript, file_ref)
        if candidates:
            best, votes = best_announcement(candidates)
            bare_tried = best is not None
            if best is not None:
                data["announcements"] = [a.to_dict() for a in candidates[:10]] + data[
                    "announcements"
                ]
    if best is None:
        # no verse named at all: the translation the speaker reads tells which verse it is
        # (every verse of the books in the vedabase.io cache is compared; decided 2026-12-05)
        book = file_ref.book if file_ref is not None else prefix[0]
        numbers = prefix[1] if file_ref is None else ()
        got = find_verse(transcript, cached_verses(book), book, numbers)
        if got is not None:
            best = Announcement(
                got.ref.book,
                got.ref,
                {"by_content": True, "share": round(got.share, 3)},
                got.start,
                "The translation of this verse is heard in the recording",
            )
            votes = Counter({got.ref.what: 1})
            bare_tried = True  # only counts when vedabase.io confirms it below
            data["announcements"] = [best.to_dict()] + data["announcements"]
    heard: chant.Heard | None = None
    if listen_sanskrit is not None:
        try:
            heard = listen_sanskrit(best.start if best else 0.0)
        except JobCancelled:
            raise
        except MamError as exc:  # the transcript alone still tells most verses
            log.warning("The Sanskrit could not be heard: %s", exc)
            data["chant_problem"] = str(exc)
    data["sanskrit_heard"] = heard
    if best is None and heard is not None:
        # nothing said or numbered: the verse chanted tells which verse it is
        chant_book = file_ref.book if file_ref is not None else prefix[0]
        chant_numbers = prefix[1] if file_ref is None else ()
        verses = cached_verses(chant_book)
        chanted = find_verse_by_chant(heard, verses, chant_book, chant_numbers)
        if chanted is None and listen_sanskrit is not None:
            # a verse chanted later than the first 200 s, or running past them (SB 3.6.6 is
            # chanted from 265 s): listen closely where the first pass hears a likely verse,
            # unless a whole minute of it lies inside what was heard closely already
            hint = chant_hint(heard, verses, chant_book, chant_numbers)
            if hint is not None and not (
                heard.start <= hint <= heard.start + chant.WINDOW_S - chant.CHANT_SPAN_S
            ):
                try:
                    closer = listen_sanskrit(max(0.0, hint - 10.0))
                except JobCancelled:
                    raise
                except MamError as exc:
                    log.warning("The Sanskrit could not be heard again: %s", exc)
                    closer = None
                if closer is not None:
                    heard = closer
                    data["sanskrit_heard"] = heard
                    chanted = find_verse_by_chant(heard, verses, chant_book, chant_numbers)
        if chanted is not None:
            best = Announcement(
                chanted.ref.book,
                chanted.ref,
                {"by_chant": True, "share": round(chanted.share, 3)},
                chanted.start,
                "The Sanskrit of this verse is chanted in the recording",
            )
            votes = Counter({chanted.ref.what: 1})
            bare_tried = True  # only counts when vedabase.io confirms it below
            data["announcements"] = [best.to_dict()] + data["announcements"]
    if best is not None and best.ref is not None:
        heard_times = votes[best.ref.what]
        exists, match, note = _confirm(client, best.ref, transcript, best.start, heard)
        if not (exists and match and match.confirmed):
            # the speaker may have corrected himself ('chapter 9 ... no, chapter 19'): the last
            # reading is tried first, the first reading is the alternative
            for alt in best.partial.get("alternatives") or []:
                alt_ref = VerseRef.from_what(alt)
                if alt_ref is None:
                    continue
                a_exists, a_match, a_note = _confirm(client, alt_ref, transcript, best.start, heard)
                if a_exists and a_match and a_match.confirmed:
                    best = replace(best, ref=alt_ref)
                    exists, match, note = a_exists, a_match, a_note
                    break
        if bare_tried and not (exists and match and match.confirmed):
            best = None  # numbers that vedabase.io does not confirm are not an announcement
    if best is not None and best.ref is not None:
        data["found"] = {
            "what": best.ref.what,
            "tag": best.ref.tag,
            "time": best.start,
            "excerpt": best.excerpt,
            "heard": heard_times,
            "on_vedabase": exists,
            "match": match.to_dict() if match else None,
            "note": note,
            "confirmed": exists and bool(match and match.confirmed),
            "by_chant": bool(best.partial.get("by_chant")),
        }
    if file_ref is not None:
        at = best.start if best else None
        exists, match, note = _confirm(client, file_ref, transcript, at, heard)
        data["file_match"] = {
            "on_vedabase": exists,
            "match": match.to_dict() if match else None,
            "note": note,
        }
    return data


def decide(data: dict[str, Any]) -> dict[str, Any]:
    """Turn the evidence into a decision: action is 'name' (tell the Renamer), 'keep',
    'none' (no verse in the recording) or 'review'."""
    found, file_what = data["found"], data["file"]
    if found is None:
        if file_what:
            fm = (data.get("file_match") or {}).get("match") or {}
            if fm.get("confirmed"):
                return {
                    "action": "keep",
                    "sure": True,
                    "reasons": ["The filename's verse is heard in the recording."],
                }
            # nothing announced and the filename's verse is not heard either: the filename
            # may be wrong (decided 2026-12-05, BG 14.6 named for a class on BG 6.5)
            return {
                "action": "review",
                "sure": False,
                "reasons": [
                    f"No verse was announced and the filename's verse {file_what} is not heard "
                    "in the recording (neither its translation nor its Sanskrit). "
                    "The filename may be wrong. Listen to the start of the class."
                ],
            }
        quality = data.get("quality") or {}
        if quality.get("unreliable") and not quality.get("lines"):
            return {
                "action": "none",
                "sure": False,
                "reasons": [
                    "Nothing was heard: the transcript is empty. The recording may be silent "
                    "or unreadable. Listen to it."
                ],
            }
        if quality.get("unreliable"):
            return {
                "action": "none",
                "sure": False,
                "reasons": [
                    "No verse was heard, but the transcript looks unreliable "
                    f"({quality.get('bad_share', 0):.0%} of the lines are repeated or invented "
                    "text), so the verse may simply not have been understood. Listen to the "
                    "start of the class."
                ],
            }
        return {
            "action": "none",
            "sure": True,
            "reasons": ["No verse was announced in the recording."],
        }
    named = VerseRef.from_what(file_what)
    announced = VerseRef.from_what(found["what"])
    if named is not None and named.same_verse_as(announced):  # type: ignore[arg-type]
        if announced.range_end not in (None, named.range_end):  # type: ignore[union-attr]
            return _announced_range(found, file_what, named.range_end is None)
        return {
            "action": "keep",
            "sure": True,
            "reasons": [f"The transcript confirms the filename's verse ({found['tag']})."],
        }
    if found.get("by_chant"):
        # nothing was said or numbered: the chanting alone named this verse, which is a
        # chance for a mistake the person should see before the file is renamed
        return {
            "action": "review",
            "sure": False,
            "reasons": [
                f"No verse was announced, but the Sanskrit chanted in the recording matches "
                f"{found['what']}. Listen to the start of the class and approve the verse if "
                "it is right."
            ],
        }
    if file_what:
        file_match = (data.get("file_match") or {}).get("match") or {}
        if file_match.get("confirmed") and not found["confirmed"]:
            heard = (found["match"] or {}).get("share", 0)
            return {
                "action": "keep",
                "sure": True,
                "reasons": [
                    f"The filename's verse {file_what} is heard in the recording "
                    f"({file_match['share']:.0%} of its translation), the announced "
                    f"{found['what']} is not ({heard:.0%}). The filename is kept."
                ],
            }
        if found["confirmed"] and not file_match.get("confirmed"):
            # the speaker names the verse and vedabase.io confirms it (translation or chanted
            # Sanskrit), the filename's verse is not heard: the recording wins (decided
            # 2026-12-05). A value a person confirmed is still flagged by the Renamer.
            return {
                "action": "name",
                "sure": True,
                "reasons": [
                    f"The recording announces {found['what']} and vedabase.io confirms it; "
                    f"the filename's {file_what} is not heard. The filename is corrected."
                ],
            }
        return {
            "action": "review",
            "sure": False,
            "reasons": [
                f"The recording announces {found['what']}, but the filename says {file_what}. "
                "The filename is kept until you choose."
            ],
        }
    if found["confirmed"]:
        return {
            "action": "name",
            "sure": True,
            "reasons": [
                f"The recording announces {found['what']} and vedabase.io confirms it "
                f"({found['match']['share']:.0%} of the translation was heard)."
            ],
        }
    why = found["note"] or (
        f"only {found['match']['share']:.0%} of the translation was heard"
        if found["match"]
        else "the verse page could not be compared"
    )
    return {
        "action": "review",
        "sure": False,
        "reasons": [f"The recording announces {found['what']}, but it is not confirmed: {why}."],
    }


def _announced_range(found: dict[str, Any], file_what: str, single: bool) -> dict[str, Any]:
    """The speaker announces a range from the filename's verse ('22 to 25' on `BG-14-22`):
    confirmed, it goes into a filename that has only the first verse (decided 2026-12-05)."""
    if single and found["confirmed"]:
        return {
            "action": "name",
            "sure": True,
            "reasons": [
                f"The recording announces {found['what']} and vedabase.io confirms it; the "
                f"range is added to the filename's {file_what}."
            ],
        }
    why = "it is not confirmed on vedabase.io" if single else "the filename has another range"
    return {
        "action": "review",
        "sure": False,
        "reasons": [
            f"The recording announces {found['what']}, but the filename says {file_what} and "
            f"{why}. The filename is kept until you choose."
        ],
    }


def duration_text(seconds: float) -> str:
    minutes, secs = divmod(round(seconds), 60)
    return f"{minutes} min {secs:02d} s" if minutes else f"{secs} s"


def took(t: dict[str, float]) -> str:
    """'4 min 12 s (volume 3 s, transcription 3 min 58 s, verse check 11 s)'."""
    transcription = (
        "transcript from the cache"
        if not t["transcription_s"]
        else duration_text(t["transcription_s"])
    )
    return (
        f"{duration_text(t['total_s'])} (volume {duration_text(t['gain_s'])}, "
        f"transcription {transcription}, verse check {duration_text(t['verse_s'])})"
    )


def class_start(announcements: list[dict[str, Any]], found: dict[str, Any] | None) -> float | None:
    """When the verse was announced: recorded for the class-trimmer, nothing is cut here."""
    return found["time"] if found else None


def write_sanskrit(
    transcript: Transcript,
    data: dict[str, Any],
    heard: chant.Heard | None,
    client: VedabaseClient,
    settings: Settings,
) -> int:
    """Write the lines of known texts where they were heard: the prayers, and the verse once it
    is confirmed. Never a guess. Returns the number of lines written."""
    if heard is None:
        return 0
    found = data.get("found") or {}
    named = (data.get("file_match") or {}).get("match") or {}
    what = found["what"] if found.get("confirmed") else None
    if what is None and named.get("confirmed"):
        what = data["file"]
    verses = []
    if what:
        refs = VerseRef.from_what(what).verses()  # type: ignore[union-attr]
        verses = [page for page in (client.fetch(v) for v in {refs[0], refs[-1]}) if page]
    lines = chant.passages_heard(heard, verses, chant.load_prayers(settings))
    return chant.restore(transcript, lines)[1]


# --------------------------------------------------------------------- the job
def _prefetch(client: VedabaseClient, ref: VerseRef | None) -> threading.Thread | None:
    """Fetch the filename's verse pages while the transcription runs: the 10 s crawl delay
    then costs no extra time."""
    if ref is None:
        return None

    def work() -> None:
        try:
            verses = ref.verses()
            for single in {verses[0], verses[-1]}:
                client.fetch(single)
        except Exception:  # the real fetch repeats it and reports a problem
            log.warning("Prefetch of %s failed", ref.readable, exc_info=True)

    thread = threading.Thread(target=work, name="mam-vedabase-prefetch", daemon=True)
    thread.start()
    return thread


def transcript_path(settings: Settings, record: m.MediaFile, audio: Path) -> Path:
    return transcript_file(settings, audio)


def run_class_loudness(ctx: JobContext) -> ToolOutcome:
    """Step one of the Class discoverer, on the CPU pool: measure and even out the volume, then
    queue the transcription (ML pool, one file at a time) with the result."""
    from mam.manager.queue import enqueue, status_for

    record, settings = ctx.media_file, ctx.settings
    if record is None:
        raise MamError("The class discoverer needs a file")
    skip = not_a_class(record)
    if skip:
        return ToolOutcome("skipped", skip, {})
    started = time.monotonic()
    audio = source_audio(record, dry_run=ctx.dry_run)
    report("Measuring and adjusting the loudness", 0.02)
    try:
        gain = apply_gain(ctx.session, record, audio, settings, dry_run=ctx.dry_run)
    except CorruptedMedia as exc:
        return ToolOutcome("corrupted", str(exc), {})
    drop = ("then", "then_pipeline", "gain", "gain_s")
    params = {k: v for k, v in ctx.params.items() if k not in drop}
    params.update(loudness_done=True, gain=gain, gain_s=round(time.monotonic() - started, 1))
    ctx.session.flush()
    enqueue(
        ctx.session,
        ctx.params.get("then", "class-discoverer"),
        [record.id],
        dry_run=ctx.dry_run,
        params=params,
        pipeline=bool(ctx.params.get("then_pipeline")),
    )
    status = None if ctx.dry_run else status_for("Class discoverer", "queued")
    return ToolOutcome("info", "Loudness done; transcription queued", {"gain": gain}, status=status)


def write_quality(record: m.MediaFile, quality: Quality, settings: Settings) -> str:
    """The score goes to the media row's `audio_quality` column (a number, 0 to 100). The portal
    cannot add columns: without that column nothing is written. Follows the Baserow writes
    switch; a re-run replaces the old score because it is a measurement, not a person's value."""
    from mam.helpers.baserow import BaserowClient
    from mam.helpers.local_db.app_settings import baserow_writes_enabled

    if not record.baserow_row_id:
        return "no Baserow row yet"
    try:
        with BaserowClient(settings) as client:
            values = row_values(client, quality.score)
            if not values:
                return f"the media table has no {QUALITY_COLUMN} column"
            client.update_row(
                client.media_table,
                record.baserow_row_id,
                values,
                tool=TOOL,
                media_file_id=record.id,
                dry_run=not baserow_writes_enabled(),
                overwrite={QUALITY_COLUMN},
            )
    except Exception as exc:  # the score is a bonus: never fail the class discoverer for it
        log.warning("Could not write the audio quality to Baserow: %s", exc)
        return f"not written: {exc}"
    return "written" if baserow_writes_enabled() else "logged only (Baserow writes are off)"


def run_class_discoverer(ctx: JobContext) -> ToolOutcome:
    record, settings = ctx.media_file, ctx.settings
    if record is None:
        raise MamError("The class discoverer needs a file")
    skip = not_a_class(record)
    if skip:
        return ToolOutcome("skipped", skip, {})
    set_extra_words(settings.words_chapter, settings.words_verse)
    started = time.monotonic()
    audio = source_audio(record, dry_run=ctx.dry_run)
    file_ref = filename_verse(record)
    client = VedabaseClient(settings)
    gain = ctx.params.get("gain")
    if gain is None:  # the loudness step did not run (an old queued job)
        report("Measuring and adjusting the loudness", 0.02)
        try:
            gain = apply_gain(ctx.session, record, audio, settings, dry_run=ctx.dry_run)
        except CorruptedMedia as exc:
            return ToolOutcome("corrupted", str(exc), {})
    gained = time.monotonic()
    sha = record.sha256 or sha256(audio)
    if not ctx.dry_run:
        record.sha256 = sha
    prefetch = _prefetch(client, file_ref)
    ctx.session.commit()  # the transcription takes minutes; do not hold the database
    report("Transcribing: preparing the audio", 0.05)
    from mam.helpers.local_db.app_settings import transcribe_speech_only

    run_settings = settings.model_copy(
        update={
            "transcribe_speech_only": transcribe_speech_only(settings.transcribe_speech_only),
        }
    )
    transcript, cached = transcribe(ctx.session, audio, sha, run_settings)
    report("Looking for the verse on vedabase.io", 0.92)
    ctx.session.commit()  # vedabase.io caches pages through its own session: no lock may be held
    transcribed = time.monotonic()
    if prefetch is not None:
        prefetch.join()
    listen_sanskrit = None
    if run_settings.class_sanskrit_listen:
        listen_sanskrit = partial(chant.hear, audio, sha, settings=run_settings)
    try:
        data = discover(transcript, file_ref, client, listen_sanskrit, filename_prefix(record))
        heard_sanskrit = data.pop("sanskrit_heard")
        report("Writing the verse and prayers", 0.98)
        written = write_sanskrit(transcript, data, heard_sanskrit, client, run_settings)
    except VedabaseError as exc:
        # vedabase.io unreachable: keep the transcript, the job can be retried
        raise MamError(f"The transcript is saved, but {exc}") from exc
    data["sanskrit_lines"] = written
    if written:
        save_transcript(ctx.session, transcript)
        ctx.session.commit()
    finished = time.monotonic()
    timings = {
        "gain_s": ctx.params.get("gain_s", round(gained - started, 1)),
        "transcription_s": round(transcribed - gained, 1),  # 0 when the transcript was cached
        "verse_s": round(finished - transcribed, 1),
        "total_s": round(finished - started, 1),
    }
    decision = decide(data)
    heard, named = data.get("found") or {}, data.get("file_match") or {}
    log.info(
        "Verse check for %s: heard %s (on vedabase.io %s, translation heard %s), filename %s "
        "(translation heard %s) -> %s",
        audio.name,
        heard.get("what"),
        heard.get("on_vedabase"),
        (heard.get("match") or {}).get("share"),
        data.get("file"),
        (named.get("match") or {}).get("share"),
        decision["action"],
    )
    codes = _whisper_codes()
    languages = [codes.get(code, code) for code in transcript.languages[:3]]
    data.update(
        decision=decision,
        gain=gain,
        language=transcript.language,
        languages=languages,
        class_start=class_start(data["announcements"], data["found"]),
        transcript_cached=cached,
        segments=len(transcript.segments),
        timings=timings,
    )
    quality = assess(transcript, settings)
    data["audio_quality"] = quality.to_dict() if quality else None
    summary = "; ".join(decision["reasons"]) + f" Took {took(timings)}."
    if quality:
        summary += f" Audio clarity {quality.label}" + (", poor audio." if quality.poor else ".")
    if ctx.dry_run:
        return ToolOutcome("info", f"Would: {summary}", data)

    shown = marked_transcript(transcript, settings)
    path = write_srt(shown, transcript_path(settings, record, audio))
    data["transcript_file"] = str(path)
    meta = dict(record.meta or {})
    meta["class_discoverer"] = {**data, "run_at": datetime.now(UTC).isoformat()}
    meta["audio_quality"] = data["audio_quality"]
    record.meta = meta
    if quality:
        data["audio_quality_baserow"] = write_quality(record, quality, settings)

    unsure_none = decision["action"] == "none" and not decision["sure"]
    if decision["action"] == "review" or unsure_none:
        reason = "\n".join(decision["reasons"])
        _open_review(ctx.session, record, data, reason, False)
        return ToolOutcome("review", f"{summary} (needs a review)", data)
    if decision["action"] == "none" and not _has_what(record):
        reason = (
            "No verse was announced and the file has no specific WHAT or category (only a "
            "general one such as Class). Choose what it is."
        )
        _open_review(ctx.session, record, data, reason, False)
        return ToolOutcome("review", reason, data)
    _supersede_reviews(ctx.session, record)  # this run needs none: an older one is answered
    if decision["action"] == "name":
        queued = queue_evidence(ctx.session, record, data["found"], languages)
        data["renamer_queued"] = queued
        summary += " The Renamer is queued with this evidence." if queued else ""
    return ToolOutcome("done", summary, data)


def _whisper_codes() -> dict[str, str]:
    """Whisper code -> Baserow language name: the `whisper_code` column, else the built-in list."""
    try:
        from mam.tools.renamer.knowledge import get_reference

        table = get_reference().aliases.get("whisper_codes") or {}
    except Exception:  # Baserow unreachable: the built-in list still works
        table = {}
    return table or FALLBACK_LANGUAGE_NAMES


def _has_what(record: m.MediaFile) -> bool:
    proposal = (record.meta or {}).get("proposal") or {}
    return any(
        value and str(value).lower() not in GENERIC_CATEGORIES
        for value in (proposal.get("what"), proposal.get("category"))
    )


def _supersede_reviews(session: Session, record: m.MediaFile) -> None:
    for old in session.scalars(
        select(m.Review).where(
            m.Review.media_file_id == record.id,
            m.Review.tool == TOOL,
            m.Review.outcome == "pending",
        )
    ):
        old.outcome = "superseded"
        old.decided_at = datetime.now(UTC)


def _open_review(
    session: Session, record: m.MediaFile, data: dict[str, Any], reason: str, spot_check: bool
) -> None:
    _supersede_reviews(session, record)
    found = data.get("found") or {}
    session.add(
        m.Review(
            media_file_id=record.id,
            tool=TOOL,
            reason=reason,
            proposal={
                "found": data.get("found"),
                "file": data.get("file"),
                "file_match": data.get("file_match"),
                "announcements": data.get("announcements"),
                "languages": data.get("languages"),
                "recommended": "transcript" if found.get("confirmed") else "filename",
                "action": data["decision"]["action"],
            },
            features={"match": found.get("match"), "heard": found.get("heard")},
            score=(found.get("match") or {}).get("share"),
            spot_check=spot_check,
        )
    )


# ---------------------------------------------------------------- the Renamer
def evidence_for(found: dict[str, Any], languages: list[str]) -> dict[str, Any]:
    return {
        "what": found["what"],
        "verse_tag": found["tag"],
        "languages": languages,
        "source": TOOL,
    }


def with_name_words(old: str | None, what: str) -> str:
    """`what` (a verse range) with the other words the old WHAT has after the same first verse:
    `BG-14-22-Sundayfeast` becomes `BG-14-22-25-Sundayfeast`. Numbers left over from a range
    written another way (`to15`) are dropped."""
    before, after = VerseRef.from_what(old), VerseRef.from_what(what)
    if before is None or after is None or after.range_end is None:
        return what
    if not before.same_verse_as(after):
        return what
    rest = old[len(before.what) :].split("-")  # type: ignore[index]
    words = [w for w in rest if w and not re.fullmatch(r"(?:to|till|and)?\d*", w, re.I)]
    return "-".join([what, *words])


def queue_evidence(
    session: Session, record: m.MediaFile, found: dict[str, Any], languages: list[str]
) -> list[int]:
    """Ask the Renamer to rename with the verse (it never renames itself here). A class
    audio cut from a video also gives its verse to the video's own row (SPEC.md section 4)."""
    from mam.manager.queue import enqueue

    evidence = evidence_for(found, merge_languages(record, languages))
    old = ((record.meta or {}).get("proposal") or {}).get("what")
    evidence["what"] = with_name_words(old, evidence["what"])
    queued = []
    targets = [record]
    parent = session.get(m.MediaFile, record.parent_id) if record.parent_id else None
    if parent is not None and parent.kind == "video":
        targets = [parent] if not record.original_path else [record, parent]
    for target in targets:
        if target.original_path:
            enqueue(session, "renamer", [target.id], dry_run=False, params={"evidence": evidence})
            queued.append(target.id)
    return queued


def merge_languages(record: m.MediaFile, detected: list[str]) -> list[str]:
    known = list(((record.meta or {}).get("proposal") or {}).get("languages") or ["English"])
    return known + [lang for lang in detected if lang not in known]


# -------------------------------------------------------------------- reviews
def decide_review(
    session: Session,
    review: m.Review,
    *,
    action: str,
    what: str | None,
    operator: str,
    note: str | None,
) -> str:
    """Approve the transcript's verse, keep the filename's, or name another verse."""
    record = session.get(m.MediaFile, review.media_file_id)
    proposal = review.proposal
    found = proposal.get("found")
    languages = proposal.get("languages") or []
    if action == "use_transcript":
        if not found:
            raise MamError("The recording has no announced verse to use")
        chosen = dict(found)
        review.outcome = "approved" if proposal.get("recommended") == "transcript" else "edited"
    elif action == "custom":
        ref = VerseRef.from_what(what)
        if ref is None:
            raise MamError(f"'{what}' is not a verse. Use e.g. BG-2-51 or CC-Madhya-20-154")
        chosen = {"what": ref.what, "tag": ref.tag}
        review.outcome = "edited"
    elif action == "keep_filename":
        review.outcome = "approved" if proposal.get("recommended") == "filename" else "edited"
        review.final = {"keep": proposal.get("file")}
        _close(review, operator, note)
        set_status(session, record, "Class discoverer Done", TOOL, f"filename kept by {operator}")
        return "The filename's verse is kept"
    else:
        raise MamError("Unknown action")
    review.final = {"what": chosen["what"]}
    _close(review, operator, note)
    set_status(session, record, "Class discoverer Done", TOOL, f"{chosen['what']} by {operator}")
    queued = queue_evidence(session, record, chosen, merge_languages(record, languages))
    suffix = " The Renamer is queued." if queued else ""
    return f"Approved: {chosen['what']}.{suffix}"


def _close(review: m.Review, operator: str, note: str | None) -> None:
    review.operator, review.note, review.decided_at = operator, note, datetime.now(UTC)


def transcript_excerpt(session: Session, record: m.MediaFile, start: float | None) -> str:
    """Around `start`: shown on the review page."""
    if start is None or not record.sha256:
        return ""
    rows = session.scalars(
        select(m.TranscriptSegment)
        .where(
            m.TranscriptSegment.content_sha256 == record.sha256,
            m.TranscriptSegment.start_ms >= int(start * 1000) - 20_000,
            m.TranscriptSegment.start_ms <= int(start * 1000) + 60_000,
        )
        .order_by(m.TranscriptSegment.idx)
    ).all()
    return " ".join(r.text for r in rows)


__all__ = ["Announcement", "get_settings", "run_class_discoverer", "decide_review"]
