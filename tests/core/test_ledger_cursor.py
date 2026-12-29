"""core/ledger_cursor.py -- a reader's memory of an append-only ledger: only what was appended is read.

North Star 5.1 (event-driven senses): "It reads only new bytes through a
persisted byte-offset and inode cursor, which survives log rotation." Each
read here is held against reading the files whole (the ring's own reader,
``turn_trace.ring_records``). Temporary files only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import ledger_cursor as lc
from backend.core import turn_trace as tt


def line(n: int, **more: Any) -> str:
    return json.dumps({"n": n, **more}) + "\n"


def add(path: Path, text: str) -> int:
    """Append *text* as it is (no newline is translated); the bytes written."""
    data = text.encode("utf-8")
    with open(path, "ab") as fh:
        fh.write(data)
    return len(data)


def ns(found: List[Dict[str, Any]]) -> List[int]:
    return [r["n"] for r in found]


# -- appended ------------------------------------------------------------------------------------------

def test_a_read_takes_only_what_was_appended(tmp_path):
    path, kept = tmp_path / "l.jsonl", lc.Kept()
    first = add(path, line(1) + line(2))
    assert ns(kept.records([path])) == [1, 2] and kept.bytes_read == first
    assert ns(kept.records([path])) == [1, 2] and kept.bytes_read == 0          # nothing new: nothing read
    more = add(path, line(3))
    assert ns(kept.records([path])) == [1, 2, 3] and kept.bytes_read == more
    assert kept.records([path]) == tt.ring_records(path)


def test_each_read_gives_its_own_list_of_the_records_held(tmp_path):
    path, kept = tmp_path / "l.jsonl", lc.Kept()
    add(path, line(1))
    first = kept.records([path])
    first.append({"n": "mine"})
    second = kept.records([path])
    assert ns(second) == [1] and second[0] is first[0]


def test_a_last_line_without_its_newline_waits_for_the_next_read(tmp_path):
    path, kept = tmp_path / "l.jsonl", lc.Kept()
    add(path, line(1) + '{"n": 2')
    assert ns(kept.records([path])) == [1]
    rest = add(path, ', "late": true}\n')
    assert kept.records([path]) == [{"n": 1}, {"n": 2, "late": True}]
    assert kept.bytes_read == len('{"n": 2') + rest                             # the unfinished line is read again
    add(path, '{"n": 3}')                                                       # whole, but its writer is not done
    assert ns(kept.records([path])) == [1, 2]
    add(path, "\n")
    assert ns(kept.records([path])) == [1, 2, 3] == ns(tt.ring_records(path))


def test_lines_that_hold_no_object_are_skipped_as_the_whole_reader_skips_them(tmp_path):
    path, kept = tmp_path / "l.jsonl", lc.Kept()
    add(path, line(1) + "not json\n" + "[1, 2]\n" + "\n" + '"words"\n' + line(2))
    assert ns(kept.records([path])) == [1, 2] == ns(tt.ring_records(path))
    assert lc.json_object(b'{"a": 1}\r') == {"a": 1}                            # a line as Windows ends it
    assert lc.json_object(b"\xff\xfe{}") is None and lc.json_object(b"") is None and lc.json_object(b"7") is None


# -- truncated, written again, replaced ------------------------------------------------------------------

def test_a_file_cut_short_is_read_whole_again(tmp_path):
    path, kept = tmp_path / "l.jsonl", lc.Kept()
    whole = add(path, line(1) + line(2) + line(3))
    kept.records([path])
    with open(path, "r+b") as fh:
        fh.truncate(whole - len(line(3)))                                       # the same file, shorter
    assert ns(kept.records([path])) == [1, 2] and kept.bytes_read == whole - len(line(3))
    path.write_bytes(b"")
    assert kept.records([path]) == [] and kept.bytes_read == 0


def test_a_file_written_again_in_place_is_read_whole_though_it_is_longer(tmp_path):
    path, kept = tmp_path / "l.jsonl", lc.Kept()
    add(path, line(1) + line(2))
    assert ns(kept.records([path])) == [1, 2]
    was = os.stat(path).st_ino
    with open(path, "r+b") as fh:                                               # same identity, other lines
        fh.truncate(0)
        fh.write((line(7) + line(8) + line(9)).encode("utf-8"))
    assert os.stat(path).st_ino == was
    assert ns(kept.records([path])) == [7, 8, 9] == ns(tt.ring_records(path))
    assert kept.bytes_read == os.stat(path).st_size


def test_a_file_replaced_by_another_is_read_whole_though_it_begins_the_same(tmp_path):
    path, kept = tmp_path / "l.jsonl", lc.Kept()
    add(path, line(1) + line(2))
    kept.records([path])
    other = tmp_path / "other.jsonl"
    whole = add(other, line(1) + line(2) + line(5))
    os.replace(other, path)                                                     # only its identity tells
    assert ns(kept.records([path])) == [1, 2, 5] and kept.bytes_read == whole


# -- gone ------------------------------------------------------------------------------------------------

def test_a_file_that_is_not_there_has_no_records_and_nothing_is_held_for_it(tmp_path):
    path, kept = tmp_path / "none.jsonl", lc.Kept()
    assert kept.records([path]) == [] and kept.bytes_read == 0 and kept._held == {}
    add(path, line(1))
    assert ns(kept.records([path])) == [1] and len(kept._held) == 1
    path.unlink()
    assert kept.records([path]) == [] and kept._held == {}
    add(path, line(2))
    assert ns(kept.records([path])) == [2]
    assert kept.records([tmp_path]) == []                                       # a folder is no ledger
    assert kept.records([]) == []


# -- the ring ----------------------------------------------------------------------------------------------

def test_a_rotated_ring_is_read_on_under_its_new_name(tmp_path):
    live, kept = tmp_path / "t.jsonl", lc.Kept()
    older, _live = parts = tt.ring_parts(live)
    add(live, line(1) + line(2))
    assert ns(kept.records(parts)) == [1, 2]
    add(live, line(3))                                                          # appended, then rotated, unread
    os.replace(live, older)
    new = add(live, line(4))
    assert ns(kept.records(parts)) == [1, 2, 3, 4] == ns(tt.ring_records(live))
    assert kept.bytes_read == len(line(3)) + new                                # read on, and the new file whole
    os.replace(live, older)                                                     # again: the oldest file is gone
    add(live, line(5))
    assert ns(kept.records(parts)) == [4, 5] == ns(tt.ring_records(live))
    assert kept.bytes_read == len(line(5)) and len(kept._held) == 2


@pytest.mark.parametrize("every", [1, 3, 40])
def test_every_read_of_a_ring_is_what_reading_it_whole_is(tmp_path, every):
    live, kept = tmp_path / "ring.jsonl", lc.Kept()
    for n in range(120):
        tt.append_ring(live, json.dumps({"n": n, "pad": "x" * (n % 7)}), most_bytes=400)
        if n % every == 0:                                                      # a read may miss whole rotations
            assert kept.records(tt.ring_parts(live)) == tt.ring_records(live), n
    assert kept.records(tt.ring_parts(live)) == tt.ring_records(live)
    assert tt.ring_parts(live)[0].exists()                                      # it did rotate


# -- what is kept of a line ------------------------------------------------------------------------------

def test_what_is_kept_is_the_shape_asked_and_a_shape_that_raises_changes_nothing(tmp_path):
    path, kept = tmp_path / "l.jsonl", lc.Kept(lambda read: read["n"])
    add(path, line(1) + line(2))
    assert kept.records([path]) == [1, 2]
    add(path, '{"m": 3}\n')
    with pytest.raises(KeyError):
        kept.records([path])
    [held] = kept._held.values()
    assert held.records == [1, 2] and held.offset == len(line(1) + line(2))


def test_the_trace_reader_with_a_memory_gives_the_turns_it_gives_without(tmp_path):
    live, kept = tmp_path / "turn-traces.jsonl", tt.kept_turns()
    raw = {"schema": "turn_trace.1", "session": "s1", "text": "open my private note", "spans": [], "stalls": []}
    tt.append_ring(live, json.dumps(raw), most_bytes=10_000)
    assert tt.records(live, kept=kept) == tt.records(live) and "private" not in json.dumps(tt.records(live, kept=kept))
    tt.append_ring(live, json.dumps({**raw, "session": "s2"}), most_bytes=10_000)
    assert [t["session"] for t in tt.records(live, kept=kept)] == ["s1", "s2"]
    assert tt.records(live, kept=kept) == tt.records(live) and kept.bytes_read == 0
    assert tt.ring_parts(live) == (tmp_path / "turn-traces.jsonl.1", live)
    assert {"kept_turns", "ring_parts"} <= set(tt.__all__)
