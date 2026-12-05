"""Loudness (LUFS, ITU-R BS.1770) and peaks of any stretch of a recording.

The file is decoded once, as it is (all channels, resampled to 48 kHz, never downmixed), and
kept as one K-weighted energy and one sample peak per 100 ms, so a long class takes little
memory and every passage can be measured from it.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.signal import lfilter

from mam.errors import MamError
from mam.helpers.audio_optimizer.ffmpeg import binary, probe
from mam.helpers.progress import check_cancelled, kill_on_stop

RATE = 48000
BLOCK_S = 0.1
GATE_BLOCKS = 4  # 400 ms, one every 100 ms
ABSOLUTE_GATE = -70.0
RELATIVE_GATE = -10.0
# the K weighting of BS.1770 at 48 kHz: a high shelf, then a high pass
SHELF = ([1.53512485958697, -2.69169618940638, 1.19839281085285],
         [1.0, -1.69065929318241, 0.73248077421585])  # fmt: skip
HIGH_PASS = ([1.0, -2.0, 1.0], [1.0, -1.99004745483398, 0.99007225036621])


def _lufs(power: np.ndarray | float) -> np.ndarray:
    return -0.691 + 10 * np.log10(np.maximum(power, 1e-12))


@dataclass
class Blocks:
    energy: np.ndarray  # K-weighted mean square per 100 ms, channels summed
    peak: np.ndarray  # highest sample of any channel per 100 ms

    def _slice(self, start: float, end: float) -> slice:
        return slice(max(0, int(round(start / BLOCK_S))), max(0, int(round(end / BLOCK_S))))

    def _gated(self, start: float, end: float) -> np.ndarray:
        part = self.energy[self._slice(start, end)]
        if len(part) == 0:
            return part
        if len(part) < GATE_BLOCKS:
            return np.array([part.mean()])
        return np.convolve(part, np.ones(GATE_BLOCKS) / GATE_BLOCKS, mode="valid")

    def loudness(self, *ranges: tuple[float, float]) -> float | None:
        """Gated loudness of one or more stretches taken together; None when there is only
        silence."""
        if not ranges:
            return None
        power = np.concatenate([self._gated(a, b) for a, b in ranges])
        power = power[_lufs(power) > ABSOLUTE_GATE]
        if not len(power):
            return None
        power = power[_lufs(power) > _lufs(power.mean()) + RELATIVE_GATE]
        return float(_lufs(power.mean()))

    def peak_db(self, start: float, end: float) -> float:
        part = self.peak[self._slice(start, end)]
        return float(20 * np.log10(max(float(part.max()), 1e-9))) if len(part) else -180.0

    def pauses(self, start: float, end: float, threshold: float) -> list[float]:
        """The middles of the stretches of at least 200 ms within start..end that are quieter
        than `threshold` LUFS."""
        window = self._slice(start, end)
        quiet = _lufs(self.energy[window]) < threshold
        out, first = [], None
        for i, q in enumerate([*quiet, False]):
            if q and first is None:
                first = i
            elif not q and first is not None:
                if i - first >= 2:
                    out.append((window.start + (first + i) / 2) * BLOCK_S)
                first = None
        return out

    def quietest(self, t: float, radius: float) -> float:
        """The middle of the quietest 100 ms within `radius` of `t`."""
        window = self._slice(t - radius, t + radius)
        part = self.energy[window]
        if not len(part):
            return t
        return (window.start + int(np.argmin(part)) + 0.5) * BLOCK_S


def read_blocks(path: Path) -> Blocks:
    channels = max(1, probe(path).channels or 1)
    command = [binary("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(path)]
    command += ["-map", "0:a:0", "-ar", str(RATE), "-ac", str(channels), "-f", "f32le", "-"]
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # noqa: S603
    kill_on_stop(proc.kill)
    assert proc.stdout is not None
    size = int(RATE * BLOCK_S)
    frame = size * channels * 4
    state = [[np.zeros(2), np.zeros(2)] for _ in range(channels)]
    energy: list[np.ndarray] = []
    peak: list[np.ndarray] = []
    pending = b""
    while True:
        raw = proc.stdout.read(frame * 300)  # half a minute at a time
        pending += raw
        usable = len(pending) - len(pending) % frame
        if usable:
            data = np.frombuffer(pending[:usable], dtype=np.float32).reshape(-1, channels)
            pending = pending[usable:]
            weighted = np.zeros(len(data))
            for c in range(channels):
                x, state[c][0] = lfilter(*SHELF, data[:, c].astype(np.float64), zi=state[c][0])
                x, state[c][1] = lfilter(*HIGH_PASS, x, zi=state[c][1])
                weighted += x**2
            energy.append(weighted.reshape(-1, size).mean(axis=1))
            peak.append(np.abs(data).max(axis=1).reshape(-1, size).max(axis=1))
        if not raw:
            break
    error = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
    code = proc.wait()
    check_cancelled()
    if code != 0:
        raise MamError(f"ffmpeg could not decode {path.name}: {error[-500:]}")
    empty = np.zeros(0)
    return Blocks(
        np.concatenate(energy) if energy else empty, np.concatenate(peak) if peak else empty
    )
