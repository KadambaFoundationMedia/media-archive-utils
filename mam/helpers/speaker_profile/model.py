"""The speaker model: NVIDIA TitaNet-L (CC-BY-4.0) as ONNX, run with onnxruntime.

It is not part of the repository. It is downloaded once into `~/.mam/models/` (on first use or
with `mam speaker-model`), checked against its size and SHA-256, and then used offline.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import numpy as np

from mam.config import Settings, get_settings
from mam.errors import MamError
from mam.helpers.speaker_profile.features import RATE, log_mel

log = logging.getLogger(__name__)

NAME = "titanet_large"
FILE = "nemo_en_titanet_large.onnx"
URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + FILE
SIZE = 101_405_493
SHA256 = "d51abcf31717ef28162f26acb9d44dd4127c3d44c9b8624f699f3425daca8e77"
DIMENSIONS = 192
BATCH = 32

MISSING = (
    "The speaker model is not installed, so the audience cannot be told from the speaker. "
    "Run `uv run mam speaker-model` once (it downloads about 101 MB)."
)


class Embedder(Protocol):
    name: str

    def embed(
        self, clips: Sequence[np.ndarray], progress: Callable[[float], None] | None = None
    ) -> np.ndarray:
        """One unit vector per clip (mono float32 at 16 kHz)."""


def model_path(settings: Settings | None = None) -> Path:
    return (settings or get_settings()).models_dir / FILE


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def problem(path: Path) -> str | None:
    """What is wrong with a model file, or None when it is the expected one."""
    if not path.exists():
        return "it is missing"
    if path.stat().st_size != SIZE:
        return f"it has {path.stat().st_size} bytes instead of {SIZE}"
    if SHA256 and file_sha256(path) != SHA256:
        return "its checksum is wrong"
    return None


def download(
    settings: Settings | None = None, progress: Callable[[float], None] | None = None
) -> Path:
    """Fetch the model unless a good copy is there. The file only appears when it checked out."""
    import httpx

    path = model_path(settings)
    if problem(path) is None:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    log.info("Downloading the speaker model from %s", URL)
    try:
        with httpx.stream("GET", URL, follow_redirects=True, timeout=60.0) as response:
            response.raise_for_status()
            done = 0
            with part.open("wb") as handle:
                for block in response.iter_bytes(1 << 20):
                    handle.write(block)
                    done += len(block)
                    if progress:
                        progress(min(1.0, done / SIZE))
        wrong = problem(part)
        if wrong:
            raise MamError(f"The downloaded speaker model was refused: {wrong}")
        os.replace(part, path)
    except httpx.HTTPError as exc:
        raise MamError(f"The speaker model could not be downloaded ({exc}). {MISSING}") from exc
    finally:
        part.unlink(missing_ok=True)
    return path


@dataclass
class OnnxEmbedder:
    path: Path
    name: str = NAME

    def __post_init__(self) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, (os.cpu_count() or 4) - 2)  # two cores stay free
        self.session = ort.InferenceSession(
            str(self.path), options, providers=["CPUExecutionProvider"]
        )
        inputs = self.session.get_inputs()
        self.features = next(i.name for i in inputs if len(i.shape) == 3)
        self.length = next((i.name for i in inputs if len(i.shape) == 1), None)
        outputs = self.session.get_outputs()
        self.output = next(
            (o.name for o in outputs if o.shape and o.shape[-1] == DIMENSIONS), outputs[-1].name
        )

    def embed(
        self, clips: Sequence[np.ndarray], progress: Callable[[float], None] | None = None
    ) -> np.ndarray:
        out = np.zeros((len(clips), DIMENSIONS), dtype=np.float32)
        by_length: dict[int, list[int]] = {}
        for i, clip in enumerate(clips):
            by_length.setdefault(len(clip), []).append(i)
        done = 0
        for ids in by_length.values():
            for k in range(0, len(ids), BATCH):
                part = ids[k : k + BATCH]
                batch = np.stack([log_mel(clips[i]) for i in part])
                feed = {self.features: batch}
                if self.length:
                    feed[self.length] = np.full(len(part), batch.shape[2], dtype=np.int64)
                vectors = self.session.run([self.output], feed)[0]
                norms = np.linalg.norm(vectors, axis=1, keepdims=True)
                out[part] = vectors / np.maximum(norms, 1e-9)
                done += len(part)
                if progress:
                    progress(done / len(clips))
        return out


@lru_cache(maxsize=1)
def _onnx(path: Path) -> OnnxEmbedder:
    return OnnxEmbedder(path)


def load_embedder(
    settings: Settings | None = None, progress: Callable[[float], None] | None = None
) -> Embedder:
    """The speaker model, downloading it on first use."""
    return _onnx(download(settings, progress))


__all__ = ["RATE", "Embedder", "download", "load_embedder", "model_path", "problem"]
