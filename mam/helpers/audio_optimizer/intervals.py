"""Interval gain: raise stretches of a recording (audience questions) without clicks.

helpers/audio-optimizer/SPECS.md, "Improve audibility of audience questions". The gain is one
`volume` expression in ffmpeg: full gain inside an interval, ramping down to 1 over `ramp`
seconds outside it (inside the pauses next to it), so there are no level jumps. The file is
re-encoded once at the source codec, bitrate, sample rate and channel count.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mam.errors import MamError
from mam.helpers.audio_optimizer.ffmpeg import binary, probe
from mam.helpers.audio_optimizer.loudness import LIMITER_MARGIN_DB, _encode, encoder_args
from mam.helpers.file_organizer.organizer import assert_writable

log = logging.getLogger(__name__)

ANALYSIS_RATE = 8000  # speech levels are compared at 8 kHz mono: light on memory
WINDOW_S = 0.4
HOP_S = 0.1
ACTIVE_BELOW_PEAK_DB = 25.0  # a window counts as speech within this of the loudest ones


@dataclass(frozen=True)
class Interval:
    start: float
    end: float
    gain_db: float
    ramp: float = 0.15


def decode_mono(path: Path, rate: int = ANALYSIS_RATE) -> np.ndarray:
    """The recording as mono float samples (for measuring only, never written back)."""
    proc = subprocess.run(  # noqa: S603
        [
            binary("ffmpeg"),
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            str(rate),
            "-f",
            "f32le",
            "-",
        ],  # fmt: skip
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise MamError(f"ffmpeg could not decode {path.name}: {proc.stderr.decode()[-500:]}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


def window_levels(samples: np.ndarray, rate: int = ANALYSIS_RATE) -> np.ndarray:
    """RMS level in dBFS of every 0.4 s window, one per 0.1 s."""
    win, hop = int(WINDOW_S * rate), int(HOP_S * rate)
    if len(samples) < win:
        return np.array([])
    square = samples.astype(np.float64) ** 2
    csum = np.concatenate([[0.0], np.cumsum(square)])
    starts = np.arange(0, len(samples) - win + 1, hop)
    mean = (csum[starts + win] - csum[starts]) / win
    return 10 * np.log10(np.maximum(mean, 1e-12))


def active_level(levels: np.ndarray, start: float, end: float) -> float | None:
    """Level of the speech in [start, end]: the mean power of the windows that are not room
    tone or pauses (within 25 dB of the loudest ones), so silence does not count."""
    a, b = int(max(0.0, start) / HOP_S), int(max(0.0, end - WINDOW_S) / HOP_S) + 1
    part = levels[a:b]
    if len(part) < 3:
        return None
    loud = part[part >= np.percentile(part, 95) - ACTIVE_BELOW_PEAK_DB]
    if len(loud) < 3:
        return None
    return float(10 * np.log10(np.mean(10 ** (loud / 10))))


def peak_db(samples: np.ndarray, start: float, end: float, rate: int = ANALYSIS_RATE) -> float:
    part = samples[int(max(0.0, start) * rate) : int(end * rate)]
    return float(20 * np.log10(max(float(np.max(np.abs(part))), 1e-9))) if len(part) else -120.0


def _sum(parts: list[str]) -> str:
    """A balanced sum: ffmpeg refuses an expression that nests about 100 deep, which a flat
    chain of that many additions does."""
    if len(parts) == 1:
        return parts[0]
    half = len(parts) // 2
    return f"({_sum(parts[:half])}+{_sum(parts[half:])})"


def gain_expression(intervals: list[Interval]) -> str:
    """`volume` expression: 1 plus, for each interval, its extra gain times a 0..1 ramp."""
    parts = []
    for iv in intervals:
        extra = 10 ** (iv.gain_db / 20) - 1
        r = max(iv.ramp, 0.01)
        parts.append(
            f"{extra:.5f}*clip(min((t-{iv.start - r:.3f})/{r:.3f},"
            f"({iv.end + r:.3f}-t)/{r:.3f}),0,1)"
        )
    return "1+" + _sum(parts)


def check_intervals(intervals: list[Interval], duration: float) -> None:
    last_end = -1.0
    for iv in sorted(intervals, key=lambda i: i.start):
        if iv.start < 0 or iv.end > duration or iv.end <= iv.start:
            raise MamError(f"Gain interval {iv.start:.1f}-{iv.end:.1f} s is outside the recording")
        if iv.start - iv.ramp < last_end:
            raise MamError("Gain intervals overlap or leave no pause between them")
        last_end = iv.end + iv.ramp


def apply_gains(
    src: Path,
    dst: Path,
    intervals: list[Interval],
    *,
    dry_run: bool = True,
    on_time: Callable[[float], None] | None = None,
    ceiling_db: float | None = None,
) -> Path:
    """Re-encode `src` to `dst` with the interval gains (same codec and bitrate). With a
    `ceiling_db` a limiter, run at four times the sample rate so that peaks between the samples
    are caught too, holds the raised speech under it; what is already below it is untouched."""
    info = probe(src)
    check_intervals(intervals, info.duration)
    if dry_run or not intervals:
        return dst
    _, enc_args = encoder_args(info)
    assert_writable(dst)
    expr = gain_expression(sorted(intervals, key=lambda i: i.start))
    chain = f"volume='{expr}':eval=frame"
    if ceiling_db is not None:
        limit = 10 ** ((ceiling_db - LIMITER_MARGIN_DB) / 20)
        chain += (
            f",aresample={info.sample_rate * 4},"
            f"alimiter=limit={limit:.4f}:level=false:attack=5:release=50,"
            f"aresample={info.sample_rate}"
        )
    _encode(src, dst, chain, enc_args, on_time)
    return dst
