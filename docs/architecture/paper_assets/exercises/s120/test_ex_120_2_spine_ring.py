"""Tests for Exercise 120.2. Run: pytest docs/architecture/paper_assets/exercises/s120 -k ex_120_2"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_120_2_spine_ring")


def seqs(batch):
    return [e["seq"] for e in batch.events]


def fill(ring, sizes):
    for n in sizes:
        ring.append([{"kind": "op.phase", "say": "x"}] * n)


def test_numbering_and_segments_that_overflow():
    r = m.SpineRing(segment_events=3, max_events=100)
    assert r.last_seq() == 0
    assert r.append([{"say": "a"}, {"say": "b"}]) == (1, 2)
    assert r.append([{"say": "c"}, {"say": "d"}]) == (3, 4)     # into the same segment: it holds 4
    assert r.append([{"say": "e"}]) == (5, 5)                   # full, so a new segment
    assert r.segments() == [(1, 4), (5, 1)]
    assert r.last_seq() == 5
    rec = {"say": "z"}
    r.append([rec])
    assert rec == {"say": "z"}                                  # the caller's dict is not changed
    with pytest.raises(ValueError):
        r.append([])


def test_retention_drops_whole_segments_and_never_the_newest():
    r = m.SpineRing(segment_events=2, max_events=4)
    fill(r, [3, 1, 2])                                          # as the real ring does
    assert r.segments() == [(4, 3)]
    r = m.SpineRing(segment_events=2, max_events=4)
    fill(r, [1] * 9)
    assert r.segments() == [(7, 2), (9, 1)]                     # 5..9 would be 5 events, over 4


def test_a_reader_inside_the_ring_loses_nothing_and_limits_hold():
    r = m.SpineRing(segment_events=2, max_events=100)
    fill(r, [1] * 7)
    b = r.read(2, limit=3)
    assert seqs(b) == [3, 4, 5] and b.lost == 0 and b.after == 5
    b = r.read(5)
    assert seqs(b) == [6, 7] and b.after == 7
    b = r.read(7)
    assert b.events == () and b.lost == 0 and b.after == 7
    assert seqs(r.read(0, limit=0)) == [1]                     # a limit is at least 1


def test_a_reader_behind_the_ring_is_told_what_it_lost():
    r = m.SpineRing(segment_events=2, max_events=4)
    fill(r, [1] * 9)                                            # keeps 7..9
    b = r.read(1)
    assert seqs(b) == [7, 8, 9] and b.lost == 5 and b.after == 9
    b = r.read(-10)
    assert b.lost == 6 and seqs(b)[0] == 7
    assert m.SpineRing().read(7) == m.Batch((), 0, 7)
    assert m.SpineRing().read(-3) == m.Batch((), 0, 0)


def test_publisher_refuses_drops_and_says_so_first():
    r = m.SpineRing(segment_events=10, max_events=100)
    p = m.Publisher(r, queue_max=3, batch_max=2)
    assert not p.publish("op.thought", "a model's reasoning")   # not a declared kind
    assert not p.publish(m.DROPPED, "forged")
    assert p.refused == 2
    assert [p.publish("op.phase", str(i)) for i in range(5)] == [True, True, True, False, False]
    assert p.dropped == 2
    assert p.drain_once() == 3                                  # the notice plus two events
    first = r.read(0).events[0]
    assert first["kind"] == m.DROPPED and first["data"] == {"count": 2} and p.dropped == 0
    assert p.drain_once() == 1 and p.drain_once() == 0
    assert [e["say"] for e in r.read(0).events[1:]] == ["0", "1", "2"]


def test_tools_diffs_and_plans_are_declared_now():
    """Undeclared when §120 was written; on the stream by 1 January 2027 (Table 122-4)."""
    p = m.Publisher(m.SpineRing())
    for kind in ("op.tool", "op.diff", "op.undone", "plan.waiting", "plan.resolved"):
        assert p.publish(kind, "x")
    assert p.refused == 0 and p.drain_once() == 5


def test_the_notice_rides_with_the_next_batch_only():
    r = m.SpineRing()
    p = m.Publisher(r, queue_max=1)
    assert p.drain_once() == 0 and r.last_seq() == 0            # nothing queued: nothing written
    p.publish("op.phase", "a")
    p.publish("op.phase", "b")                                  # dropped
    p.dropped += 2                                              # as if two more went while writing
    assert p.drain_once() == 2 and p.dropped == 0
    assert r.read(0).events[0]["data"] == {"count": 3}
    p.dropped = 1                                               # a drop with an empty queue
    assert p.drain_once() == 0 and p.dropped == 1               # the notice waits for an event
    p.publish("op.phase", "c")
    assert p.drain_once() == 2
    assert [e["kind"] for e in r.read(2).events] == [m.DROPPED, "op.phase"]


def test_follow_catches_up_across_limits():
    r = m.SpineRing(segment_events=3, max_events=6)
    fill(r, [2] * 6)
    got, lost, after = m.follow(r, 0, limit=2)
    assert lost == r.segments()[0][0] - 1
    assert got == list(range(lost + 1, 13)) and after == 12
    assert m.follow(r, 12) == ([], 0, 12)


def test_random_runs_account_for_every_number_once():
    rng = random.Random(1202)
    for _ in range(150):
        seg, cap = rng.randint(1, 5), rng.randint(1, 20)
        r = m.SpineRing(segment_events=seg, max_events=cap)
        after, seen, lost_total = 0, [], 0
        for _ in range(rng.randint(1, 60)):
            oldest = r.segments()[0][0] if r.segments() else 1
            r.append([{"kind": "op.phase", "say": "x"}] * rng.randint(1, 4))
            kept = r.segments()
            held = r.last_seq() - kept[0][0] + 1
            assert sum(c for _, c in kept) == held              # contiguous, nothing doubled
            assert len(kept) == 1 or held <= cap
            if kept[0][0] != oldest:                            # this append retired a segment
                assert held > cap - (seg + 3)                   # a segment holds at most seg - 1 + 4
            if rng.random() < 0.4:
                b = r.read(after, limit=rng.randint(1, 6))
                assert seqs(b) == list(range(after + b.lost + 1, b.after + 1))
                seen += seqs(b)
                lost_total += b.lost
                after = b.after
        assert len(seen) + lost_total == after and seen == sorted(set(seen))


SECTION = dict(max_events=7, max_age_s=604800, segment_events=3, queue_max=8, batch_max=4,
               lock_timeout_s=2.0, say_max_chars=160, event_max_bytes=8192, id_block=4,
               poll_min_s=0.05, poll_max_s=2.0, read_max=500, op_refs_max=512, turn_refs_max=256,
               who={"kernel": "JARVIS"}, reserve={"kernel": ["turn"]})


@pytest.mark.oracle
def test_kinds_match_the_real_spine():
    es = pytest.importorskip("backend.core.event_spine")
    assert m.KINDS == es.KINDS and m.DROPPED == es.DROPPED


@pytest.mark.oracle
def test_the_real_ring_keeps_and_reads_the_same(tmp_path):
    es = pytest.importorskip("backend.core.event_spine")
    s = es.parse(SECTION)
    real, mine = es.Ring(tmp_path / "spine", s), m.SpineRing(segment_events=3, max_events=7)
    rng = random.Random(1203)
    for _ in range(25):
        records = [{"kind": "op.phase", "say": "x"}] * rng.randint(1, 4)
        assert real.append(records) == mine.append(records)
        assert [f for f, _ in es._segments(tmp_path / "spine")] == [f for f, _ in mine.segments()]
        after, limit = rng.randint(-2, mine.last_seq() + 1), rng.randint(1, 5)
        a, b = real.read(after, limit), mine.read(after, limit)
        assert (seqs(a), a.lost, a.after) == (seqs(b), b.lost, b.after)
