"""Tests for Exercise 9.2. Run: pytest docs/architecture/paper_assets/exercises/part-ix -k ex_9_2"""
from __future__ import annotations

import asyncio
import random
import re
import time
from collections import OrderedDict, deque
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_9_2_bus_dedup")


def _regex_model(pattern, topic):
    """What Subscription.matches does, written with re for the test only."""
    rx = pattern.replace(".", r"\.").replace("*", r"[^.]+").replace("#", r".*")
    return bool(re.match(f"^{rx}$", topic))


@pytest.mark.parametrize("pattern, topic, want", [
    ("fs.changed.*", "fs.changed.modified", True),
    ("fs.changed.*", "fs.changed", False),
    ("fs.changed.*", "fs.changed.a.b", False),
    ("fs.#", "fs.x.y", True),
    ("fs.#", "fs.", True),
    ("fs.#", "fs", False),                       # unlike MQTT, '#' does not match the parent
    ("#", "", True),
    ("*", "", False),
    ("a*", "ab", True),
    ("a*", "a", False),
    ("*.x", ".x", False),
    ("gap.#", "gap.detected", True),
    ("autonomy.*", "autonomy.op.done", False),
    ("a#b", "a.c.b", True),
])
def test_topic_matches_examples(pattern, topic, want):
    assert m.topic_matches(pattern, topic) is want


def test_topic_matches_random_against_the_regex():
    rng = random.Random(92)
    for _ in range(3000):
        p = "".join(rng.choice("ab.*#") for _ in range(rng.randint(0, 6)))
        t = "".join(rng.choice("ab.") for _ in range(rng.randint(0, 7)))
        assert m.topic_matches(p, t) == _regex_model(p, t), (p, t)


def test_fingerprint():
    a = m.fingerprint("fs.changed.modified", "jarvis", {"path": "/x", "timestamp": 1.0})
    b = m.fingerprint("fs.changed.modified", "jarvis", {"timestamp": 1.0, "path": "/x"})
    c = m.fingerprint("fs.changed.modified", "jarvis", {"path": "/x", "timestamp": 2.0})
    assert a == b and a != c and len(a) == 16 and int(a, 16) >= 0


def test_duplicates_do_not_refresh_the_stamp():
    ix = m.FingerprintIndex(window_s=60)
    assert [ix.admit("f", t) for t in (0, 59, 60, 61, 119.9, 120)] == [True, False, True, False, False, True]
    ix = m.FingerprintIndex(window_s=60)
    got = [t for t in range(0, 301, 25) if ix.admit("p", t)]
    assert got == [0, 75, 150, 225, 300]          # a 25 s repeat passes every 75 s, not every 60 s


def test_count_bound_and_capped_stale_eviction():
    ix = m.FingerprintIndex(window_s=10, ring_max=3, evict_per_publish=2)
    for i, fp in enumerate("abc"):
        ix.admit(fp, float(i))
    ix.admit("d", 3.0)
    assert [f for f, _ in ix.snapshot()] == ["b", "c", "d"]     # count bound pops the front
    ix = m.FingerprintIndex(window_s=10, ring_max=100, evict_per_publish=2)
    for i, fp in enumerate("abcde"):
        ix.admit(fp, float(i))
    ix.admit("z", 100.0)                                          # all five stale, only two popped
    assert [f for f, _ in ix.snapshot()] == ["c", "d", "e", "z"]
    ix.admit("y", 100.0)
    assert [f for f, _ in ix.snapshot()] == ["e", "z", "y"]


def test_re_admission_moves_to_the_back():
    ix = m.FingerprintIndex(window_s=10, ring_max=2)
    ix.admit("a", 0.0)
    ix.admit("b", 5.0)
    ix.admit("a", 11.0)                                           # a expired, re-admitted
    assert [f for f, _ in ix.snapshot()] == ["b", "a"]
    assert len(ix) == 2


def test_index_agrees_with_the_old_ring_on_a_monotone_clock():
    rng = random.Random(7)
    for trial in range(200):
        new, old = m.FingerprintIndex(window_s=60, ring_max=5), m.RingIndex(window_s=60, ring_max=5)
        t = 0.0
        for _ in range(60):
            t += rng.choice([0.0, 1.0, 7.0, 20.0, 59.0, 60.0, 61.0])
            fp = rng.choice("abcdefgh")
            assert new.admit(fp, t) == old.admit(fp, t)


def test_index_and_ring_differ_after_a_clock_step_back():
    new, old = m.FingerprintIndex(window_s=60, ring_max=2), m.RingIndex(window_s=60, ring_max=2)
    trace = [("A", 100.0), ("g", 10.0), ("g", 70.0), ("A", 75.0)]
    got = [(new.admit(f, t), old.admit(f, t)) for f, t in trace]
    assert got == [(True, True), (True, True), (True, True), (False, True)]


def test_lane_schedule_probe_and_cap():
    out = m.lane_schedule([0.0, 0.0, 0.0], [[1.0, 0.0]] * 3)
    assert [s for s, _ in out] == [0.0, 1.0, 2.0]
    assert [f[1] for _, f in out] == [0.0, 1.0, 2.0]             # the fast handler waits for the slow one
    out = m.lane_schedule([0.0, 1.0, 100.0], [[45.0], [], [2.0, 3.0]])
    assert out == [(0.0, [30.0]), (30.0, []), (100.0, [102.0, 103.0])]


def test_lane_schedule_random_against_a_recurrence():
    rng = random.Random(3)
    arr, durs, t = [], [], 0.0
    for _ in range(200):
        t += rng.choice([0.0, 0.5, 5.0])
        arr.append(t)
        durs.append([rng.choice([0.0, 0.2, 3.0, 40.0]) for _ in range(rng.randint(0, 3))])
    out = m.lane_schedule(arr, durs, cap=30.0)
    end = float("-inf")
    for (s, fs), a, ds in zip(out, arr, durs):
        assert s == max(a, end) and fs == [s + min(d, 30.0) for d in ds]
        end = max(fs, default=s)


# ---- oracle: the real bus ------------------------------------------------------------------------

def _teb():
    return pytest.importorskip("backend.core.trinity_event_bus")


@pytest.mark.oracle
def test_oracle_matches_and_fingerprint():
    teb = _teb()
    rng = random.Random(11)
    for _ in range(2000):
        p = "".join(rng.choice("ab.*#") for _ in range(rng.randint(0, 6)))
        t = "".join(rng.choice("ab.") for _ in range(rng.randint(0, 7)))
        assert m.topic_matches(p, t) == teb.Subscription(pattern=p).matches(t)
    for _ in range(100):
        payload = {rng.choice("xyz"): rng.random() for _ in range(3)}
        ev = teb.TrinityEvent(topic="fs.changed.modified", payload=payload)
        assert m.fingerprint(ev.topic, ev.source.value, payload) == ev.fingerprint
    assert (teb.EventBusConfig.DEDUP_WINDOW_SECONDS, teb.EventBusConfig.DEDUP_RING_MAX,
            teb.EventBusConfig.DEDUP_EVICT_PER_PUBLISH, teb.EventBusConfig.DELIVERY_TIMEOUT) == (
        m.DEDUP_WINDOW_S, m.DEDUP_RING_MAX, m.DEDUP_EVICT_PER_PUBLISH, m.DELIVERY_TIMEOUT_S)


def _bare_bus(teb):
    bus = object.__new__(teb.TrinityEventBus)         # no __init__: no store, no transport, no sockets
    bus.local_repo = teb.RepoType.JARVIS
    bus._running = True
    bus._recent_fingerprints = OrderedDict()
    bus._dedup_lock = asyncio.Lock()
    bus._metrics = teb.BusMetrics()
    bus._replay_buffer = deque(maxlen=10)
    bus._replay_prefixes = ("ouroboros.fault",)
    bus._queues = {p: asyncio.Queue() for p in teb.EventPriority}
    bus._dlq = deque(maxlen=10)

    async def _noop(*a, **k):
        return None
    bus._store = SimpleNamespace(append=_noop)
    bus._transport = SimpleNamespace(send=_noop)
    bus._subscriptions = []
    bus._subscription_lock = asyncio.Lock()
    bus._request_lock = asyncio.Lock()
    bus._pending_requests = {}
    return bus


@pytest.mark.oracle
def test_oracle_publish_dedup_on_a_random_trace(monkeypatch):
    teb = _teb()
    clock = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(teb, "time", SimpleNamespace(time=lambda: clock.t, perf_counter=time.perf_counter))
    monkeypatch.setattr(teb.EventBusConfig, "DEDUP_RING_MAX", 6)
    monkeypatch.setattr(teb.EventBusConfig, "DEDUP_EVICT_PER_PUBLISH", 2)

    async def run():
        bus = _bare_bus(teb)
        mine = m.FingerprintIndex(window_s=60, ring_max=6, evict_per_publish=2)
        rng = random.Random(13)
        for _ in range(600):
            clock.t += rng.choice([0.0, 1.0, 10.0, 59.0, 60.0, 120.0, -30.0])   # includes steps back
            ev = teb.TrinityEvent(topic="t.x", payload={"k": rng.choice("abcdefghij")})
            before = bus._metrics.events_deduplicated
            await bus.publish(ev, persist=False)
            admitted = bus._metrics.events_deduplicated == before
            assert mine.admit(ev.fingerprint, clock.t) == admitted
            assert mine.snapshot() == list(bus._recent_fingerprints.items())
    asyncio.run(run())


@pytest.mark.oracle
def test_oracle_one_lane_waits_for_its_slowest_handler():
    teb = _teb()
    pytest.importorskip("backend.core.ouroboros.governance.dynamic_dispatch_registry")  # warm the import

    async def run():
        bus = _bare_bus(teb)
        t0, seen = time.monotonic(), []

        async def slow(ev):
            await asyncio.sleep(0.3)

        async def quick(ev):
            seen.append(time.monotonic() - t0)
        bus._subscriptions = [teb.Subscription(pattern="fs.changed.*", handler=slow),
                              teb.Subscription(pattern="fs.changed.*", handler=quick)]
        task = asyncio.create_task(bus._process_queue(teb.EventPriority.NORMAL))
        for n in range(3):
            bus._queues[teb.EventPriority.NORMAL].put_nowait(
                teb.TrinityEvent(topic="fs.changed.modified", payload={"n": n}))
        await asyncio.sleep(1.1)
        bus._running = False
        await task
        return seen
    seen = asyncio.run(run())
    want = [f[1] for _, f in m.lane_schedule([0.0] * 3, [[0.3, 0.0]] * 3)]
    assert len(seen) == 3 and all(abs(a - b) < 0.15 for a, b in zip(seen, want)), seen
