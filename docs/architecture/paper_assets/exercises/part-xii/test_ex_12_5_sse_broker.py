"""Tests for Exercise 12.5. Run: pytest docs/architecture/paper_assets/exercises/part-xii -k ex_12_5"""
from __future__ import annotations

import asyncio
import json
import random
import threading

import pytest

from _exlib import load

m = load("ex_12_5_sse_broker")


def drain(b, sub):
    out = []
    while True:
        f = b.next_frame(sub)
        if f is None:
            return out
        out.append(f)


def test_ids_history_and_rejected_types():
    b = m.Broker(history_maxlen=3)
    ids = [b.publish("task_created", "op-a", {"n": i}) for i in range(5)]
    assert ids == ["000000000001", "000000000002", "000000000003", "000000000004", "000000000005"]
    assert b.history_ids() == ids[2:]
    assert b.publish("no_such_type", "op-a") is None
    assert b.publish("heartbeat", "op-a") is None and b.publish("stream_lag", "op-a") is None
    assert b.history_ids() == ids[2:]
    b2 = m.Broker()
    s = b2.subscribe()
    b2.publish("task_created", None)
    b2.publish("task_created", 17)
    assert [f.op_id for f in drain(b2, s)] == ["", "17"]


def test_initial_seq_seeds_ids_and_bad_seeds_fall_back():
    assert m.Broker(initial_seq=500).publish("task_created", "x") == format(501, "012x")
    assert m.Broker(initial_seq=-4).publish("task_created", "x") == "000000000001"
    assert m.Broker(initial_seq="9").publish("task_created", "x") == "000000000001"


def test_overflow_drops_oldest_and_the_lag_frame_arrives():
    b = m.Broker(queue_maxsize=64)
    s = b.subscribe()
    ids = [b.publish("task_created", "op-a") for _ in range(70)]
    frames = drain(b, s)
    assert frames[0].event_type == "stream_lag" and frames[0].event_id is None
    assert frames[0].payload == {"dropped_since_last_ack": 6, "first_missed_event_id": ids[0],
                                 "subscriber_id": s.sub_id}
    assert [f.event_id for f in frames[1:]] == ids[6:]      # the NEWEST 64 survive
    assert b.dropped(s) == 6
    more = [b.publish("task_created", "op-a") for _ in range(66)]   # a second lag window
    frames = drain(b, s)
    assert frames[0].payload["dropped_since_last_ack"] == 2
    assert frames[0].payload["first_missed_event_id"] == more[0]
    assert [f.event_id for f in frames[1:]] == more[2:]
    assert b.dropped(s) == 8


def test_replay_longer_than_the_queue_is_complete_and_framed():
    b = m.Broker(queue_maxsize=64, history_maxlen=512)
    ids = [b.publish("task_created", "op-a" if i % 2 else "op-b") for i in range(300)]
    s = b.subscribe(last_event_id=ids[0])
    live = b.publish("task_completed", "op-a")
    frames = drain(b, s)
    assert frames[0].event_type == "replay_start"
    assert frames[0].payload == {"last_event_id": ids[0], "known": True, "replay_count": 299}
    assert [f.event_id for f in frames[1:300]] == ids[1:]
    assert frames[300].event_type == "replay_end" and frames[300].payload == {"replayed": 299}
    assert [f.event_id for f in frames[301:]] == [live]


def test_unknown_last_event_id_replays_whole_filtered_history():
    b = m.Broker(history_maxlen=4)
    ids = [b.publish("task_created", f"op-{i % 2}") for i in range(6)]
    s = b.subscribe(op_filter="op-1", last_event_id=ids[0])     # evicted, so unknown
    frames = drain(b, s)
    assert frames[0].payload == {"last_event_id": ids[0], "known": False, "replay_count": 2}
    assert frames[0].op_id == "op-1"
    assert [f.event_id for f in frames[1:-1]] == [ids[3], ids[5]]
    assert m.Broker().subscribe(last_event_id="") is not None
    b3 = m.Broker()
    b3.publish("task_created", "x")
    s3 = b3.subscribe(last_event_id=None)
    assert drain(b3, s3) == []


def test_sse_encoding_data_and_control_frames():
    f = m.Frame("00000000002a", "task_started", "op-x", {"title": "fix ü"}, "2026-11-06T00:00:00.000Z")
    want = ("id: 00000000002a\nevent: task_started\ndata: " + json.dumps({
        "schema_version": "1.0", "event_id": "00000000002a", "event_type": "task_started",
        "op_id": "op-x", "timestamp": "2026-11-06T00:00:00.000Z", "payload": {"title": "fix ü"}},
        ensure_ascii=False) + "\n\n").encode("utf-8")
    assert f.to_sse() == want
    b = m.Broker()
    s = b.subscribe(op_filter="op-x")
    hb = b.heartbeat(s)
    assert hb.payload == {"subscriber_count": 1} and hb.op_id == "op-x"
    assert not hb.to_sse().startswith(b"id:") and b"\nid:" not in hb.to_sse()
    assert hb.to_sse().startswith(b"event: heartbeat\ndata: ")


def test_subscriber_cap_and_unsubscribe():
    b = m.Broker(max_subscribers=2)
    a, c = b.subscribe(), b.subscribe(op_filter="")
    assert b.subscribe() is None and b.subscriber_count == 2
    assert c.op_filter is None
    b.publish("task_created", "x")
    b.unsubscribe(a)
    b.unsubscribe(a)
    assert b.subscriber_count == 1 and b.next_frame(a) is None
    assert b.subscribe() is not None


def test_filter_and_accounting_on_random_slow_readers():
    rng = random.Random(92)
    for trial in range(60):
        b = m.Broker(queue_maxsize=rng.choice([1, 3, 8]), history_maxlen=50)
        flt = rng.choice([None, "op-1"])
        s = b.subscribe(op_filter=flt)
        published, got = [], []
        for _ in range(400):
            if rng.random() < 0.7:
                op = rng.choice(["op-1", "op-2"])
                eid = b.publish("task_updated", op)
                if flt is None or op == flt:
                    published.append(eid)
            else:
                for _ in range(rng.randint(1, 4)):
                    f = b.next_frame(s)
                    if f:
                        got.append(f)
        got += drain(b, s)
        # Replay the reader's view: every lag frame announces exactly the ids skipped before the
        # next data frame, and nothing is delivered twice or out of order.
        i, pending, first = 0, 0, None
        for f in got:
            if f.event_type == "stream_lag":
                if pending == 0:
                    first = f.payload["first_missed_event_id"]
                pending += f.payload["dropped_since_last_ack"]
                continue
            j = published.index(f.event_id, i)
            assert j - i == pending, trial
            if pending:
                assert first == published[i]
            i, pending = j + 1, 0
        assert i + pending == len(published)
        assert b.dropped(s) == len(published) - sum(f.event_type != "stream_lag" for f in got)


def test_subscribe_during_concurrent_publishing_has_no_gap_or_duplicate():
    b = m.Broker(queue_maxsize=10 ** 6, history_maxlen=10 ** 6)
    anchor = b.publish("task_created", "op-0")
    stop = threading.Event()

    def pump():
        while not stop.is_set():
            b.publish("task_updated", "op-1")

    ts = [threading.Thread(target=pump) for _ in range(4)]
    for t in ts:
        t.start()
    subs = []
    for _ in range(5):
        subs.append(b.subscribe(last_event_id=anchor))
    stop.set()
    for t in ts:
        t.join()
    every = b.history_ids()
    for s in subs:
        data = [f.event_id for f in drain(b, s) if f.event_type not in m.CONTROL_TYPES]
        assert data == every[1:]


# ---- oracle: the real StreamEventBroker -------------------------------------------------------

def _real():
    return pytest.importorskip("backend.core.ouroboros.governance.ide_observability_stream")


@pytest.mark.oracle
def test_oracle_constants_types_and_encoding(monkeypatch):
    s = _real()
    for v in ("JARVIS_IDE_STREAM_MAX_SUBSCRIBERS", "JARVIS_IDE_STREAM_QUEUE_MAXSIZE",
              "JARVIS_IDE_STREAM_HISTORY_MAXLEN", "JARVIS_IDE_STREAM_HEARTBEAT_S"):
        monkeypatch.delenv(v, raising=False)
    assert (s._max_subscribers(), s._queue_maxsize(), s._history_maxlen(), s._heartbeat_seconds()) == \
           (m.DEFAULT_MAX_SUBSCRIBERS, m.DEFAULT_QUEUE_MAXSIZE, m.DEFAULT_HISTORY_MAXLEN, m.DEFAULT_HEARTBEAT_S)
    assert s.STREAM_SCHEMA_VERSION == m.STREAM_SCHEMA_VERSION
    assert {s.EVENT_TYPE_HEARTBEAT, s.EVENT_TYPE_STREAM_LAG, s.EVENT_TYPE_REPLAY_START,
            s.EVENT_TYPE_REPLAY_END} == m.CONTROL_TYPES
    assert m.DEFAULT_VALID_TYPES <= s._VALID_EVENT_TYPES
    real = s.StreamEvent("00000000002a", "task_started", "op-x", "2026-11-06T00:00:00.000Z", {"t": "a\nb ü"})
    mine = m.Frame("00000000002a", "task_started", "op-x", {"t": "a\nb ü"}, "2026-11-06T00:00:00.000Z")
    assert mine.to_sse() == real.to_sse_frame()


@pytest.mark.oracle
def test_oracle_ids_history_and_small_replay_match():
    s = _real()

    async def run():
        rb = s.StreamEventBroker(history_maxlen=7, max_subscribers=4, queue_maxsize=64, initial_event_seq=40)
        mb = m.Broker(history_maxlen=7, max_subscribers=4, queue_maxsize=64, initial_seq=40)
        rng = random.Random(9)
        for _ in range(30):
            t, op = rng.choice(sorted(m.DEFAULT_VALID_TYPES) + ["bogus"]), rng.choice(["op-1", "op-2"])
            assert rb.publish(t, op, {"k": 1}) == mb.publish(t, op, {"k": 1})
        assert [e.event_id for e in rb._history] == mb.history_ids()
        for last in [mb.history_ids()[2], "nope"]:
            for flt in [None, "op-1"]:
                rs, ms = rb.subscribe(op_id_filter=flt, last_event_id=last), mb.subscribe(flt, last)
                real = [rs.queue.get_nowait() for _ in range(rs.queue.qsize())]
                mine = drain(mb, ms)
                assert [(e.event_type, e.op_id, dict(e.payload)) for e in real] == \
                       [(f.event_type, f.op_id, dict(f.payload)) for f in mine]
                assert [e.event_id for e in real[1:-1]] == [f.event_id for f in mine[1:-1]]
                rb.unsubscribe(rs)
                mb.unsubscribe(ms)
    asyncio.run(run())


@pytest.mark.oracle
def test_oracle_the_real_broker_drops_newest_and_loses_its_lag_frame():
    """Not agreement but contrast: the defect Exercise 12.6 asks you to explain."""
    s = _real()

    async def run():
        rb = s.StreamEventBroker(queue_maxsize=64)
        rs = rb.subscribe()
        ids = [rb.publish("task_created", "op-a") for _ in range(70)]
        real = [rs.queue.get_nowait() for _ in range(rs.queue.qsize())]
        assert [e.event_id for e in real] == ids[:64]             # the OLDEST 64 survive
        assert all(e.event_type != s.EVENT_TYPE_STREAM_LAG for e in real)
        assert rs.drop_count == 6 and rs._lag_pending is True     # and nothing will ever clear it
        mb = m.Broker(queue_maxsize=64)
        ms = mb.subscribe()
        mine_ids = [mb.publish("task_created", "op-a") for _ in range(70)]
        mine = drain(mb, ms)
        assert mine[0].event_type == "stream_lag" and [f.event_id for f in mine[1:]] == mine_ids[6:]
    asyncio.run(run())
