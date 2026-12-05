"""The Sanskrit speech model: Su-śrotā (an IndicConformer CTC model fine-tuned on Sanskrit
recitation) as int8 ONNX, run with onnxruntime on macOS and Windows.

It is not part of the repository. Its three files (about 138 MB) are downloaded once into
`~/.mam/models/sushrota-sa/` (on first use or with `mam sanskrit-model`), at a pinned revision,
checked against their size and SHA-256, and then used offline. The front end (log-mel features)
is computed here with numpy, with the window and filterbank that come with the model.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import numpy as np

from mam.config import Settings, get_settings
from mam.errors import MamError
from mam.helpers.speaker_profile.model import file_sha256

log = logging.getLogger(__name__)

REPOSITORY = (
    "harikrishnad1997/sushrota-sa-ctc-onnx"  # ONNX form of prathoshap/sushrota-sanskrit-asr
)
REVISION = "515e6fc6f7785a7a700a816be3d6cda3af5c1020"
URL = f"https://huggingface.co/{REPOSITORY}/resolve/{REVISION}/"
MODEL, FRONTEND, TOKENS = "sa_ctc.int8.onnx", "frontend.json", "tokens.json"
FILES = {  # name: (size, sha256)
    MODEL: (137_703_810, "f35a96aef1d9381e1d5945cc3f78076bbdd92d577ba2b7a4c6473ce0149accab"),
    FRONTEND: (120_030, "b35f1f63d9c8d5e58af7bbb78d368879c7f67c1d0dfa8414769312f79d30587a"),
    TOKENS: (2_469, "8bdeacb8c934ecf5f56a9e65c6af14ed64a67afa4ff4d2e5e7a9177861011834"),
}
SR = 16000
FRAME_S = 0.04  # one row of the output
BLANK = 0

MISSING = (
    "The Sanskrit speech model is not installed, so chanting and prayers cannot be heard "
    "properly. Run `uv run mam sanskrit-model` once (it downloads about 138 MB)."
)

Token = tuple[float, str]  # (seconds from the start of the clip, piece of text)


class Recognizer(Protocol):
    def tokens(self, clip: np.ndarray) -> list[Token]:
        """What is heard in a clip (mono float32 at 16 kHz)."""


def model_dir(settings: Settings | None = None) -> Path:
    return (settings or get_settings()).models_dir / "sushrota-sa"


def problem(directory: Path) -> str | None:
    """What is wrong with the model's files, or None when they are the expected ones."""
    for name, (size, digest) in FILES.items():
        path = directory / name
        if not path.exists():
            return f"{name} is missing"
        if path.stat().st_size != size:
            return f"{name} has {path.stat().st_size} bytes instead of {size}"
        if file_sha256(path) != digest:
            return f"the checksum of {name} is wrong"
    return None


def download(
    settings: Settings | None = None, progress: Callable[[float], None] | None = None
) -> Path:
    """Fetch what is missing or damaged. A file only appears when it checked out."""
    import httpx

    directory = model_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)
    total, done = sum(size for size, _ in FILES.values()), 0
    for name, (size, digest) in FILES.items():
        path = directory / name
        if path.exists() and path.stat().st_size == size and file_sha256(path) == digest:
            done += size
            continue
        part = path.with_name(name + ".part")
        log.info("Downloading the Sanskrit speech model: %s", name)
        try:
            with httpx.stream("GET", URL + name, follow_redirects=True, timeout=60.0) as response:
                response.raise_for_status()
                with part.open("wb") as handle:
                    for block in response.iter_bytes(1 << 20):
                        handle.write(block)
                        done += len(block)
                        if progress:
                            progress(min(1.0, done / total))
            if part.stat().st_size != size or file_sha256(part) != digest:
                raise MamError(f"The downloaded {name} was refused: it is not the expected file")
            os.replace(part, path)
        except httpx.HTTPError as exc:
            raise MamError(f"The Sanskrit speech model could not be downloaded ({exc})") from exc
        finally:
            part.unlink(missing_ok=True)
    return directory


class Features:
    """The model's log-mel front end: 80 bands, 100 frames a second, each band normalised."""

    def __init__(self, config: dict) -> None:
        self.n_fft, self.hop = int(config["n_fft"]), int(config["hop_length"])
        window = np.asarray(config["window"], np.float64)
        left = (self.n_fft - len(window)) // 2
        self.window = np.pad(window, (left, self.n_fft - len(window) - left))
        self.filters = np.asarray(config["mel_filterbank"], np.float64)  # bands x bins
        self.preemphasis = float(config["preemphasis"])
        self.guard, self.epsilon = float(config["log_guard"]), float(config["std_epsilon"])

    def __call__(self, clip: np.ndarray) -> np.ndarray:
        """bands x frames, float32."""
        x = clip.astype(np.float64)
        x = np.concatenate([x[:1], x[1:] - self.preemphasis * x[:-1]])
        x = np.pad(x, (self.n_fft // 2, self.n_fft // 2))
        frames = len(clip) // self.hop
        views = np.lib.stride_tricks.sliding_window_view(x, self.n_fft)[:: self.hop][:frames]
        power = np.abs(np.fft.rfft(views * self.window, axis=1)) ** 2
        mel = np.log(power @ self.filters.T + self.guard)
        mel = (mel - mel.mean(0)) / (mel.std(0, ddof=1) + self.epsilon)
        return mel.T.astype(np.float32)


def decode(log_probs: np.ndarray, pieces: list[str]) -> list[Token]:
    """Greedy CTC: the best symbol of each row, repeats merged, blanks dropped."""
    out: list[Token] = []
    previous = BLANK
    for row, symbol in enumerate(log_probs.argmax(1)):
        if symbol != previous and symbol != BLANK:
            out.append((round(row * FRAME_S, 2), pieces[symbol - 1].replace("▁", " ")))
        previous = symbol
    return out


class OnnxRecognizer:
    def __init__(self, directory: Path) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, (os.cpu_count() or 4) - 2)  # two cores stay free
        self.session = ort.InferenceSession(
            str(directory / MODEL), options, providers=["CPUExecutionProvider"]
        )
        self.features = Features(json.loads((directory / FRONTEND).read_text(encoding="utf-8")))
        self.pieces: list[str] = json.loads((directory / TOKENS).read_text(encoding="utf-8"))

    def tokens(self, clip: np.ndarray) -> list[Token]:
        if len(clip) < SR // 2:
            return []
        features = self.features(clip)[None]
        length = np.array([features.shape[2]], dtype=np.int64)
        log_probs = self.session.run(None, {"features": features, "length": length})[0][0]
        return decode(log_probs, self.pieces)


@lru_cache(maxsize=1)
def _onnx(directory: Path) -> OnnxRecognizer:
    return OnnxRecognizer(directory)


def load_recognizer(
    settings: Settings | None = None, progress: Callable[[float], None] | None = None
) -> Recognizer:
    """The model, downloading it on first use."""
    return _onnx(download(settings, progress))
