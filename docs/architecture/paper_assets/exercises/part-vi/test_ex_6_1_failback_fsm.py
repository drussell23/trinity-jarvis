"""Tests for Exercise 6.1. Run: pytest docs/architecture/paper_assets/exercises/part-vi -k ex_6_1"""
from __future__ import annotations

import random
import types

import pytest

from _exlib import load

m = load("ex_6_1_failback_fsm")


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class FixedU:
    """rng stand-in: uniform(a, b) = a + u * (b - a), u taken from a cycle."""

    def __init__(self, *us: float) -> None:
        self.us, self.i = us, 0

    def uniform(self, a: float, b: float) -> float:
        u = self.us[self.i % len(self.us)]
        self.i += 1
        return a + u * (b - a)


def fresh(**kw):
    c = Clock()
    return c, m.FailbackFSM(c, **kw)


@pytest.mark.parametrize("mode, ladder", [
    ("TIMEOUT", [45, 90, 180, 300, 300]),                 # the §40.2 example
    ("RATE_LIMITED", [15, 30, 60, 120, 120]),
    ("SERVER_ERROR", [60, 120, 240, 480, 600]),
    ("CONNECTION_ERROR", [120, 240, 480, 900, 900]),
    ("TRANSIENT_TRANSPORT", [5, 10, 20, 30, 30]),
    ("CONTEXT_OVERFLOW", [0, 0, 0, 0, 0]),
])
def test_exact_ladder_without_jitter(mode, ladder):
    c, f = fresh()
    got = []
    for _ in ladder:
        f.record_primary_failure(mode)
        got.append(f.recovery_eta() - c.t)
    assert got == pytest.approx(ladder)
    assert f.state == m.FALLBACK_ACTIVE and f.consecutive_failures == len(ladder)


def test_innocent_modes_change_nothing():
    c, f = fresh()
    for mode in ("CONTENT_FAILURE", "TEMPORAL_SHED", "LOCAL_DEFECT"):
        f.record_primary_failure(mode)
    assert f.state == m.PRIMARY_READY and f.consecutive_failures == 0 and f.failure_mode is None
    assert f.should_attempt_primary() and f.recovery_eta() == 0.0
    f.record_primary_failure("TIMEOUT")
    f.record_primary_failure("CONTENT_FAILURE")          # still a no-op in FALLBACK_ACTIVE
    assert f.consecutive_failures == 1 and f.failure_mode == "TIMEOUT"


@pytest.mark.parametrize("mode, after", [
    ("RATE_LIMITED", "FALLBACK_ACTIVE"), ("TIMEOUT", "FALLBACK_ACTIVE"),
    ("SERVER_ERROR", "FALLBACK_ACTIVE"), ("CONTENT_FAILURE", "FALLBACK_ACTIVE"),
    ("CONTEXT_OVERFLOW", "FALLBACK_ACTIVE"), ("CONNECTION_ERROR", "QUEUE_ONLY"),
    ("TRANSIENT_TRANSPORT", "QUEUE_ONLY"), ("TEMPORAL_SHED", "QUEUE_ONLY"),
    ("LOCAL_DEFECT", "QUEUE_ONLY"), ("SOME_NEW_MODE", "QUEUE_ONLY"),   # fail-closed allow-list
])
def test_fallback_failure_map(mode, after):
    c, f = fresh()
    f.record_primary_failure("TIMEOUT")
    f.record_fallback_failure(mode)
    assert f.state == after


def test_fallback_failure_ignored_outside_fallback_active():
    c, f = fresh()
    f.record_fallback_failure("CONNECTION_ERROR")
    assert f.state == m.PRIMARY_READY
    f.record_primary_failure("TIMEOUT")
    f.record_probe_success()                              # -> PRIMARY_DEGRADED
    f.record_fallback_failure("CONNECTION_ERROR")
    assert f.state == m.PRIMARY_DEGRADED


def test_queue_only_is_sticky_and_one_probe_escapes():
    c, f = fresh()
    f.record_primary_failure("TIMEOUT")
    f.record_fallback_failure("CONNECTION_ERROR")
    assert f.state == m.QUEUE_ONLY
    f.record_primary_failure("TIMEOUT")                   # count frozen
    f.record_probe_failure()
    assert f.state == m.QUEUE_ONLY and f.consecutive_failures == 1
    c.t += 50                                             # past the 45 s ETA
    assert f.should_attempt_primary()                     # dispatch must read the state first
    f.record_probe_success()                              # falls through: counts as probe 1
    assert f.state == m.PRIMARY_DEGRADED and f.consecutive_probes == 1


def test_promotion_needs_probes_and_dwell():
    c, f = fresh()
    t0 = c.t
    f.record_primary_failure("CONNECTION_ERROR")
    for dt in (50, 55, 60, 90):
        c.t = t0 + dt
        f.record_probe_success()
        assert f.state == m.PRIMARY_DEGRADED
    c.t = t0 + 95                                         # 45 s after the first success
    f.record_probe_success()
    assert f.state == m.PRIMARY_READY
    assert f.consecutive_failures == 0 and f.failure_mode is None and f.consecutive_probes == 0


def test_early_probe_success_does_not_open_the_primary():
    c, f = fresh()
    t0 = c.t
    f.record_primary_failure("CONNECTION_ERROR")
    c.t = t0 + 10
    f.record_probe_success()
    assert f.state == m.PRIMARY_DEGRADED and not f.should_attempt_primary()
    c.t = t0 + 120
    assert f.should_attempt_primary()
    f.record_probe_failure()
    assert f.state == m.FALLBACK_ACTIVE and f.consecutive_probes == 0
    f.record_probe_failure()                              # a second probe failure does nothing
    assert f.state == m.FALLBACK_ACTIVE


def test_latest_mode_with_shared_count():
    c, f = fresh()
    for _ in range(3):
        f.record_primary_failure("TIMEOUT")
    assert f.recovery_eta() - c.t == pytest.approx(180)
    f.record_primary_failure("TRANSIENT_TRANSPORT")       # count 4, transport profile: min(30, 40)
    assert f.recovery_eta() - c.t == pytest.approx(30)
    c2, g = fresh()
    for _ in range(3):
        g.record_primary_failure("RATE_LIMITED")
    g.record_primary_failure("CONNECTION_ERROR")          # min(900, 120 * 8)
    assert g.recovery_eta() - c2.t == pytest.approx(900)


def test_primary_success_clears_count_but_not_state():
    c, f = fresh()
    f.record_primary_failure("TIMEOUT")
    f.record_primary_failure("TIMEOUT")
    c.t += 100
    f.record_primary_success()
    assert f.state == m.FALLBACK_ACTIVE and f.should_attempt_primary()
    assert f.recommended_probe_interval() == 30.0
    f.record_primary_failure("TIMEOUT")                   # starts again at the base
    assert f.recovery_eta() - c.t == pytest.approx(45)


@pytest.mark.parametrize("distance, interval", [
    (200, 60), (61, 60), (60, 20), (45, 20), (30, 10), (10, 10), (0, 5), (-5, 5),
])
def test_probe_interval_bands(distance, interval):
    c, f = fresh()
    f.record_primary_failure("CONNECTION_ERROR")          # ETA at +120
    c.t += 120 - distance
    assert f.recommended_probe_interval() == interval


def test_full_jitter_is_drawn_once_per_failure():
    c = Clock()
    f = m.FailbackFSM(c, rng=FixedU(0.1, 0.9))
    f.record_primary_failure("TIMEOUT")
    t0 = c.t
    assert [f.recovery_eta() - t0 for _ in range(3)] == pytest.approx([4.5] * 3)   # one draw
    c.t += 20                                             # now 20 s after the failure
    assert {f.should_attempt_primary() for _ in range(4)} == {True}   # one answer per instant
    f.record_primary_failure("TIMEOUT")                   # a new failure draws again: 0.9 * 90
    assert f.recovery_eta() - c.t == pytest.approx(81.0)
    f.record_primary_success()
    assert f.recovery_eta() == 0.0


def test_a_zero_profile_gets_no_jitter():
    c = Clock()
    rng = FixedU(0.5)
    f = m.FailbackFSM(c, rng=rng)
    f.record_primary_failure("CONTEXT_OVERFLOW")          # 0/0: no backoff, and no draw
    f.record_primary_failure("CONTEXT_OVERFLOW")
    assert f.recovery_eta() - c.t == pytest.approx(0.0)
    assert f.should_attempt_primary() and rng.i == 0


# -- a table-driven model of the transition rules, for a randomized comparison --------------

def model_step(s, ev, mode, now):
    st, n, md, probes, first, lf = s
    if ev == "pf":
        if st == "QUEUE_ONLY" or mode in {"CONTENT_FAILURE", "TEMPORAL_SHED", "LOCAL_DEFECT"}:
            return s
        return ("FALLBACK_ACTIVE", n + 1, mode, 0, None, now)
    if ev == "ff":
        if st == "FALLBACK_ACTIVE" and mode not in m.FALLBACK_STAY_MODES:
            return ("QUEUE_ONLY", n, md, 0, None, lf)
        return s
    if ev == "ps":
        if st == "PRIMARY_READY":
            return s
        if st in ("QUEUE_ONLY", "FALLBACK_ACTIVE"):
            st, probes, first = "PRIMARY_DEGRADED", 1, now
        else:
            probes += 1
        if probes >= 3 and now - first >= 45:
            return ("PRIMARY_READY", 0, None, 0, None, lf)
        return (st, n, md, probes, first, lf)
    if ev == "pr":
        return ("FALLBACK_ACTIVE", n, md, 0, None, lf) if st == "PRIMARY_DEGRADED" else s
    if ev == "ok":
        return (st, 0, None, probes, first, lf)
    raise AssertionError(ev)


MODES = list(m.RECOVERY_PARAMS)
EVENTS = ["pf", "pf", "ff", "ps", "ps", "ps", "pr", "ok"]


def drive(f, ev, mode):
    {"pf": lambda: f.record_primary_failure(mode), "ff": lambda: f.record_fallback_failure(mode),
     "ps": f.record_probe_success, "pr": f.record_probe_failure,
     "ok": f.record_primary_success}[ev]()


def test_matches_a_table_model_on_random_sequences():
    rng = random.Random(61)
    for _ in range(200):
        c, f = fresh()
        s = ("PRIMARY_READY", 0, None, 0, None, 0.0)
        for _ in range(40):
            c.t += rng.choice([0, 1, 5, 10, 20, 45, 100])
            ev, mode = rng.choice(EVENTS), rng.choice(MODES)
            drive(f, ev, mode)
            s = model_step(s, ev, mode, c.t)
            assert (f.state, f.consecutive_failures, f.failure_mode, f.consecutive_probes) == s[:4]
            if s[1] and s[2]:
                base, cap = m.RECOVERY_PARAMS[s[2]]
                eta = s[5] + min(cap, base * 2 ** (s[1] - 1))
                assert f.recovery_eta() == pytest.approx(eta)
                assert f.should_attempt_primary() == (s[0] == "PRIMARY_READY" or c.t >= eta)


@pytest.mark.oracle
def test_agrees_with_the_real_fsm(monkeypatch):
    cg = pytest.importorskip("backend.core.ouroboros.governance.candidate_generator")
    assert {k.name: (v["base_s"], v["max_s"]) for k, v in cg._RECOVERY_PARAMS.items()} == m.RECOVERY_PARAMS
    assert {x.name for x in cg._PRIMARY_INNOCENT_MODES} == m.PRIMARY_INNOCENT_MODES
    assert [s.name for s in cg.FailbackState] == [
        m.PRIMARY_READY, m.FALLBACK_ACTIVE, m.PRIMARY_DEGRADED, m.QUEUE_ONLY]
    monkeypatch.setenv("JARVIS_TOPOLOGY_FULL_JITTER_ENABLED", "false")
    clock = Clock()
    monkeypatch.setattr(cg, "time", types.SimpleNamespace(monotonic=clock))
    rng = random.Random(4061)
    for _ in range(60):
        real, mine = cg.FailbackStateMachine(), m.FailbackFSM(clock)
        for _ in range(50):
            clock.t += rng.choice([0, 2, 5, 15, 30, 46, 130])
            ev, mode = rng.choice(EVENTS), rng.choice(MODES)
            mode_enum = cg.FailureMode[mode]
            {"pf": lambda: real.record_primary_failure(mode_enum),
             "ff": lambda: real.record_fallback_failure(mode_enum),
             "ps": real.record_probe_success, "pr": real.record_probe_failure,
             "ok": real.record_primary_success}[ev]()
            drive(mine, ev, mode)
            assert real.state.name == mine.state
            assert real._consecutive_failures == mine.consecutive_failures
            assert (real._failure_mode.name if real._failure_mode else None) == mine.failure_mode
            assert real.recovery_eta() == pytest.approx(mine.recovery_eta())
            assert real.should_attempt_primary() == mine.should_attempt_primary()
            assert real.recommended_probe_interval() == mine.recommended_probe_interval()


@pytest.mark.oracle
def test_agrees_with_the_real_jitter(monkeypatch):
    cg = pytest.importorskip("backend.core.ouroboros.governance.candidate_generator")
    fj = pytest.importorskip("backend.core.ouroboros.governance.full_jitter")
    monkeypatch.delenv("JARVIS_TOPOLOGY_FULL_JITTER_ENABLED", raising=False)   # shipped default: on
    monkeypatch.delenv("JARVIS_TOPOLOGY_BACKOFF_BASE_S", raising=False)
    monkeypatch.delenv("JARVIS_TOPOLOGY_BACKOFF_CAP_S", raising=False)
    clock = Clock()
    monkeypatch.setattr(cg, "time", types.SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(fj, "_random", FixedU(0.37))
    for mode in ("TIMEOUT", "CONTEXT_OVERFLOW", "RATE_LIMITED", "TRANSIENT_TRANSPORT"):
        real, mine = cg.FailbackStateMachine(), m.FailbackFSM(clock, rng=FixedU(0.37))
        for _ in range(5):
            real.record_primary_failure(cg.FailureMode[mode])
            mine.record_primary_failure(mode)
            assert real.recovery_eta() == pytest.approx(mine.recovery_eta())


@pytest.mark.oracle
def test_agrees_with_the_real_draw_once(monkeypatch):
    cg = pytest.importorskip("backend.core.ouroboros.governance.candidate_generator")
    fj = pytest.importorskip("backend.core.ouroboros.governance.full_jitter")
    monkeypatch.delenv("JARVIS_TOPOLOGY_FULL_JITTER_ENABLED", raising=False)
    clock = Clock()
    monkeypatch.setattr(cg, "time", types.SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(fj, "_random", FixedU(0.1, 0.9, 0.4))
    real, mine = cg.FailbackStateMachine(), m.FailbackFSM(clock, rng=FixedU(0.1, 0.9, 0.4))
    for step in range(6):
        real.record_primary_failure(cg.FailureMode.TIMEOUT)
        mine.record_primary_failure("TIMEOUT")
        clock.t += 7
        for _ in range(3):                                 # reads never draw
            assert real.recovery_eta() == pytest.approx(mine.recovery_eta()), step
