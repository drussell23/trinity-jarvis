"""Vectors cross the socket as float32 bytes that say which space they are in."""
from __future__ import annotations

import struct

import numpy as np
import pytest

from backend.core.embedder import vectors as v

DIGEST = "ab" * 32


@pytest.fixture
def rows():
    return np.random.default_rng(7).random((3, 384), dtype=np.float32)


def test_the_same_numbers_come_back_read_only_and_without_a_copy(rows):
    raw = bytearray(v.pack(rows, DIGEST))
    back = v.unpack(raw, digest=DIGEST, dim=384)
    assert back.dtype == np.dtype("<f4") and np.array_equal(back, rows)
    assert not back.flags.owndata and not back.flags.writeable


def test_the_bytes_are_little_endian_float32_after_the_header():
    raw = v.pack(np.array([[1.0, -2.0]], np.float32), DIGEST)
    assert raw[-8:] == struct.pack("<ff", 1.0, -2.0) and len(raw) == v.HEADER.size + 8


def test_one_vector_costs_little_more_than_its_numbers(rows):
    assert len(v.pack(rows[:1], DIGEST)) <= 384 * 4 + 64


def test_another_space_or_dimension_is_refused(rows):
    raw = v.pack(rows, DIGEST)
    with pytest.raises(v.SpaceMismatch):
        v.unpack(raw, digest="cd" * 32, dim=384)
    with pytest.raises(v.VectorsMalformed, match="dim"):
        v.unpack(raw, digest=DIGEST, dim=383)


@pytest.mark.parametrize("cut", [0, 10, 47, 48, -1, -4])
def test_a_cut_frame_is_refused(rows, cut):
    with pytest.raises(v.VectorsMalformed):
        v.unpack(v.pack(rows, DIGEST)[:cut], digest=DIGEST, dim=384)


def test_a_longer_frame_is_refused(rows):
    with pytest.raises(v.VectorsMalformed):
        v.unpack(v.pack(rows, DIGEST) + b"\0\0\0\0", digest=DIGEST, dim=384)


@pytest.mark.parametrize("at", [0, 1])
def test_another_version_or_number_type_is_refused(rows, at):
    raw = bytearray(v.pack(rows, DIGEST))
    raw[at] ^= 0x7F
    with pytest.raises(v.VectorsMalformed):
        v.unpack(bytes(raw), digest=DIGEST, dim=384)


@pytest.mark.parametrize("bad", [np.nan, np.inf])
def test_a_vector_that_is_not_numbers_is_never_sent(rows, bad):
    rows[1, 5] = bad
    with pytest.raises(v.VectorsMalformed):
        v.pack(rows, DIGEST)


def test_only_a_table_of_vectors_is_sent(rows):
    with pytest.raises(v.VectorsMalformed):
        v.pack(rows[0], DIGEST)


def test_no_vectors_is_an_empty_table():
    assert v.unpack(v.pack(np.empty((0, 384), np.float32), DIGEST), digest=DIGEST, dim=384).shape == (0, 384)
