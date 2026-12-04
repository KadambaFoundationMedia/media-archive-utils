"""Log-mel features exactly as NVIDIA NeMo makes them, in numpy (no torch needed).

The speaker model was trained on these: 16 kHz, 0.97 pre-emphasis, 25 ms Hann windows every
10 ms, 512-point power spectrum, 80 Slaney mel bands, log, then every band normalized to mean 0
and deviation 1 over the clip.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

RATE = 16000
N_FFT = 512
WINDOW = 400
HOP = 160
BANDS = 80
LOG_GUARD = 2.0**-24


def _hz_to_mel(f: np.ndarray) -> np.ndarray:
    """The Slaney mel scale: linear below 1 kHz, logarithmic above."""
    f = np.asarray(f, dtype=np.float64)
    mel = f / (200.0 / 3)
    step = np.log(6.4) / 27.0
    return np.where(f >= 1000.0, 15.0 + np.log(np.maximum(f, 1e-9) / 1000.0) / step, mel)


def _mel_to_hz(mel: np.ndarray) -> np.ndarray:
    step = np.log(6.4) / 27.0
    return np.where(mel >= 15.0, 1000.0 * np.exp(step * (mel - 15.0)), mel * (200.0 / 3))


@lru_cache(maxsize=1)
def mel_filters() -> np.ndarray:
    """80 triangular filters over the 257 spectrum bins, area-normalized (Slaney)."""
    freqs = np.linspace(0.0, RATE / 2, N_FFT // 2 + 1)
    edges = _mel_to_hz(np.linspace(0.0, _hz_to_mel(np.array(RATE / 2)), BANDS + 2))
    out = np.zeros((BANDS, len(freqs)))
    for i in range(BANDS):
        low, mid, high = edges[i : i + 3]
        rise = (freqs - low) / (mid - low)
        fall = (high - freqs) / (high - mid)
        out[i] = np.maximum(0.0, np.minimum(rise, fall)) * 2.0 / (high - low)
    return out.astype(np.float32)


@lru_cache(maxsize=1)
def _window() -> np.ndarray:
    win = np.zeros(N_FFT, dtype=np.float32)
    start = (N_FFT - WINDOW) // 2
    win[start : start + WINDOW] = np.hanning(WINDOW)
    return win


def log_mel(samples: np.ndarray) -> np.ndarray:
    """Features (80, frames) of mono float32 samples at 16 kHz."""
    x = np.asarray(samples, dtype=np.float32)
    x = np.concatenate([x[:1], x[1:] - 0.97 * x[:-1]])
    padded = np.pad(x, N_FFT // 2)  # frames are centred on their time
    frames = np.lib.stride_tricks.sliding_window_view(padded, N_FFT)[::HOP]
    power = np.abs(np.fft.rfft(frames * _window(), axis=1)) ** 2
    mel = np.log(mel_filters() @ power.T.astype(np.float32) + LOG_GUARD)
    mean = mel.mean(axis=1, keepdims=True)
    std = mel.std(axis=1, ddof=1, keepdims=True)
    return ((mel - mean) / (std + 1e-5)).astype(np.float32)
