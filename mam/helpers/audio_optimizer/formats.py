"""The real container of an audio file, from its first bytes (not from its extension).

Some recorders write WAV data into a file named `.mp3`. Tags, stream copies and names must follow
the content, or the copy is corrupted (ID3 tag in front of WAV data) or cannot be written
(ffmpeg: "Invalid audio stream. Exactly one MP3 audio stream is required").
"""

from __future__ import annotations

from pathlib import Path

CHECKED = {".mp3": "mp3", ".wav": "wav", ".flac": "flac"}  # the extensions we can tell apart


def sniff_format(path: Path) -> str | None:
    """'wav', 'flac' or 'mp3' when the first bytes say so, else None (unknown or unchecked)."""
    try:
        with Path(path).open("rb") as handle:
            head = handle.read(12)
    except OSError:
        return None
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"fLaC":
        return "flac"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "mp3"
    return None


def real_suffix(path: Path) -> str:
    """The extension (with dot, lowercase) that matches the content.

    Only `.mp3`, `.wav` and `.flac` files are checked; any other extension, or a file whose
    content is not recognised, keeps its own extension.
    """
    suffix = Path(path).suffix.lower()
    if suffix not in CHECKED:
        return suffix
    found = sniff_format(path)
    return f".{found}" if found else suffix
