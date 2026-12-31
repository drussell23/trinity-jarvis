"""Which vectors can be compared with which.

Two models can both give 384 numbers that mean nothing to each other, and no
error says so. A :class:`VectorSpace` is therefore named by the files that make
its vectors (weights and tokenizer), as well as by how they are used, and
everything that keeps or sends a vector carries its :attr:`~VectorSpace.digest`.

:func:`weights_digest` reads whole model files: never on an event loop.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Sequence

_CHUNK = 1 << 20


class SpaceUnavailable(RuntimeError):
    """The files that would name the space are not all there."""


class SpaceMismatch(ValueError):
    """Vectors of two different spaces were about to be compared."""


def _file_digest(path: Path) -> bytes:
    held, size = hashlib.sha256(), 0
    try:
        with open(path, "rb") as f:
            while chunk := f.read(_CHUNK):
                held.update(chunk)
                size += len(chunk)
    except OSError as exc:
        raise SpaceUnavailable(f"{path.name}: {exc.strerror}") from exc
    if not size:
        raise SpaceUnavailable(f"{path.name}: empty")
    return held.digest()


def weights_digest(files: Sequence[Path]) -> str:
    """One name for *files*, in this order. Each is hashed by itself first, so
    bytes that move from one to the next do not give the same name."""
    if not files:
        raise SpaceUnavailable("no model files")
    return hashlib.sha256(b"".join(_file_digest(Path(f)) for f in files)).hexdigest()


@dataclass(frozen=True)
class VectorSpace:
    model_id: str
    dim: int
    normalized: bool
    max_tokens: int
    pooling: str
    weights_digest: str

    @classmethod
    def from_files(cls, files: Sequence[Path], **how: Any) -> "VectorSpace":
        return cls(weights_digest=weights_digest(files), **how)

    @cached_property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()

    def require(self, other: "VectorSpace") -> None:
        if other.digest != self.digest:
            raise SpaceMismatch(f"vectors of space {other.digest[:12]} ({other.model_id}) are not "
                                f"comparable with {self.digest[:12]} ({self.model_id})")

    def key(self, text: str) -> bytes:
        """What a vector of *text* is kept under: the text itself is not in it."""
        return hashlib.sha256(bytes.fromhex(self.digest) + text.encode("utf-8", "surrogatepass")).digest()
