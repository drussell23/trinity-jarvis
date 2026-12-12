"""Tests for Exercise 13.1. Run: pytest docs/architecture/paper_assets/exercises/part-xiii -k ex_13_1"""
from __future__ import annotations

import asyncio
import json
import random
from dataclasses import fields

import pytest

from _exlib import load

m = load("ex_13_1_reachability_ledger")


class Clock:
    def __init__(self, t: float = 1000.0, step: float = 1.0) -> None:
        self.t, self.step = t, step

    def __call__(self) -> float:
        self.t += self.step
        return self.t


def tiers(led):
    return [(r["tier"], r.get("health", "")) for r in led.records]


def test_three_tiers_and_the_two_alarms():
    led = m.Ledger(clock=Clock())
    led.record("micro_fix", m.REGISTERED)
    for _ in range(3):
        led.record("micro_fix", m.INVOKED, op_id="op1")
    led.record("loader", m.REGISTERED, detail="mounted")
    s = led.state("micro_fix")
    assert (s.registered, s.invoked, s.effective) == (1, 3, 0)
    assert s.inert and not s.dormant and not s.failing
    assert led.state("loader").dormant and not led.state("loader").inert
    assert led.state("loader").last_detail == "mounted"
    led.record("micro_fix", m.EFFECTIVE, detail="ast_similarity=0.412")
    assert not led.state("micro_fix").inert
    assert tiers(led) == [("registered", ""), ("invoked", ""), ("invoked", ""), ("invoked", ""),
                          ("registered", ""), ("effective", "")]
    assert led.records[1]["op_id"] == "op1" and led.records[1]["detail"] == ""
    assert set(led.records[0]) == {"at", "capability", "tier", "op_id", "detail"}


def test_state_of_an_unknown_capability_is_not_stored():
    led = m.Ledger(clock=Clock())
    s = led.state("ghost")
    assert s.capability == "ghost" and s.invoked == 0 and s.first_seen == 0.0
    assert led.dormant() == [] and led.inert() == [] and led.failing() == []


def test_failure_streak_first_alarm_counted_recovered():
    clk = Clock(t=100.0, step=10.0)
    led = m.Ledger(clock=clk)
    led.settle("pool", ok=False, detail="BrokenProcessPool")       # t=110: first
    led.settle("pool", ok=False)                                   # t=120: counted
    s = led.settle("pool", ok=False, detail="again")               # t=130: alarm
    assert s.failing and s.failing_since == 130.0 and s.alarms == 1
    led.settle("pool", ok=False)                                   # t=140: counted, no line
    assert tiers(led) == [("failed", "first"), ("failed", "alarm")]
    assert led.records[0]["detail"] == "BrokenProcessPool" and led.records[1]["detail"] == "again"
    s = led.settle("pool", ok=True)                                # t=150: recovered
    assert not s.failing and s.recoveries == 1 and s.consecutive_failures == 0
    assert led.records[-1]["tier"] == "recovered"
    assert led.records[-1]["detail"] == "recovered after 4 consecutive failures (20s failing)"
    assert (s.failed, s.last_failure, s.last_failure_at) == (4, "failed", 140.0)
    led.settle("pool", ok=True)                                    # not failing: nothing written
    assert len(led.records) == 3


def test_a_success_breaks_the_streak():
    led = m.Ledger(clock=Clock())
    for ok in (False, False, True, False, False, True, False):
        led.settle("ctx", ok=ok)
    s = led.state("ctx")
    assert not s.failing and s.alarms == 0 and s.failed == 5
    assert tiers(led) == [("failed", "first")] * 3


def test_streak_of_one_alarms_on_the_first_failure_and_detail_is_truncated():
    led = m.Ledger(clock=Clock(), failing_streak=1, failure_detail_chars=5)
    led.record("x", m.FAILED, detail="abcdefgh")     # FAILED routes through settle
    assert tiers(led) == [("failed", "alarm")]
    assert led.records[0]["detail"] == "abcde"
    assert led.state("x").failing
    led.record("x", m.RECOVERED)
    assert led.records[-1]["tier"] == "recovered" and not led.state("x").failing


def test_the_cap_silences_the_alarm():
    led = m.Ledger(clock=Clock(), max_records=3)
    for _ in range(3):
        led.record("micro_fix", m.INVOKED)
    for _ in range(3):
        led.settle("micro_fix", ok=False, detail="boom")
    s = led.state("micro_fix")
    assert s.failing and s.alarms == 1                 # down in memory ...
    assert len(led.records) == 3                        # ... and not one failure line on disk
    assert all(r["tier"] == "invoked" for r in led.records)


def test_no_path_means_counters_only():
    led = m.Ledger(persist=False, clock=Clock())
    led.record("a", m.INVOKED)
    led.settle("a", ok=False)
    assert led.records == [] and led.state("a").invoked == 1 and led.state("a").failed == 1


def test_track_endings():
    led = m.Ledger(clock=Clock())
    assert m.track(led, "plain", lambda e: 7) == 7
    assert tiers(led) == [("invoked", "")]
    m.track(led, "marks", lambda e: e.mark("returned"))
    assert led.state("marks").effective == 1 and led.records[-1]["detail"] == "returned"

    def soft(e):
        e.fail("")
    m.track(led, "soft", soft, op_id="op9")
    assert led.state("soft").last_failure == "failed" and led.records[-1]["op_id"] == "op9"

    def boom(e):
        e.mark("half")
        raise ValueError("bad input")
    with pytest.raises(ValueError):
        m.track(led, "boom", boom)
    s = led.state("boom")
    assert (s.invoked, s.effective, s.failed) == (1, 1, 1) and s.last_failure == "ValueError: bad input"

    def cancelled(e):
        raise KeyboardInterrupt
    led.settle("cxl", ok=False)
    with pytest.raises(KeyboardInterrupt):
        m.track(led, "cxl", cancelled)
    s = led.state("cxl")
    assert s.invoked == 1 and s.failed == 1 and s.consecutive_failures == 1   # neither ended nor extended


def test_track_hot_seam_writes_only_failures():
    led = m.Ledger(clock=Clock())
    m.track(led, "offload.thread", lambda e: e.mark("returned"), durable=False)
    m.track(led, "offload.thread", lambda e: e.fail("OffloadError: x"), durable=False)
    s = led.state("offload.thread")
    assert (s.invoked, s.effective, s.failed) == (2, 1, 1)
    assert tiers(led) == [("failed", "first")]


def test_reading_orders():
    led = m.Ledger(clock=Clock())
    for name, n in (("b", 2), ("a", 5), ("c", 2)):
        for _ in range(n):
            led.record(name, m.INVOKED)
    led.record("z", m.REGISTERED)
    led.record("y", m.REGISTERED)
    assert [s.capability for s in led.inert()] == ["a", "b", "c"]
    assert [s.capability for s in led.inert(min_invocations=3)] == ["a"]
    assert [s.capability for s in led.dormant()] == ["y", "z"]
    for name in ("c", "c", "c", "a", "a", "a"):
        led.settle(name, ok=False)
    assert [s.capability for s in led.failing()] == ["c", "a"]


@pytest.mark.parametrize("before, after, eff, detail", [
    ("x = 1\n", "x = 1\n", False, "identical text"),
    ("x = 1\n", "", False, "identical text"),
    ("x = 1\n", "x=1  # same\n", False, "ast_similarity=1.000"),
    ("x = 'a'\n", 'x = "a"\n', False, "ast_similarity=1.000"),
    ("x = 1\n", "x = (\n", True, "ast_similarity=0.000"),
    ("def f(:\n", "x = 1\n", True, "ast_similarity=0.000"),
])
def test_ast_mutation(before, after, eff, detail):
    e = m.Effect()
    assert e.ast_mutation(before, after) is eff
    assert e.effective is eff and e.detail == detail


def test_ast_mutation_scores_the_common_prefix_and_assigns():
    a, b = "x = 1\n", "x = 2\n"
    da, db = (__import__("ast").dump(__import__("ast").parse(s)) for s in (a, b))
    common = next(i for i, (p, q) in enumerate(zip(da, db)) if p != q)
    e = m.Effect()
    assert e.ast_mutation(a, b) and e.detail == f"ast_similarity={common / max(len(da), len(db)):.3f}"
    e.ast_mutation(a, a + "\n")          # a later no-op comparison un-marks (assignment)
    assert e.effective is False and e.detail == "ast_similarity=1.000"


class _Model:
    """A minimal independent model of the streak rule."""

    def __init__(self, k):
        self.k, self.run, self.down, self.alarms = k, {}, {}, {}

    def fail(self, c):
        self.run[c] = self.run.get(c, 0) + 1
        if not self.down.get(c) and self.run[c] >= self.k:
            self.down[c] = True
            self.alarms[c] = self.alarms.get(c, 0) + 1

    def ok(self, c):
        self.run[c] = 0
        self.down[c] = False


def test_streak_matches_a_model_on_random_traces():
    rng = random.Random(1313)
    for k in (1, 2, 3, 5):
        led, model = m.Ledger(clock=Clock(), failing_streak=k, max_records=60), _Model(k)
        for _ in range(400):
            c = rng.choice("abc")
            if rng.random() < 0.65:
                led.settle(c, ok=False)
                model.fail(c)
            else:
                led.settle(c, ok=True)
                model.ok(c)
        for c in "abc":
            s = led.state(c)
            assert s.consecutive_failures == model.run.get(c, 0)
            assert s.failing == bool(model.down.get(c)) and s.alarms == model.alarms.get(c, 0)
        assert len(led.records) <= 60


# ---------------------------------------------------------------------------
# Oracle: the real ledger on the same random traces, with a fake clock and a temp file
# ---------------------------------------------------------------------------

class _FakeTime:
    def __init__(self, clk):
        self.clk = clk

    def time(self):
        return self.clk()


@pytest.mark.oracle
def test_agrees_with_the_real_ledger(tmp_path, monkeypatch):
    R = pytest.importorskip("backend.core.ouroboros.governance.reachability_ledger")
    rng = random.Random(77)
    for trial, (k, chars, cap) in enumerate([(3, 240, 50_000), (2, 6, 40), (1, 240, 15), (4, 3, 200)]):
        monkeypatch.setenv("JARVIS_REACHABILITY_FAILING_STREAK", str(k))
        monkeypatch.setenv("JARVIS_REACHABILITY_FAILURE_DETAIL_CHARS", str(chars))
        real_clock, mine_clock = Clock(step=0.5), Clock(step=0.5)
        monkeypatch.setattr(R, "time", _FakeTime(real_clock))
        path = tmp_path / f"r{trial}.jsonl"
        real = R.ReachabilityLedger(path=path, max_records=cap)
        mine = m.Ledger(clock=mine_clock, failing_streak=k, failure_detail_chars=chars, max_records=cap)
        script = []
        for _ in range(300):
            c = rng.choice(["micro_fix", "offload.thread", "plan", "ground"])
            kind = rng.choice(["rec", "settle", "track", "track", "track"])
            if kind == "rec":
                script.append(("rec", c, rng.choice(m.TIERS), rng.choice(["", "d1", "a long detail"]),
                               rng.random() < 0.7))
            elif kind == "settle":
                script.append(("settle", c, rng.random() < 0.4, rng.choice(["", "boom", "x" * 20])))
            else:
                script.append(("track", c, rng.choice(["plain", "mark", "fail", "raise", "markraise", "cancel"]),
                               rng.random() < 0.7))

        def body_for(mode):
            def body(e):
                if mode in ("mark", "markraise"):
                    e.mark("eff")
                if mode == "fail":
                    e.fail("soft failure")
                if mode in ("raise", "markraise"):
                    raise RuntimeError("bad")
                if mode == "cancel":
                    raise asyncio.CancelledError()
                return mode
            return body

        async def drive_real():
            for step in script:
                if step[0] == "rec":
                    _, c, t, d, dur = step
                    await real.record(c, R.Tier(t), op_id="op", detail=d, durable=dur)
                elif step[0] == "settle":
                    _, c, ok, d = step
                    await real.settle(c, ok=ok, op_id="op", detail=d)
                else:
                    _, c, mode, dur = step
                    try:
                        async with R.track_reachability(c, op_id="op", ledger=real, durable=dur) as eff:
                            body_for(mode)(eff)
                    except (RuntimeError, asyncio.CancelledError):
                        pass

        asyncio.run(drive_real())
        for step in script:
            if step[0] == "rec":
                _, c, t, d, dur = step
                mine.record(c, t, op_id="op", detail=d, durable=dur)
            elif step[0] == "settle":
                _, c, ok, d = step
                mine.settle(c, ok=ok, op_id="op", detail=d)
            else:
                _, c, mode, dur = step
                try:
                    m.track(mine, c, body_for(mode), op_id="op", durable=dur)
                except (RuntimeError, asyncio.CancelledError):
                    pass
        real_states = asyncio.run(real.snapshot())
        assert set(real_states) == set(mine._states)
        for c, rs in real_states.items():
            ms = mine.state(c)
            for f in fields(rs):
                assert getattr(ms, f.name) == getattr(rs, f.name), (trial, c, f.name)
        lines = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
        assert lines == mine.records, trial


@pytest.mark.oracle
def test_ast_mutation_agrees_with_the_real_effect():
    R = pytest.importorskip("backend.core.ouroboros.governance.reachability_ledger")
    pytest.importorskip("backend.core.ouroboros.governance.shadow_harness")
    rng = random.Random(5)
    pieces = ["x = 1", "x = 2", "y = x", "def f():\n    return 1", "def f():\n    return 2",
              "# c", "z = 'q'", 'z = "q"', "(", "", "class A: pass"]
    for _ in range(300):
        a = "\n".join(rng.choice(pieces) for _ in range(rng.randint(0, 3)))
        b = a if rng.random() < 0.1 else "\n".join(rng.choice(pieces) for _ in range(rng.randint(0, 3)))
        e1, e2 = R.Effect(), m.Effect()
        assert e2.ast_mutation(a, b) == e1.ast_mutation(a, b)
        assert (e2.effective, e2.detail) == (e1.effective, e1.detail)
