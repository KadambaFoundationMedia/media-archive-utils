"""WAV masters next to their MP3 (decided 2026-12-02, SPEC.md section 2, "WAV masters").

A recording that has a WAV always keeps it as its master; the MP3 is the file the tools work on
and that is distributed. The master is recorded in the MP3 record's `meta["master"]` (its path
and whether the MP3 was made from it) and lives next to the MP3: same folder, same base name,
`.wav`. Cuts made to the MP3 are made to the master with the same times.
"""

from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mam.config import Settings, get_settings
from mam.errors import MamError
from mam.helpers.audio_optimizer import probe, stream_cut
from mam.helpers.audio_optimizer.ffmpeg import binary, run
from mam.helpers.audio_optimizer.formats import sniff_format
from mam.helpers.file_organizer.organizer import _atomic_copy, _move, assert_writable, mark_original
from mam.helpers.local_db import models as m
from mam.helpers.local_db.db import session_scope
from mam.helpers.local_db.repo import record_event

log = logging.getLogger(__name__)

MP3_BITRATE = "320k"  # CBR, decided 2026-12-02
DURATION_MARGIN_S = 2.0  # two files of one recording differ by less than this
LOSSY = {".mp3", ".m4a", ".wma"}
MP3_RATES = (48000, 44100, 32000, 24000, 22050, 16000)  # what libmp3lame can write

# Statuses of a record that no longer takes part (its file is not a recording of its own).
GONE = ("Excluded", "Deleted")


def is_wav(path: Path) -> bool:
    """True when the content is WAV, whatever the extension says."""
    return sniff_format(path) == "wav" or path.suffix.lower() == ".wav"


MASTER_SKIP = "A WAV master: the tools decide on its MP3 and cut the master with the same times"


def is_master_record(record: m.MediaFile) -> bool:
    """The record of a WAV that is the master of an MP3 (`master_of`): no tool runs on it."""
    return bool((getattr(record, "meta", None) or {}).get("master_of"))


def master_info(record: m.MediaFile) -> dict[str, Any] | None:
    info = (getattr(record, "meta", None) or {}).get("master")
    return info if isinstance(info, dict) and info.get("path") else None


def master_path(record: m.MediaFile) -> Path | None:
    """The record's WAV master if it is on disk."""
    info = master_info(record)
    if info and Path(info["path"]).exists():
        return Path(info["path"])
    return None


def set_master(record: m.MediaFile, path: Path | None, **extra: Any) -> None:
    meta = dict(record.meta or {})
    if path is None:
        meta.pop("master", None)
    else:
        meta["master"] = {"path": str(path), **extra}
    record.meta = meta


def master_path_of(mp3: Path) -> Path | None:
    """The master that sits next to this MP3, if there is one."""
    path = master_name(mp3)
    return path if mp3.suffix.lower() != ".wav" and path.exists() else None


def master_name(mp3: Path) -> Path:
    return mp3.with_suffix(".wav")


# ---------------------------------------------------------------- pairing
def _tokens(path: Path) -> list[str]:
    return [t for t in re.split(r"[_\-\s.]+", path.stem.lower()) if t]


def same_name(a: Path, b: Path) -> str | None:
    """How alike two file names are: "exact" (same base name) or "prefix" (the same two first
    parts, as recorders write date and number: `150905_0124_initiation` and
    `150905_0124_D_initiation`), else None. Both need the same folder."""
    if a.parent != b.parent:
        return None
    if a.stem.strip().lower() == b.stem.strip().lower():
        return "exact"
    ta, tb = _tokens(a), _tokens(b)
    return "prefix" if len(ta) >= 2 and len(tb) >= 2 and ta[:2] == tb[:2] else None


def _duration(path: Path) -> float | None:
    try:
        return probe(path).duration
    except (MamError, OSError):  # unreadable here: judged by the name alone
        return None


def _near(a: Path, b: Path, *, need_known: bool) -> bool:
    da, db = _duration(a), _duration(b)
    if da is None or db is None:
        return not need_known
    return abs(da - db) <= DURATION_MARGIN_S


def find_companion(session: Session, record: m.MediaFile, original: Path) -> m.MediaFile | None:
    """The same recording in the other format: a WAV looks for its lossy copy and the other way
    round. Same folder, same base name, audio of about the same length."""
    want_wav = is_wav(original)
    rows = session.scalars(
        select(m.MediaFile).where(
            m.MediaFile.id != record.id,
            m.MediaFile.kind == "audio",
            m.MediaFile.parent_id.is_(None),
            m.MediaFile.original_path.is_not(None),
            m.MediaFile.status.not_in(GONE),
        )
    )
    for other in rows:
        path = Path(other.original_path)
        likeness = same_name(path, original)
        if likeness is None or not path.exists():
            continue
        other_is_wav = is_wav(path)
        if want_wav and not (path.suffix.lower() in LOSSY and not other_is_wav):
            continue
        if not want_wav and not other_is_wav:
            continue
        # a looser name needs the length to be known and alike
        if _near(original, path, need_known=likeness == "prefix"):
            return other
    return None


# ---------------------------------------------------------------- the MP3
def mp3_args(wav: Path) -> list[str]:
    """The encoder options: CBR 320 kbps, the WAV's sample rate and channels where an MP3 can
    hold them (else 48 kHz, at most two channels)."""
    info = probe(wav)
    args = ["-c:a", "libmp3lame", "-b:a", MP3_BITRATE, "-write_id3v2", "1", "-id3v2_version", "4"]
    if info.sample_rate not in MP3_RATES:
        args += ["-ar", "48000"]
    if info.channels > 2:
        args += ["-ac", "2"]
    return args


def encode_mp3(wav: Path, mp3: Path, *, dry_run: bool, settings: Settings | None = None) -> None:
    """Write `mp3` from the WAV master (never over an existing file)."""
    if mp3.exists():
        raise MamError(f"{mp3.name} already exists; the MP3 was not made")
    if dry_run:
        return
    assert_writable(mp3, settings)
    tmp = mp3.with_name(f".{mp3.stem}.part.mp3")
    try:
        run([
            binary("ffmpeg"), "-hide_banner", "-nostats", "-y", "-i", str(wav), "-vn",
            "-map", "0:a:0", "-map_metadata", "-1", *mp3_args(wav), "-f", "mp3", str(tmp),
        ])  # fmt: skip
        tmp.replace(mp3)
    finally:
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------- follow the MP3
def follow_rename(
    session: Session,
    record: m.MediaFile,
    mp3: Path,
    *,
    tool: str,
    settings: Settings | None = None,
) -> Path | None:
    """The master takes the MP3's name (same folder, `.wav`). Returns its new path."""
    settings = settings or get_settings()
    master = master_path(record)
    if master is None:
        return None
    target = master_name(mp3)
    if target == master:
        return master
    if target.exists():
        raise MamError(f"{target.name} is taken; the WAV master of {mp3.name} was not renamed")
    assert_writable(target, settings)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        master.rename(target)
    except OSError:  # another volume: copy, then remove
        shutil.copy2(master, target)
        master.unlink()
    info = dict(master_info(record) or {})
    info["path"] = str(target)
    record.meta = {**(record.meta or {}), "master": info}
    record_event(
        session, action="move", tool=tool, dry_run=False, media_file_id=record.id,
        src=master, dst=target, detail={"master": True},
    )  # fmt: skip
    return target


def cut_like(src: Path, dst: Path, keep: list[tuple[float, float | None]]) -> None:
    """Cut the master with the times used for the MP3 (stream copy, so nothing is re-encoded)."""
    stream_cut(src, dst, keep, dry_run=False)


def trash_master(record: m.MediaFile, settings: Settings | None = None) -> bool:
    """Remove the record's WAV master from processed-files (Reject, Exclude, Delete).
    Only a copy below a managed root is ever removed."""
    settings = settings or get_settings()
    path = master_path(record)
    if path is None:
        return False
    if not any(path.resolve().is_relative_to(root) for root in settings.managed_roots):
        raise ValueError(f"Refusing to remove a file outside processed-files: {path}")
    try:
        from send2trash import send2trash

        send2trash(path)
    except Exception:  # noqa: BLE001 - no trash available: the file is only ours, remove it
        path.unlink(missing_ok=True)
    meta = dict(record.meta or {})
    meta.pop("master", None)
    record.meta = meta
    return True


def place_master(
    wav: Path,
    mp3: Path,
    *,
    move: bool,
    postfix: str,
    dry_run: bool,
    tool: str,
    media_file_id: int | None,
    settings: Settings | None = None,
) -> tuple[Path, Path | None]:
    """Copy (or, with the Renamer's move option, move) the WAV to its master place next to the
    MP3. Returns the master path and the name the original was given by the postfix, if any."""
    dst = master_name(mp3)
    if dst.exists() or dry_run:
        return dst, None
    assert_writable(dst, settings)
    dst.parent.mkdir(parents=True, exist_ok=True)
    marked: Path | None = None
    if move:
        _move(wav, dst)
    else:
        _atomic_copy(wav, dst, verify=True)
        if postfix and not wav.stem.endswith(postfix):
            try:
                marked = mark_original(wav, postfix)
            except OSError:  # a read-only share: the master is made, only the mark is missing
                log.warning("Could not mark %s", wav, exc_info=True)
    with session_scope() as session:
        record_event(
            session, action="move" if move else "copy", tool=tool, dry_run=False,
            media_file_id=media_file_id, src=wav, dst=dst, detail={"master": True},
        )  # fmt: skip
    return dst, marked
