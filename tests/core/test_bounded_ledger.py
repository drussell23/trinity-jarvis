"""A runtime ledger read by another process sees each new record (Senses -> O+V safeguard 1).

``bounded_ledger.BoundedLedger`` is written by one process (a runtime sense)
and read by another (O+V's sense sensor). It held what it first read for
the life of the reader, so a sense sensor in O+V's process never saw a
record the kernel wrote after its first pass. What is held is now known by
the file's identity, and read again when the file is no longer that one.

Two ledgers over one file stand for the two processes; files go to tmp_path.
"""
from __future__ import annotations

import json
import os
import time

from backend.core import bounded_ledger as bl

BOUNDS = {"max_records": 100, "max_age_s": 3600.0}


def _ledgers(tmp_path):
    path = tmp_path / "ledger.json"
    return (bl.BoundedLedger("test.1", lambda: path, lambda: BOUNDS),
            bl.BoundedLedger("test.1", lambda: path, lambda: BOUNDS), path)


def test_a_reader_elsewhere_sees_each_record_the_writer_keeps(tmp_path):
    writer, reader, _ = _ledgers(tmp_path)
    now = time.time()
    assert reader.records() == []
    assert writer.keep({"at": now, "n": 1})
    assert [r["n"] for r in reader.records()] == [1]
    assert writer.keep({"at": now, "n": 2})
    assert [r["n"] for r in reader.records()] == [1, 2]                  # before: still [1] forever


def test_the_writer_never_reads_back_its_own_write(tmp_path, monkeypatch):
    writer, _, path = _ledgers(tmp_path)
    now = time.time()
    writer.keep({"at": now, "n": 1})
    reads = []
    real = type(path).read_text

    def counted(self, *a, **k):
        reads.append(self)
        return real(self, *a, **k)
    monkeypatch.setattr(type(path), "read_text", counted)
    writer.keep({"at": now, "n": 2})
    assert [r["n"] for r in writer.records()] == [1, 2] and reads == []


def test_a_file_replaced_deleted_or_unreadable_is_followed(tmp_path):
    writer, reader, path = _ledgers(tmp_path)
    now = time.time()
    writer.keep({"at": now, "n": 1})
    assert len(reader.records()) == 1
    path.write_text(json.dumps({"schema": "test.1", "records": [{"at": now, "n": 7}, {"at": now, "n": 8}]}))
    assert [r["n"] for r in reader.records()] == [7, 8]
    os.remove(path)
    assert reader.records() == []                                        # gone: nothing held
    path.write_text("{not json")
    assert reader.records() == []                                        # unreadable: starts empty
    path.write_text(json.dumps({"schema": "test.1", "records": [{"at": now, "n": 9}]}))
    assert [r["n"] for r in reader.records()] == [9]                     # fixed: read again


def test_reset_forgets_what_is_held(tmp_path):
    writer, reader, path = _ledgers(tmp_path)
    writer.keep({"at": time.time(), "n": 1})
    reader.records()
    reader.reset()
    assert reader._held is None and [r["n"] for r in reader.records()] == [1]
