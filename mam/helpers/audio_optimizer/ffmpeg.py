"""Thin wrappers around ffprobe/ffmpeg."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mam.errors import CorruptedMedia, MamError
from mam.helpers.audio_optimizer.formats import sniff_format
from mam.helpers.progress import killable


def binary(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise MamError(
            f"{name} not found on PATH (macOS: brew install ffmpeg; Windows: winget install ffmpeg)"
        )
    return path


def run(
    args: list[str],
    *,
    check: bool = True,
    on_time: Callable[[float], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ffmpeg/ffprobe. With `on_time`, ffmpeg's `-progress` is read while it runs and the
    callback gets the seconds of media processed so far (for live progress)."""
    if on_time is not None:
        args = [args[0], "-progress", "pipe:1", *args[1:]]
    popen = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    with killable(popen.kill):  # the Stop button ends the program at once
        if on_time is None:
            out, err = popen.communicate()
        else:
            err_lines: list[str] = []
            reader = threading.Thread(
                target=lambda: err_lines.extend(popen.stderr),
                daemon=True,  # type: ignore[arg-type]
            )
            reader.start()
            assert popen.stdout is not None
            for line in popen.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.lstrip("-").isdigit():
                    on_time(max(0, int(value)) / 1_000_000)
            popen.wait()
            reader.join()
            out, err = "", "".join(err_lines)
    proc = subprocess.CompletedProcess(args, popen.returncode, out, err)
    if check and proc.returncode != 0:
        raise MamError(
            f"{Path(args[0]).name} failed ({proc.returncode}): {proc.stderr.strip()[-2000:]}"
        )
    return proc


@dataclass(frozen=True)
class AudioInfo:
    path: Path
    format_name: str
    codec: str
    bitrate: int | None  # bits per second
    sample_rate: int
    channels: int
    duration: float
    has_video: bool


def probe(path: Path) -> AudioInfo:
    """Codec, bitrate, sample rate, channels and duration of the first audio stream."""
    proc = run(
        [
            binary("ffprobe"),
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        check=False,
    )
    if proc.returncode != 0:
        raise CorruptedMedia(f"ffprobe cannot read {path.name}: {proc.stderr.strip()}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise CorruptedMedia(f"{path.name} has no audio stream")
    fmt = data.get("format", {})
    bitrate = audio.get("bit_rate") or fmt.get("bit_rate")
    duration = audio.get("duration") or fmt.get("duration") or 0
    return AudioInfo(
        path=path,
        format_name=fmt.get("format_name", ""),
        codec=audio.get("codec_name", ""),
        bitrate=int(bitrate) if bitrate else None,
        sample_rate=int(audio.get("sample_rate", 0)),
        channels=int(audio.get("channels", 0)),
        duration=float(duration),
        has_video=any(
            s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
            for s in streams
        ),
    )


def verify_decode(path: Path, on_time: Callable[[float], None] | None = None) -> list[str]:
    """Strict full decode; returns the decoder errors (empty list means the file is clean)."""
    proc = run(
        [
            binary("ffmpeg"),
            "-hide_banner",
            "-nostats",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-f",
            "null",
            "-",
        ],
        check=False,
        on_time=on_time,
    )
    errors = [line for line in proc.stderr.splitlines() if line.strip()]
    if proc.returncode != 0 and not errors:
        errors = [f"ffmpeg exited with {proc.returncode}"]
    return errors


def keep_id3_comment(src: Path, dst: Path) -> None:
    """Give the mp3 `dst` the standard Comment (COMM) frames of `src`.

    ffmpeg copies a comment as a custom `TXXX:comment` frame, which players and taggers show as
    a second, separate field. Best effort: a failure never fails the audio step.
    """
    if src.suffix.lower() != ".mp3" or dst.suffix.lower() != ".mp3":
        return
    if sniff_format(src) != "mp3" or sniff_format(dst) != "mp3":
        return  # WAV data in a file named .mp3 must not get an ID3 tag
    try:
        from mutagen.id3 import ID3, ID3NoHeaderError

        try:
            comments = [f for f in ID3(src).getall("COMM")]
        except ID3NoHeaderError:
            return
        if not comments:
            return
        tags = ID3(dst)
        tags.delall("COMM")
        tags.delall("TXXX:comment")
        for frame in comments:
            tags.add(frame)
        tags.save(dst, v2_version=4)
    except Exception:  # noqa: BLE001 - tags are a courtesy here
        return
