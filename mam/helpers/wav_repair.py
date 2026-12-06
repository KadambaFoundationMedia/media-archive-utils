"""Repair of damaged WAV recordings (SPEC.md section 2, "Damaged WAV files").

Two kinds of damage are handled, both seen on Roland R-09 recordings:

* **No header.** The first sectors of the file were lost and are zeros (`R09_0019.WAV`: the
  first 22 minutes are empty, with a few stray bytes of an SD card in them). ffprobe says
  "Invalid data found". The format is taken from readable WAVs of the same recorder in the
  folder (else 44.1 kHz, 16 bit, stereo) and is accepted only when the audio decodes as smooth
  sound in that format.
* **Header with wrong sizes** (the recorder stopped before it wrote them), when ffprobe cannot
  read the file anyway.

The repair writes a new file with a proper header; the damaged file is never changed here. An
empty lead (digital silence, at least `LEAD_MIN_S`) is not copied: it holds no recording.
"""

from __future__ import annotations

import array
import logging
import struct
from dataclasses import dataclass, field
from pathlib import Path

from mam.errors import MamError

log = logging.getLogger(__name__)

DEFAULT_FORMAT = (44100, 2, 16)  # Roland R-09 and most recorders of the archive
LEAD_MIN_S = 10.0  # an empty start shorter than this is kept (it may be a quiet room)
EMPTY_SHARE = 0.001  # a second with at most this share of non-zero bytes counts as empty
SMOOTH_MAX = 0.3  # sum(diff^2) / sum(x^2) of real sound; noise (a wrong format) gives ~0.5-2
CHUNK = 8 * 1024 * 1024


@dataclass
class Diagnosis:
    """What is wrong with a WAV, and what the repair would make of it."""

    damaged: bool
    kind: str  # "ok", "no-header", "bad-header"
    rate: int = 0
    channels: int = 0
    bits: int = 16
    data_start: int = 0  # byte offset where the sound to keep begins
    data_end: int = 0
    lead_s: float = 0.0  # empty seconds that are not copied
    duration_s: float = 0.0  # length of the repaired file
    format_source: str = ""  # where rate/channels came from
    notes: list[str] = field(default_factory=list)

    @property
    def block_align(self) -> int:
        return self.channels * self.bits // 8

    def summary(self) -> str:
        if not self.damaged:
            return "The WAV is readable; nothing to repair"
        text = (
            f"{self.kind}: {self.rate} Hz, {self.channels} ch, {self.bits} bit "
            f"({self.format_source}), {self.duration_s / 60:.1f} min of sound kept"
        )
        if self.lead_s:
            text += f", {self.lead_s / 60:.1f} min of empty start left out"
        return text


# ---------------------------------------------------------------- reading headers
def read_format(path: Path) -> tuple[int, int, int] | None:
    """(rate, channels, bits) from the `fmt ` chunk of a WAV, or None when there is none."""
    try:
        with path.open("rb") as fh:
            head = fh.read(4096)
    except OSError:
        return None
    if head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
        return None
    pos = 12
    while pos + 8 <= len(head):
        name, size = head[pos : pos + 4], struct.unpack("<I", head[pos + 4 : pos + 8])[0]
        if name == b"fmt " and pos + 8 + 16 <= len(head):
            tag, ch, rate, _, _, bits = struct.unpack("<HHIIHH", head[pos + 8 : pos + 24])
            if tag in (1, 0xFFFE) and ch and rate and bits == 16:
                return rate, ch, bits
            return None
        if name == b"data":
            return None
        pos += 8 + size + (size & 1)
    return None


def sibling_format(path: Path) -> tuple[int, int, int] | None:
    """The format most of the readable WAVs of the same folder have (the same recorder)."""
    counts: dict[tuple[int, int, int], int] = {}
    for other in path.parent.iterdir():
        if other == path or other.suffix.lower() != ".wav":
            continue
        fmt = read_format(other)
        if fmt:
            counts[fmt] = counts.get(fmt, 0) + 1
    return max(counts, key=counts.get) if counts else None  # type: ignore[arg-type]


def find_data(path: Path) -> tuple[int, int | None] | None:
    """(offset, length) of the `data` chunk when the header is there but its size is wrong."""
    with path.open("rb") as fh:
        head = fh.read(65536)
    if head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
        return None
    pos = 12
    while pos + 8 <= len(head):
        name, size = head[pos : pos + 4], struct.unpack("<I", head[pos + 4 : pos + 8])[0]
        if name == b"data":
            return pos + 8, None
        pos += 8 + size + (size & 1)
    return None


# ---------------------------------------------------------------- finding the sound
def _empty_lead(path: Path, start: int, end: int, rate: int, block: int) -> int:
    """Byte offset of the first second (from `start`) that holds sound; `start` when the file
    starts with sound. Whole seconds are judged, so the cut is block aligned."""
    second = rate * block
    window = second * 8
    pos = start
    with path.open("rb") as fh:
        fh.seek(start)
        while pos < end:
            data = fh.read(min(window, end - pos))
            if not data:
                break
            for i in range(0, len(data), second):
                part = data[i : i + second]
                if len(part) - part.count(0) > max(2, int(len(part) * EMPTY_SHARE)):
                    return pos + i
            pos += len(data)
    return end


def _smoothness(
    path: Path, offset: int, block: int, channels: int, seconds: int, rate: int
) -> float:
    """sum(diff^2)/sum(x^2) of the first channel; low for sound, high for noise."""
    with path.open("rb") as fh:
        fh.seek(offset)
        raw = fh.read(seconds * rate * block)
    raw = raw[: len(raw) // block * block]
    samples = array.array("h")
    samples.frombytes(raw)
    left = samples[0::channels]
    energy = sum(v * v for v in left)
    if energy == 0:
        return 0.0
    noise = sum((left[i + 1] - left[i]) ** 2 for i in range(len(left) - 1))
    return noise / energy


def _plausible(path: Path, start: int, end: int, rate: int, channels: int, bits: int) -> bool:
    """The sound reads as sound (not noise) in this format at three places of the recording."""
    block = channels * bits // 8
    span = end - start
    good = 0
    for fraction in (0.25, 0.5, 0.75):
        at = start + int(span * fraction) // block * block
        try:
            if _smoothness(path, at, block, channels, 1, rate) < SMOOTH_MAX:
                good += 1
        except (OSError, ValueError):
            pass
    return good >= 2


# ---------------------------------------------------------------- diagnose and repair
def diagnose(
    path: Path, *, readable: bool, fmt_hint: tuple[int, int, int] | None = None
) -> Diagnosis:
    """What the repair would do. `readable` is whether ffprobe can read the file."""
    if readable:
        return Diagnosis(damaged=False, kind="ok")
    size = path.stat().st_size
    found = find_data(path)
    header_fmt = read_format(path)
    if found and header_fmt:
        kind, data_start = "bad-header", found[0]
        (rate, channels, bits), source = header_fmt, "its own header"
    else:
        kind, data_start = "no-header", 44
        fmt = sibling_format(path)
        (rate, channels, bits) = fmt or fmt_hint or DEFAULT_FORMAT
        source = "from the other WAVs of the folder" if fmt else "assumed recorder format"
    block = channels * bits // 8
    data_start += (-data_start) % block if kind == "no-header" else 0
    end = size - (size - data_start) % block
    if end <= data_start:
        raise MamError(f"{path.name} holds no sound to repair")
    diag = Diagnosis(
        damaged=True, kind=kind, rate=rate, channels=channels, bits=bits,
        data_start=data_start, data_end=end, format_source=source,
    )  # fmt: skip
    first_sound = _empty_lead(path, data_start, end, rate, block)
    if first_sound >= end:
        raise MamError(f"{path.name} is empty (only zeros); there is nothing to repair")
    lead = (first_sound - data_start) / (rate * block)
    if lead >= LEAD_MIN_S:
        diag.data_start, diag.lead_s = first_sound, lead
        diag.notes.append(f"The first {lead / 60:.1f} minutes are empty (zeros) and are left out")
    diag.duration_s = (diag.data_end - diag.data_start) / (rate * block)
    if not _plausible(path, diag.data_start, diag.data_end, rate, channels, bits):
        raise MamError(
            f"{path.name}: the sound does not read as {rate} Hz, {channels} ch, {bits} bit; "
            "the format is unknown, so the file is not repaired"
        )
    return diag


def write_repaired(src: Path, dst: Path, diag: Diagnosis) -> None:
    """Write `dst` (never over a file) as a normal WAV with the sound described by `diag`."""
    if dst.exists():
        raise MamError(f"{dst.name} already exists; the repair was not written")
    length = diag.data_end - diag.data_start
    if length >= 2**32 - 100:
        raise MamError(f"{src.name} is over 4 GB; a WAV that large is not repaired here")
    byte_rate = diag.rate * diag.block_align
    header = (
        b"RIFF" + struct.pack("<I", 36 + length) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, diag.channels, diag.rate, byte_rate,
                                diag.block_align, diag.bits)
        + b"data" + struct.pack("<I", length)
    )  # fmt: skip
    tmp = dst.with_name(f".{dst.stem}.repair.wav")
    try:
        with src.open("rb") as fin, tmp.open("wb") as fout:
            fout.write(header)
            fin.seek(diag.data_start)
            left = length
            while left:
                chunk = fin.read(min(CHUNK, left))
                if not chunk:
                    raise MamError(f"{src.name} ended early while it was repaired")
                fout.write(chunk)
                left -= len(chunk)
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)
