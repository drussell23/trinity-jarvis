"""Vectors as bytes: a header that says which space they are in, then float32.

No number passes through JSON. The bytes travel as the binary part of an
authenticated frame; this module only says what is in them.
"""
from __future__ import annotations

import struct

import numpy as np

from backend.core.embedder.space import SpaceMismatch

VERSION = 1
_FLOAT32_LE = 1
_DTYPE = np.dtype("<f4")
HEADER = struct.Struct("<BBHIII32s")  # version, number type, unused, dim, count, unused, space digest


class VectorsMalformed(ValueError):
    """The bytes, or the numbers, are not a table of vectors."""


def pack(rows: np.ndarray, digest: str) -> bytes:
    table = np.ascontiguousarray(rows, _DTYPE)
    if table.ndim != 2 or np.ndim(rows) != 2:
        raise VectorsMalformed(f"a table of vectors has two dimensions, not {np.ndim(rows)}")
    if not np.isfinite(table).all():
        raise VectorsMalformed("a vector holds something that is not a finite number")
    count, dim = table.shape
    return HEADER.pack(VERSION, _FLOAT32_LE, 0, dim, count, 0, bytes.fromhex(digest)) + table.tobytes()


def unpack(raw: bytes, *, digest: str, dim: int) -> np.ndarray:
    """The table in *raw*, read-only and not copied, if it is of this space."""
    if len(raw) < HEADER.size:
        raise VectorsMalformed(f"{len(raw)} bytes are no header")
    version, kind, _, width, count, _, theirs = HEADER.unpack_from(raw)
    if (version, kind) != (VERSION, _FLOAT32_LE):
        raise VectorsMalformed(f"version {version}, number type {kind}")
    if theirs.hex() != digest:
        raise SpaceMismatch(f"vectors of space {theirs.hex()[:12]}, expected {digest[:12]}")
    if width != dim or len(raw) - HEADER.size != width * count * _DTYPE.itemsize:
        raise VectorsMalformed(f"dim {width} x {count} in {len(raw)} bytes, expected dim {dim}")
    return np.frombuffer(memoryview(raw).toreadonly(), _DTYPE, offset=HEADER.size).reshape(count, width)
