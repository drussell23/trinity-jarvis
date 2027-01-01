"""The event spine: one numbered stream, a publisher that never waits, readers that cost it nothing.

Cockpit spec section 9 and lock L4 (2026-12-07): the cockpit, the supervisor's
log and the backlog told one story from three sources under three sets of
names. ``backend.core.event_spine`` is the one stream:

* one sequence, contiguous across threads and processes, in 0600 files;
* a publisher that costs its caller an enqueue and never raises or blocks;
* a bounded ring (count, age, queue) that says what it let go;
* shared ``f-`` / ``i-`` / ``o-`` identifiers, never given out twice;
* readers with their own positions, told what they missed.
"""
from __future__ import annotations

import json
import logging
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from backend.core import event_spine as es, policy_file
from backend.core.ouroboros.governance.cross_process_jsonl import flock_critical_section

REPO = Path(__file__).resolve().parents[2]
# The policy's own section first, so a key the spine comes to require is present here too;
# only the sizes and timings these tests need are their own.
POLICY = {
    **policy_file.section("event_spine"),
    "max_events": 50, "max_age_s": 3600, "segment_events": 10, "queue_max": 64, "batch_max": 8,
    "lock_timeout_s": 0.3, "say_max_chars": 40, "event_max_bytes": 600, "id_block": 4,
    "poll_min_s": 0.01, "poll_max_s": 0.05, "read_max": 100, "op_refs_max": 3, "turn_refs_max": 4,
    "reserve": {"kernel": ["finding"], "ov": ["finding", "op"]},
}


def settings(**changes):
    s = es.parse({**POLICY, **changes})
    assert s is not None
    return s


S = settings()


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "event_spine"


@pytest.fixture
def spine(folder):
    made = es.Spine("ov", S, folder)
    made.start()
    yield made
    made.close()


def said(n):
    return {"at": 1.0, "role": "ov", "kind": "op.phase", "who": "O+V", "say": f"event {n}"}


def fill(ring, count):
    for n in range(count):
        ring.append([said(n)])


def seqs(batch):
    return [e["seq"] for e in batch.events]


# -- the policy -----------------------------------------------------------------------------------------

def test_the_shipped_policy_holds():
    from backend.core import policy_file
    shipped = es.parse(policy_file.section("event_spine"))
    assert shipped is not None and set(shipped.who) == {"kernel", "ov"}
    assert "op" in shipped.reserve["ov"] and shipped.poll_min_s <= shipped.poll_max_s


@pytest.mark.parametrize("change", [
    {"max_events": 0}, {"max_events": True}, {"max_events": 2.5}, {"max_age_s": 0}, {"max_age_s": "7d"},
    {"segment_events": 0}, {"queue_max": 0}, {"batch_max": 0}, {"lock_timeout_s": -1}, {"say_max_chars": 15},
    {"event_max_bytes": 511}, {"id_block": 1}, {"poll_min_s": 0}, {"poll_min_s": 1, "poll_max_s": 0.5},
    {"read_max": 0}, {"op_refs_max": 0}, {"turn_refs_max": 0}, {"who": []}, {"reserve": {"nobody": ["op"]}},
    {"reserve": {"ov": ["ops"]}}, {"reserve": {"ov": "op"}}, {"reserve": []},
])
def test_a_policy_that_does_not_hold_is_no_policy(change):
    assert es.parse({**POLICY, **change}) is None


@pytest.mark.parametrize("role,label", [("Bad Role", "x"), ("ov", ""), ("ov", "   "), ("ov", "x" * 13), ("ov", 3),
                                        ("9lives", "x"), ("a" * 41, "x")])
def test_a_role_or_label_that_is_not_one_is_no_policy(role, label):
    """Nothing else is wrong with these policies: no role reserves, so only the name or label can fail."""
    assert es.parse({**POLICY, "reserve": {}, "who": {"kernel": "JARVIS", "ov": "O+V"}}) is not None
    assert es.parse({**POLICY, "reserve": {}, "who": {"kernel": "JARVIS", role: label}}) is None


def test_a_label_of_twelve_characters_holds_and_is_kept_trimmed():
    s = es.parse({**POLICY, "reserve": {}, "who": {"kernel": "  " + "k" * 12 + " ", "a" * 40: "x"}})
    assert s is not None and s.who == {"kernel": "k" * 12, "a" * 40: "x"}


@pytest.mark.parametrize("key", sorted(POLICY))
def test_every_key_is_required(key):
    assert es.parse({k: v for k, v in POLICY.items() if k != key}) is None


def test_the_bounds_at_their_lowest_hold():
    low = es.parse({**POLICY, "max_events": 1, "segment_events": 1, "queue_max": 1, "batch_max": 1,
                    "say_max_chars": 16, "event_max_bytes": 512, "id_block": 2, "read_max": 1, "op_refs_max": 1, "turn_refs_max": 1,
                    "poll_min_s": 0.5, "poll_max_s": 0.5})
    assert low is not None and low.id_block == 2 and low.poll_max_s == 0.5


def test_no_policy_means_nothing_is_published_or_read(monkeypatch, caplog):
    es.reset_for_tests()
    monkeypatch.setattr("backend.core.policy_file.section", lambda name: None)
    caplog.set_level("WARNING", logger=es.logger.name)
    assert es.attach("ov") is None and es.follow_into_log() is None
    assert es.publish("op.phase", "plan", id="o-1") is False and es.new_id("op") is None
    assert es.read(7) == es.Batch((), 0, 7) and es.find("o-1") == []
    assert caplog.text.count("does not hold") == 1                      # said once, not per call
    es.reset_for_tests()


# -- the ring: one sequence in private files ---------------------------------------------------------------

def test_events_are_numbered_from_one_in_private_files(folder):
    ring = es.Ring(folder, S)
    assert ring.last_seq() == 0 and ring.read() == es.Batch((), 0, 0)
    assert ring.append([said(1), said(2)]) == (1, 2) and ring.append([said(3)]) == (3, 3)
    assert seqs(ring.read()) == [1, 2, 3] and ring.last_seq() == 3
    files = sorted(folder.glob("events-*.jsonl"))
    assert [f.name for f in files] == ["events-000000000001.jsonl"]
    assert oct(files[0].stat().st_mode & 0o777) == "0o600" and oct(folder.stat().st_mode & 0o777) == "0o700"


def test_a_segment_rolls_when_full_and_the_numbering_goes_on(folder):
    ring = es.Ring(folder, S)
    fill(ring, 25)
    assert [f.name for f in sorted(folder.glob("events-*.jsonl"))] == [
        "events-000000000001.jsonl", "events-000000000011.jsonl", "events-000000000021.jsonl"]
    assert seqs(ring.read()) == list(range(1, 26))


def test_a_batch_larger_than_a_segment_keeps_one_sequence(folder):
    ring = es.Ring(folder, S)
    assert ring.append([said(n) for n in range(23)]) == (1, 23)
    assert ring.append([said(99)]) == (24, 24)                         # the full segment rolled
    assert seqs(ring.read()) == list(range(1, 25))


def test_the_oldest_segments_go_past_the_count_and_the_reader_is_told(folder):
    ring = es.Ring(folder, S)
    fill(ring, 75)
    batch = ring.read(0)
    assert batch.lost == seqs(batch)[0] - 1 > 0 and seqs(batch)[-1] == 75
    assert 75 - seqs(batch)[0] + 1 <= S.max_events + S.segment_events   # whole segments are the grain
    assert seqs(batch) == list(range(seqs(batch)[0], 76))               # nothing missing inside what is kept


def test_exactly_the_bound_keeps_everything(folder):
    ring = es.Ring(folder, S)
    fill(ring, S.max_events)
    assert ring.read(0).lost == 0 and len(ring.read(0).events) == S.max_events


def _segments_seen_before(monkeypatch, ring, then):
    """The reader lists the segments, *then* happens, and only then are they opened."""
    real = es._segments

    def listing(folder):
        found = real(folder)
        monkeypatch.setattr(es, "_segments", real)
        then()
        return found
    monkeypatch.setattr(es, "_segments", listing)


def test_a_segment_retired_while_it_is_being_read_is_counted_as_lost(folder, monkeypatch):
    """The reader takes no lock, so a writer may delete a segment between its listing and its reading."""
    ring = es.Ring(folder, settings(segment_events=2, max_events=4))
    fill(ring, 4)
    _segments_seen_before(monkeypatch, ring, lambda: ring.append([said(5), said(6)]))
    batch = ring.read(1)
    assert (seqs(batch), batch.lost, batch.after) == ([3, 4], 1, 4)     # 2 went with its segment
    assert (seqs(ring.read(4)), ring.read(4).lost) == ([5, 6], 0)       # and is counted once


def test_a_reader_whose_segment_was_retired_mid_read_says_so_in_the_log(folder, monkeypatch, caplog):
    ring = es.Ring(folder, settings(segment_events=2, max_events=4))
    fill(ring, 4)
    es.save_position(folder, es.LOG_READER, 1)
    reader = es.Follower(es.LOG_READER, es._into_log, ring.s, folder)
    _segments_seen_before(monkeypatch, ring, lambda: ring.append([said(5), said(6)]))
    caplog.set_level("WARNING", logger="jarvis.spine")
    assert reader.step() == 3 and es.saved_position(folder, es.LOG_READER) == 4
    assert [r.getMessage() for r in caplog.records] == ["spine   1 event(s) were not kept before this reader saw them"]


def test_a_damaged_line_between_events_is_counted_as_lost_once(folder):
    ring = es.Ring(folder, S)
    fill(ring, 5)
    path = folder / "events-000000000001.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join([*lines[:2], b"not json at all\n", *lines[3:]]))
    assert (seqs(ring.read()), ring.read().lost, ring.read().after) == ([1, 2, 4, 5], 1, 5)
    first, rest = ring.read(0, limit=2), ring.read(2)
    assert (first.lost, seqs(rest), rest.lost) == (0, [4, 5], 1)        # by the read that passes over it


def test_every_number_is_given_or_counted_whatever_a_writer_does_meanwhile(folder, monkeypatch):
    rng = random.Random(1204)
    ring = es.Ring(folder, settings(segment_events=3, max_events=7))
    fill(ring, 7)
    after, given, lost = 0, [], 0
    for _ in range(300):
        if rng.random() < 0.6:
            more = [said(n) for n in range(rng.randint(1, 5))]
            _segments_seen_before(monkeypatch, ring, lambda: ring.append(more))
        batch = ring.read(after, limit=rng.randint(1, 6))
        assert len(batch.events) + batch.lost == batch.after - after
        given, lost, after = given + seqs(batch), lost + batch.lost, batch.after
    assert given == sorted(set(given)) and len(given) + lost == after and lost > 0


def test_segments_older_than_the_age_go_but_never_the_newest(folder):
    now = [1000.0]
    ring = es.Ring(folder, settings(max_age_s=100), clock=lambda: now[0])
    fill(ring, 25)
    for path in folder.glob("events-*.jsonl"):
        os.utime(path, (800.0, 800.0))                                  # all written 200 s ago
    ring.append([said(26)])                                             # the append touches the newest
    kept = sorted(f.name for f in folder.glob("events-*.jsonl"))
    assert kept == ["events-000000000021.jsonl"] and ring.last_seq() == 26
    assert ring.read(0).lost == 20


def test_a_segment_at_the_age_exactly_is_kept(folder):
    now = [1000.0]
    ring = es.Ring(folder, settings(max_age_s=100), clock=lambda: now[0])
    fill(ring, 11)
    first = folder / "events-000000000001.jsonl"
    os.utime(first, (900.0, 900.0))
    ring.append([said(12)])
    assert first.exists()


def test_the_newest_segment_is_kept_however_old_the_clock_says_it_is(folder):
    ring = es.Ring(folder, settings(max_age_s=100), clock=lambda: time.time() + 100000)
    fill(ring, 3)                                                       # every write is "too old" at once
    assert ring.last_seq() == 3 and seqs(ring.read()) == [1, 2, 3] and ring.append([said(4)]) == (4, 4)


def test_an_emptied_segment_tells_a_reader_what_went_before_it_once(folder):
    folder.mkdir()
    (folder / "events-000000000006.jsonl").write_bytes(b"")              # the ring let 1..5 go, then lost its tail
    ring = es.Ring(folder, S)
    assert ring.read(0) == es.Batch((), 5, 5) and ring.read(5) == es.Batch((), 0, 5)
    batches = []
    reader = es.Follower("behind", batches.append, S, folder)
    assert reader.step() == 5 and batches == [es.Batch((), 5, 5)]       # told, though there is nothing to show
    assert es.saved_position(folder, "behind") == 5 and reader.step() == 0 and len(batches) == 1
    assert ring.append([said(6)]) == (6, 6)


def test_a_whole_event_without_its_line_end_is_not_read_yet(folder):
    """The writer may still be mid-write, and a crash here is cut off and the
    number given again: a reader must never have seen it."""
    ring = es.Ring(folder, S)
    fill(ring, 2)
    with open(folder / "events-000000000001.jsonl", "ab") as fh:
        fh.write(json.dumps(dict(said(3), seq=3, say="never finished")).encode())
    assert seqs(ring.read()) == [1, 2]
    assert ring.append([said(3)]) == (3, 3) and [e["say"] for e in ring.read().events][-1] == "event 3"


def test_the_numbering_survives_an_emptied_ring(folder):
    ring = es.Ring(folder, settings(max_events=1, segment_events=1))
    fill(ring, 5)
    assert ring.last_seq() == 5 and len(list(folder.glob("events-*.jsonl"))) <= 2
    assert ring.append([said(6)]) == (6, 6)


def test_reading_after_a_position_and_up_to_a_limit(folder):
    ring = es.Ring(folder, S)
    fill(ring, 25)
    assert seqs(ring.read(20)) == [21, 22, 23, 24, 25]
    part = ring.read(8, limit=5)
    assert seqs(part) == [9, 10, 11, 12, 13] and part.after == 13 and part.lost == 0
    assert ring.read(25) == es.Batch((), 0, 25)
    assert ring.read(400).events == () and ring.read(400).lost == 0     # a position ahead of the ring loses nothing
    assert ring.read(-5, limit=0) == es.Batch(ring.read(0, limit=1).events, 0, 1)   # nonsense is clamped, nothing "lost"
    assert seqs(ring.read(-5, limit=0)) == [1]


def test_the_default_limit_is_the_policys(folder):
    ring = es.Ring(folder, settings(read_max=7))
    fill(ring, 25)
    assert len(ring.read().events) == 7


def test_a_half_written_line_is_not_read_and_is_cut_off_by_the_next_write(folder):
    ring = es.Ring(folder, S)
    fill(ring, 3)
    path = folder / "events-000000000001.jsonl"
    with open(path, "ab") as fh:
        fh.write(b'{"seq":4,"say":"half')                              # a crash mid-append
    assert seqs(ring.read()) == [1, 2, 3] and ring.last_seq() == 3
    assert ring.append([said(4)]) == (4, 4)
    assert seqs(ring.read()) == [1, 2, 3, 4] and b"half" not in path.read_bytes()


def test_a_damaged_last_line_never_makes_a_number_come_twice(folder):
    ring = es.Ring(folder, S)
    fill(ring, 3)
    with open(folder / "events-000000000001.jsonl", "ab") as fh:
        fh.write(b"not json at all\n")
    assert ring.last_seq() == 3 and ring.append([said(4)]) == (4, 4)
    assert seqs(ring.read()) == [1, 2, 3, 4]


@pytest.mark.parametrize("line", [b'{"seq":0}\n', b'{"seq":true}\n', b'{"seq":"4"}\n', b'[4]\n', b'{"say":"x"}\n'])
def test_a_line_that_is_not_a_numbered_event_is_passed_over(folder, line):
    ring = es.Ring(folder, S)
    fill(ring, 2)
    with open(folder / "events-000000000001.jsonl", "ab") as fh:
        fh.write(line)
    assert seqs(ring.read()) == [1, 2] and ring.append([said(3)]) == (3, 3)


def test_a_long_last_line_is_found_whole(folder):
    ring = es.Ring(folder, S)
    ring.append([said(1)])
    ring.append([dict(said(2), data={"big": "x" * 20000})])            # longer than the first look back
    assert ring.last_seq() == 2 and ring.append([said(3)]) == (3, 3)


def test_files_that_are_not_segments_are_left_alone(folder):
    ring = es.Ring(folder, S)
    ring.append([said(1)])
    for name in ("events-1.jsonl", "events-00000000000a.jsonl", "notes.txt", "events-000000000009.jsonl.tmp"):
        (folder / name).write_text("{}\n")
    assert ring.last_seq() == 1 and ring.append([said(2)]) == (2, 2)


def test_a_write_that_cannot_have_the_lock_writes_nothing(folder):
    ring = es.Ring(folder, S)
    ring.append([said(1)])
    held, release = threading.Event(), threading.Event()

    def holder():
        with flock_critical_section(folder / "events") as ok:
            assert ok
            held.set()
            release.wait(10)
    t = threading.Thread(target=holder)
    t.start()
    try:
        assert held.wait(10)
        with pytest.raises(es.SpineError, match="locked"):
            ring.append([said(2)])
        assert seqs(ring.read()) == [1]                                 # a reader never waits on the lock
    finally:
        release.set()
        t.join()
    assert ring.append([said(2)]) == (2, 2)


def test_eight_threads_make_one_contiguous_sequence(folder):
    ring = es.Ring(folder, settings(max_events=1000, lock_timeout_s=20))
    threads = [threading.Thread(target=lambda: [ring.append([said(n)]) for n in range(25)]) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert seqs(ring.read(0, limit=1000)) == list(range(1, 201))


_CHILD = """
import sys
from backend.core import event_spine as es
s = es.parse(__import__("json").loads(sys.argv[2]))
spine = es.Spine(sys.argv[3], s, sys.argv[1])
spine.start()
got = [spine.new_id("finding") for _ in range(10)]
for n in range(40):
    assert spine.publish("finding.opened", f"{sys.argv[3]} {n}", id=got[n % 10])
assert spine.flush(60)
spine.close()
print(" ".join(got))
"""


def test_two_processes_share_one_sequence_and_never_an_identifier(folder):
    policy = json.dumps({**POLICY, "max_events": 1000, "lock_timeout_s": 20,
                         "reserve": {"kernel": ["finding"], "ov": ["finding"]}})
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    children = [subprocess.Popen([sys.executable, "-c", _CHILD, str(folder), policy, role], cwd=str(REPO), env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for role in ("kernel", "ov")]
    ids = []
    for child in children:
        out, err = child.communicate(timeout=120)
        assert child.returncode == 0, err.decode()[-2000:]
        ids.extend(out.decode().split())
    assert len(ids) == 20 and len(set(ids)) == 20
    events = es.Ring(folder, settings(max_events=1000)).read(0, limit=1000).events
    assert [e["seq"] for e in events] == list(range(1, 81))
    assert {e["role"] for e in events} == {"kernel", "ov"}
    for role in ("kernel", "ov"):                                       # each process's own order is kept
        mine = [int(e["say"].split()[1]) for e in events if e["role"] == role]
        assert mine == list(range(40))


# -- identifiers --------------------------------------------------------------------------------------------

def test_identifiers_count_up_per_family_and_are_never_reused(folder):
    ids = es.Ids(es.Ring(folder, S), ["finding", "op"])
    ids.reserve("op")
    assert [ids.take("op") for _ in range(6)] == ["o-1", "o-2", "o-3", "o-4", "o-5", "o-6"]
    assert ids.take("finding") == "f-1" and ids.take("incident") == "i-1"
    assert ids.inline == 3                                              # op refill, finding, incident: each said
    other = es.Ids(es.Ring(folder, S), ["op"])
    assert other.take("op") == "o-9"                                    # after both reserved blocks


_ITS_FIRST_KIND = {"finding": "finding.opened", "incident": "incident.opened", "op": "op.started",
                   "turn": "turn.opened"}


def _number(ref):
    return int(ref.split("-", 1)[1])


@pytest.mark.parametrize("lost", [False, True], ids=["counter_kept", "counter_lost"])
@pytest.mark.parametrize("family", sorted(es.ID_PREFIX))
def test_a_restarted_spine_never_issues_a_number_it_issued_before(folder, family, lost):
    """Every family (o f i v): a spine that closed, and a new one over the
    same folder -- with its ids.json kept, or lost -- issues above every
    identifier the first one handed out and named on the stream."""
    first = es.Spine("ov", S, folder)
    first.start()
    issued = [first.new_id(family) for _ in range(S.id_block + 2)]      # past one block: a refill too
    assert first.publish(_ITS_FIRST_KIND[family], "named", id=issued[-1]) and first.flush(5)
    first.close()
    if lost:
        (folder / "ids.json").unlink()
    again = es.Spine("ov", S, folder)
    again.start()
    try:
        after = again.new_id(family)
    finally:
        again.close()
    assert after.startswith(es.ID_PREFIX[family] + "-") and _number(after) > max(map(_number, issued))


def test_a_family_without_identifiers_is_refused(folder):
    ids = es.Ids(es.Ring(folder, S), [])
    with pytest.raises(es.SpineError, match="not a family"):
        ids.take("backlog")


def test_a_lost_counter_restarts_above_every_identifier_the_ring_names(folder):
    ring = es.Ring(folder, S)
    ring.append([dict(said(1), id="o-41"), dict(said(2), id="o-7", refs=["o-63", "f-900"]), dict(said(3), id="f-2")])
    (folder / "ids.json").write_text("{broken")
    ids = es.Ids(ring, [])
    assert ids.take("op") == "o-64" and ids.take("finding") == "f-901" and ids.take("incident") == "i-1"


@pytest.mark.parametrize("kept", ['{"o": 0}', '{"o": -3}', '{"o": true}', '{"o": "9"}', '[]'])
def test_a_counter_that_is_not_a_count_is_not_trusted(folder, kept):
    ring = es.Ring(folder, S)
    ring.append([dict(said(1), id="o-5")])
    (folder / "ids.json").write_text(kept)
    assert es.Ids(ring, []).take("op") == "o-6"


def test_identifiers_that_cannot_be_reserved_are_an_error_not_a_guess(folder):
    ring = es.Ring(folder, S)
    ring.append([said(1)])
    (folder / "ids.json").mkdir()                                       # cannot be read or replaced as a file
    with pytest.raises(es.SpineError, match="no o- identifiers"):
        es.Ids(ring, []).take("op")


def test_unused_identifiers_are_handed_back_when_nobody_reserved_since(folder):
    first = es.Ids(es.Ring(folder, S), [])
    assert first.take("op") == "o-1"
    first.release()
    second = es.Ids(es.Ring(folder, S), [])
    assert second.take("op") == "o-2"                                   # o-2..o-4 came back
    third = es.Ids(es.Ring(folder, S), [])
    assert third.take("op") == "o-6"
    second.release()                                                    # third reserved since: skipped, not reused
    assert third.take("op") == "o-7" and es.Ids(es.Ring(folder, S), []).take("op") == "o-10"


def test_what_was_handed_back_is_never_given_out_by_the_one_who_handed_it_back(folder):
    first = es.Ids(es.Ring(folder, S), [])
    assert first.take("op") == "o-1"
    first.release()
    second = es.Ids(es.Ring(folder, S), [])
    assert second.take("op") == "o-2"
    assert first.take("op") == "o-6"                                    # not o-2: that is the second's now


def test_handing_back_two_blocks_returns_only_the_last_unbroken_run(folder):
    ids = es.Ids(es.Ring(folder, S), [])
    ids.reserve("op")
    assert ids.take("op") == "o-1" and ids.take("op") == "o-2"
    other = es.Ids(es.Ring(folder, S), [])
    assert other.take("op") == "o-5"
    ids.reserve("op")                                                   # holds o-3, o-4 and o-9..o-12
    ids.release()
    assert es.Ids(es.Ring(folder, S), []).take("op") == "o-9"
    assert es._last_run([3, 4, 9, 10, 11, 12]) == [9, 10, 11, 12] and es._last_run([5]) == [5]


def test_the_writer_refills_a_block_at_half(spine):
    assert spine.new_id("op") == "o-1" and spine.new_id("op") == "o-2"   # 2 of 4 left: at half
    assert spine.publish("op.phase", "plan", id="o-1") and spine.flush(5)
    deadline = time.monotonic() + 5
    while len(spine.ids._have["op"]) < 6 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [spine.new_id("op") for _ in range(6)] == [f"o-{n}" for n in range(3, 9)]
    assert spine.ids.inline == 0                                        # no caller waited on a file


@pytest.mark.parametrize("ref,answer", [("o-1", True), ("f-20", True), ("i-3", True), ("o-0", False),
                                         ("o-01", False), ("x-1", False), ("o1", False), ("o-1 ", False),
                                         (None, False), (7, False), ("O-1", False)])
def test_what_is_written_as_an_identifier(ref, answer):
    assert es.is_id(ref) is answer


# -- the publisher ----------------------------------------------------------------------------------------

def test_a_published_event_is_written_with_its_role_and_its_words(spine):
    assert spine.publish("op.started", "  fix the\n flaky   test ", id="o-1", refs=["f-3"], data={"n": 1})
    assert spine.flush(5)
    (event,) = spine.ring.read().events
    assert event == {"seq": 1, "at": event["at"], "role": "ov", "who": "O+V", "kind": "op.started", "id": "o-1",
                     "refs": ["f-3"], "say": "fix the flaky test", "data": {"n": 1}}


def test_a_plans_wait_is_told_under_its_operations_identifier(spine):
    assert spine.publish("plan.waiting", "its plan waits", id="o-3", data={"plan_sha256": "a" * 64})
    assert spine.publish("plan.resolved", "plan: plan_approved", id="o-3") and spine.flush(5)
    assert [(e["kind"], e["id"]) for e in spine.ring.read().events] == [("plan.waiting", "o-3"),
                                                                        ("plan.resolved", "o-3")]
    assert es.CARRIES == {"plan": "op"}


def test_who_can_be_named_by_the_publisher(spine):
    assert spine.publish("finding.opened", "the mic went quiet", id="f-1", who="hearing") and spine.flush(5)
    assert spine.ring.read().events[0]["who"] == "hearing"


@pytest.mark.parametrize("kind,fields", [
    ("op.exploded", {"id": "o-1"}),                     # not a kind of this stream
    ("spine.dropped", {}),                              # only the writer says this
    ("op.phase", {}),                                   # an op event without its identifier
    ("op.phase", {"id": "f-1"}),                        # ... or with another family's
    ("op.phase", {"id": "o-0"}),
    ("op.phase", {"id": 7}),
    ("backlog.filed", {"id": "o-1"}),                   # a family that carries none
    ("plan.waiting", {}),                               # a plan's events carry its op's identifier
    ("plan.resolved", {"id": "f-1"}),                   # ... and no other family's
    ("op.phase", {"id": "o-1", "refs": ["nope"]}),
    ("op.phase", {"id": "o-1", "refs": ["o-2", 5]}),
])
def test_an_event_outside_the_schema_is_refused_and_never_raised(spine, kind, fields, caplog):
    caplog.set_level("WARNING", logger=es.logger.name)
    assert spine.publish(kind, "words", **fields) is False
    assert spine.stats()["refused"] == 1 and spine.stats()["pending"] == 0 and "refused" in caplog.text
    assert spine.flush(1) and spine.ring.read().events == ()


@pytest.mark.parametrize("kind", ["op.tool", "op.diff", "op.undone"])
def test_what_an_op_did_on_the_way_is_said_under_its_identifier_or_refused(spine, kind):
    assert kind in es.KINDS and spine.publish(kind, "words", id="o-1", data={"op_id": "op-a"}) and spine.flush(5)
    (event,) = spine.ring.read().events
    assert (event["kind"], event["id"], event["data"]) == (kind, "o-1", {"op_id": "op-a"})
    assert spine.publish(kind, "words") is False and spine.publish(kind, "words", id="f-1") is False
    assert spine.stats()["refused"] == 2


@pytest.mark.parametrize("say", ["", "   \n ", None, 7, b"bytes"])
def test_an_event_that_says_nothing_in_words_is_refused(spine, say):
    assert spine.publish("backlog.filed", say) is False
    assert spine.flush(5) and spine.ring.read().events == ()


def test_a_long_sentence_is_cut_to_the_policys_length(spine):
    assert spine.publish("backlog.filed", "x" * 41) and spine.publish("backlog.filed", "y" * 40) and spine.flush(5)
    first, second = (e["say"] for e in spine.ring.read().events)
    assert first == "x" * 39 + "…" and second == "y" * 40


def test_data_that_is_too_large_or_cannot_be_written_is_left_out_and_said(spine):
    assert spine.publish("backlog.filed", "large", data={"blob": "z" * 5000})
    assert spine.publish("backlog.filed", "odd", data={"thing": object()})
    assert spine.publish("backlog.filed", "fine", data={"n": 1}) and spine.flush(5)
    large, odd, fine = spine.ring.read().events
    assert "data" not in large and large["data_left_out"] is True and large["say"] == "large"
    assert "data" not in odd and odd["data_left_out"] is True
    assert fine["data"] == {"n": 1} and "data_left_out" not in fine


def test_an_unknown_role_cannot_publish(folder):
    with pytest.raises(es.SpineError, match="not a role"):
        es.Spine("stranger", S, folder)


def test_publishing_never_waits_on_a_writer_that_is_stuck(folder):
    """The lock is held elsewhere for the whole test: the publisher's calls
    still return at once, and what the queue cannot hold is counted."""
    spine = es.Spine("ov", settings(queue_max=5, lock_timeout_s=0.2), folder)
    held, release = threading.Event(), threading.Event()

    def holder():
        os.makedirs(folder, exist_ok=True)
        with flock_critical_section(folder / "events") as ok:
            assert ok
            held.set()
            release.wait(30)
    t = threading.Thread(target=holder)
    t.start()
    try:
        assert held.wait(10)
        spine._thread = threading.Thread(target=spine._serve, daemon=True)
        spine._thread.start()
        began = time.monotonic()
        answers = [spine.publish("backlog.filed", f"goal {n}") for n in range(200)]
        assert time.monotonic() - began < 1.0                           # 200 publishes, no lock, no file
        assert answers.count(False) >= 150                              # the queue held a handful
    finally:
        release.set()
        t.join()
    assert spine.flush(10)
    spine.close()
    events = spine.ring.read().events
    notices = [e for e in events if e["kind"] == es.DROPPED]
    kept = [e for e in events if e["kind"] == "backlog.filed"]
    assert notices and sum(e["data"]["count"] for e in notices) + len(kept) + spine.stats()["dropped"] == 200
    assert notices[0]["role"] == "ov" and "not kept" in notices[0]["say"]


def test_a_full_queue_drops_counts_and_says_so_in_the_stream(folder):
    spine = es.Spine("ov", settings(queue_max=2), folder)               # the writer is not started yet
    assert [spine.publish("backlog.filed", f"goal {n}") for n in range(5)] == [True, True, False, False, False]
    assert spine.stats() == {"pending": 2, "dropped": 3, "written": 0, "refused": 0, "inline_id_reservations": 0}
    spine.start()
    assert spine.flush(5)
    spine.close()
    first, *rest = spine.ring.read().events
    assert first["kind"] == es.DROPPED and first["data"] == {"count": 3} and first["who"] == "O+V"
    assert [e["say"] for e in rest] == ["goal 0", "goal 1"]
    assert spine.stats()["dropped"] == 0 and spine.stats()["written"] == 3


def test_a_write_that_fails_is_counted_as_dropped_and_the_writer_lives_on(spine, monkeypatch, caplog):
    real, fail = spine.ring.append, [True]

    def append(records):
        if fail[0]:
            raise OSError("disk full")
        return real(records)
    monkeypatch.setattr(spine.ring, "append", append)
    caplog.set_level("WARNING", logger=es.logger.name)
    assert spine.publish("backlog.filed", "lost") and spine.flush(5)
    assert spine.stats()["dropped"] == 1 and spine.stats()["pending"] == 0 and "not written" in caplog.text
    fail[0] = False
    assert spine.publish("backlog.filed", "kept") and spine.flush(5)
    notice, kept = spine.ring.read().events
    assert notice["kind"] == es.DROPPED and notice["data"] == {"count": 1} and kept["say"] == "kept"


def test_a_failed_write_adds_to_the_drops_already_counted(folder, monkeypatch):
    spine = es.Spine("ov", settings(queue_max=2), folder)
    assert [spine.publish("backlog.filed", f"goal {n}") for n in range(5)].count(False) == 3
    monkeypatch.setattr(spine.ring, "append", lambda records: (_ for _ in ()).throw(OSError("disk full")))
    spine.start()
    assert spine.flush(5)
    assert spine.stats()["dropped"] == 5 and spine.stats()["written"] == 0
    monkeypatch.undo()
    spine.close()


def test_a_batch_is_one_write_of_at_most_the_policys_size(folder, monkeypatch):
    spine = es.Spine("ov", S, folder)
    sizes = []
    real = spine.ring.append
    monkeypatch.setattr(spine.ring, "append", lambda records: sizes.append(len(records)) or real(records))
    for n in range(20):
        assert spine.publish("backlog.filed", f"goal {n}")
    spine.start()
    assert spine.flush(5)
    spine.close()
    assert sizes == [8, 8, 4] and [e["say"] for e in spine.ring.read().events] == [f"goal {n}" for n in range(20)]


def test_flush_gives_up_at_its_deadline(folder):
    spine = es.Spine("ov", S, folder)                                   # no writer
    assert spine.publish("backlog.filed", "waiting")
    began = time.monotonic()
    assert spine.flush(0.1) is False and 0.05 < time.monotonic() - began < 2
    assert spine.flush(0) is False and spine.flush(-1) is False


def test_close_writes_what_is_queued_and_hands_identifiers_back(folder):
    spine = es.Spine("ov", S, folder)
    spine.start()
    assert spine.new_id("op") == "o-1"
    for n in range(30):
        assert spine.publish("op.phase", f"phase {n}", id="o-1")
    spine.close()
    spine.close()                                                       # again: nothing to do
    assert len(spine.ring.read().events) == 30
    assert json.loads((folder / "ids.json").read_text()) == {"f": 1, "o": 2}


def test_eight_threads_publishing_lose_nothing(folder):
    spine = es.Spine("ov", settings(queue_max=2000, max_events=1000), folder)
    spine.start()
    threads = [threading.Thread(target=lambda k=k: [spine.publish("backlog.filed", f"{k}:{n}") for n in range(50)])
               for k in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert spine.flush(20)
    spine.close()
    events = spine.ring.read(0, limit=1000).events
    assert [e["seq"] for e in events] == list(range(1, 401))
    for k in range(8):
        assert [e["say"] for e in events if e["say"].startswith(f"{k}:")] == [f"{k}:{n}" for n in range(50)]


# -- readers -------------------------------------------------------------------------------------------------

def test_two_readers_keep_their_own_positions(folder):
    ring = es.Ring(folder, S)
    fill(ring, 5)
    seen = {"a": [], "b": []}
    a = es.Follower("a", lambda batch: seen["a"].extend(seqs(batch)), S, folder)
    b = es.Follower("b", lambda batch: seen["b"].extend(seqs(batch)), S, folder)
    assert a.step() == 5 and a.step() == 0
    fill(ring, 2)
    assert b.step() == 7 and a.step() == 2
    assert seen == {"a": [1, 2, 3, 4, 5, 6, 7], "b": [1, 2, 3, 4, 5, 6, 7]}
    assert es.saved_position(folder, "a") == 7 == es.saved_position(folder, "b")
    assert oct((folder / "cursors" / "a.json").stat().st_mode & 0o777) == "0o600"


def test_a_reader_goes_on_from_where_the_last_run_stopped(folder):
    ring = es.Ring(folder, S)
    fill(ring, 4)
    es.Follower("log", lambda batch: None, S, folder).step()
    fill(ring, 3)
    seen = []
    assert es.Follower("log", lambda batch: seen.extend(seqs(batch)), S, folder).step() == 3 and seen == [5, 6, 7]


def test_a_reader_that_fell_behind_the_ring_is_told_how_much_it_missed(folder):
    ring = es.Ring(folder, S)
    fill(ring, 5)
    batches = []
    reader = es.Follower("slow", batches.append, S, folder)
    reader.step()
    fill(ring, 90)
    reader.step()
    assert batches[1].lost > 0 and batches[1].lost + 5 + len(batches[1].events) == 95
    assert es.saved_position(folder, "slow") == 95


def test_a_handler_that_raises_costs_one_batch_not_the_reader(folder, caplog):
    ring = es.Ring(folder, S)
    fill(ring, 2)
    calls = []

    def handle(batch):
        calls.append(seqs(batch))
        if len(calls) == 1:
            raise RuntimeError("bad event")
    caplog.set_level("WARNING", logger=es.logger.name)
    reader = es.Follower("fragile", handle, S, folder)
    assert reader.step() == 2 and reader.errors == 1 and "was not handled" in caplog.text
    fill(ring, 1)
    assert reader.step() == 1 and calls == [[1, 2], [3]]


@pytest.mark.parametrize("name", ["", "Log", "a/b", "../x", "a.b", "x" * 41, "1st"])
def test_a_reader_needs_a_plain_name(folder, name):
    with pytest.raises(es.SpineError, match="not a reader's name"):
        es.Follower(name, lambda batch: None, S, folder)


@pytest.mark.parametrize("kept", ['{"after": -1}', '{"after": true}', '{"after": "3"}', '{}', "nope", "[1]"])
def test_a_saved_position_that_is_not_one_starts_from_the_beginning(folder, kept):
    (folder / "cursors").mkdir(parents=True)
    (folder / "cursors" / "r.json").write_text(kept)
    assert es.saved_position(folder, "r") == 0


def test_a_stopped_reader_costs_the_publisher_nothing(spine, folder):
    """A reader whose handler never returns: publishing and writing go on,
    and a second reader still gets everything."""
    stuck, release, seen = threading.Event(), threading.Event(), []

    def never(batch):
        stuck.set()
        release.wait(30)
    slow = es.Follower("stuck", never, S, folder)
    fast = es.Follower("fast", lambda batch: seen.extend(seqs(batch)), S, folder)
    slow.start()
    fast.start()
    try:
        assert spine.publish("backlog.filed", "first") and stuck.wait(10)
        began = time.monotonic()
        for n in range(40):
            assert spine.publish("backlog.filed", f"goal {n}")
        assert spine.flush(5) and time.monotonic() - began < 3
        deadline = time.monotonic() + 10
        while len(seen) < 41 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert seen == list(range(1, 42)) and spine.stats()["dropped"] == 0
    finally:
        release.set()
        slow.close()
        fast.close()
    assert not es._wakers


def test_a_reader_in_the_publishing_process_is_woken_not_polled(folder):
    slow = settings(poll_min_s=60, poll_max_s=60)                       # a poll would come far too late
    spine, seen = es.Spine("ov", slow, folder), []
    spine.start()
    reader = es.Follower("near", lambda batch: seen.extend(seqs(batch)), slow, folder)
    reader.start()
    try:
        time.sleep(0.3)                                                 # the reader is in its long wait now
        assert spine.publish("backlog.filed", "now") and spine.flush(5)
        deadline = time.monotonic() + 10
        while not seen and time.monotonic() < deadline:
            time.sleep(0.01)
        assert seen == [1]
    finally:
        reader.close()
        spine.close()


def test_a_reader_in_another_process_sees_a_write_by_polling(folder):
    """No wake reaches it (the ring is written directly, as another process
    would): it notices the file change and backs off while nothing changes."""
    ring, seen = es.Ring(folder, S), []
    reader = es.Follower("other", lambda batch: seen.extend(seqs(batch)), S, folder)
    reader.start()
    try:
        fill(ring, 3)
        deadline = time.monotonic() + 10
        while len(seen) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert seen == [1, 2, 3]
        fill(ring, 12)                                                  # across a segment roll
        while len(seen) < 15 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert seen == list(range(1, 16))
    finally:
        reader.close()
    assert reader._thread is None


def test_the_size_a_reader_watches_changes_with_every_write_and_roll(folder):
    ring = es.Ring(folder, S)
    sizes = [ring.size()]
    for n in range(21):
        ring.append([said(n)])
        sizes.append(ring.size())
    assert sizes[0] == 0 and len(set(sizes)) == len(sizes)


# -- /replay's lookup and the supervisor's log ---------------------------------------------------------------

def test_find_gives_every_kept_event_about_an_identifier_in_order(folder):
    ring = es.Ring(folder, S)
    ring.append([dict(said(1), id="o-1"), dict(said(2), id="o-2"), dict(said(3), id="f-1", refs=["o-1"])])
    fill(ring, 12)
    ring.append([dict(said(4), id="o-1"), dict(said(5), id="o-11")])
    assert [e["seq"] for e in ring.find("o-1")] == [1, 3, 16] and ring.find("o-9") == []
    assert ring.highest_id("o") == 11 and ring.highest_id("f") == 1 and ring.highest_id("i") == 0


@pytest.mark.parametrize("event,line", [
    ({"who": "O+V", "id": "o-82", "say": "plan"}, "O+V     o-82 plan"),
    ({"who": "sight", "id": "f-12", "say": "f-12 a red badge on Mail"}, "sight   f-12 a red badge on Mail"),
    ({"who": "O+V", "id": "o-82", "say": "started", "refs": ["f-12", "i-3"]}, "O+V     o-82 started · f-12 i-3"),
    ({"who": "O+V", "id": "o-82", "say": "from f-12", "refs": ["f-12"]}, "O+V     o-82 from f-12"),
    ({"who": "O+V", "say": "a goal was filed", "refs": ["o-4"]}, "O+V     a goal was filed · o-4"),
    ({"who": "a-longer-who", "say": "x"}, "a-longer-whox"),
    ({}, "        "),
])
def test_a_log_line_names_every_identifier_once(event, line):
    assert es.log_line(event) == line


def test_the_stream_reaches_the_log_with_every_identifier_searchable(folder, caplog):
    ring = es.Ring(folder, S)
    ring.append([dict(said(1), id="o-82", say="started", refs=["f-12"]), dict(said(2), id="o-83", say="plan"),
                 dict(said(3), id="o-82", say="completed")])
    caplog.set_level("INFO", logger="jarvis.spine")
    es.Follower(es.LOG_READER, es._into_log, S, folder).step()
    lines = [r.getMessage() for r in caplog.records if r.name == "jarvis.spine"]
    assert [l for l in lines if "o-82" in l] == ["O+V     o-82 started · f-12", "O+V     o-82 completed"]
    assert [l for l in lines if "f-12" in l] == ["O+V     o-82 started · f-12"] and len(lines) == 3
    assert all(r.levelno == logging.INFO for r in caplog.records if r.name == "jarvis.spine")


def test_what_the_log_reader_missed_is_said_in_the_log(folder, caplog):
    ring = es.Ring(folder, S)
    fill(ring, 95)
    caplog.set_level("INFO", logger="jarvis.spine")
    es.Follower(es.LOG_READER, es._into_log, S, folder).step()
    warned = [r for r in caplog.records if r.name == "jarvis.spine" and r.levelno == logging.WARNING]
    assert len(warned) == 1 and "were not kept" in warned[0].getMessage()


# -- one per process ------------------------------------------------------------------------------------------

@pytest.fixture
def process(folder, monkeypatch):
    es.reset_for_tests()
    monkeypatch.setattr(es, "settings", lambda: S)
    monkeypatch.setattr(es, "directory", lambda: folder)
    yield folder
    es.reset_for_tests()


def test_a_process_attaches_once_and_publishes_through_the_module(process, caplog):
    assert es.spine() is None and es.publish("backlog.filed", "too early") is False and es.new_id("op") is None
    first = es.attach("ov")
    assert first is not None and es.attach("kernel") is first and es.spine() is first
    assert es.new_id("op") == "o-1" and es.new_id("backlog") is None
    assert es.publish("op.started", "a goal", id="o-1") and first.flush(5)
    assert [e["say"] for e in es.read().events] == ["a goal"] and es.read(1).events == ()
    assert [e["seq"] for e in es.find("o-1")] == [1] and es.find("o-1; rm") == [] and es.find("q-1") == []


def test_the_log_follower_starts_once_and_writes_what_is_published(process, caplog):
    caplog.set_level("INFO", logger="jarvis.spine")
    attached = es.attach("kernel")
    reader = es.follow_into_log()
    assert reader is not None and es.follow_into_log() is reader
    assert es.publish("finding.opened", "the camera light is on", id=es.new_id("finding"), who="sight")
    assert attached.flush(5)
    deadline = time.monotonic() + 10
    while not any("f-1" in r.getMessage() for r in caplog.records) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [r.getMessage() for r in caplog.records if r.name == "jarvis.spine"] == [
        "sight   f-1 the camera light is on"]


def test_a_log_reader_with_no_kept_position_starts_at_the_rings_end(process, caplog):
    ring = es.Ring(process, S)
    fill(ring, 30)                                                      # what an earlier run left in the ring
    assert not es.has_position(process, es.LOG_READER)
    caplog.set_level("INFO", logger="jarvis.spine")
    attached = es.attach("kernel")
    assert es.follow_into_log() is not None and es.saved_position(process, es.LOG_READER) >= 30
    assert es.publish("backlog.filed", "the new one") and attached.flush(5)
    deadline = time.monotonic() + 10
    while not caplog.records and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [r.getMessage() for r in caplog.records if r.name == "jarvis.spine"] == ["JARVIS  the new one"]


def test_a_log_reader_with_a_kept_position_goes_on_from_it(process, caplog):
    ring = es.Ring(process, S)
    fill(ring, 5)
    es.save_position(process, es.LOG_READER, 3)
    assert es.has_position(process, es.LOG_READER)
    caplog.set_level("INFO", logger="jarvis.spine")
    es.attach("kernel")
    es.follow_into_log()
    deadline = time.monotonic() + 10
    while len(caplog.records) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [r.getMessage() for r in caplog.records if r.name == "jarvis.spine"] == [
        "O+V     event 3", "O+V     event 4"]


def test_only_this_streams_identifiers_are_looked_up(process):
    es.Ring(process, S).append([dict(said(1), id="q-1"), dict(said(2), id="o-1")])     # a foreign line in the ring
    assert es.find("q-1") == [] and [e["seq"] for e in es.find("o-1")] == [2]


def test_reading_starts_nothing(process):
    before = threading.active_count()
    assert es.read().events == () and es.find("o-1") == []
    assert threading.active_count() == before and not process.exists()
