"""Tests for Exercise 2.1. Run: pytest docs/architecture/paper_assets/exercises/part-ii -k ex_2_1"""
from __future__ import annotations

import io
import json
import math
import random
import time

import pytest

from _exlib import load

m = load("ex_2_1_lane_admission")

HELD = {"holds_lane": True, "run_id": "handoff-1", "state": "TRAINING", "release_by": 5000.0}
NOT_HELD = {"holds_lane": False, "run_id": "handoff-1", "state": "LABELING"}


def test_release_by_prefers_the_cycles_own_bound():
    assert m.Admission(False, "released", lease_expires_at=100.0, cycle=HELD).release_by == 5000.0
    assert m.Admission(False, "released", lease_expires_at=100.0).release_by == 100.0
    # a falsy cycle bound (None or 0) falls back to the lease's expiry
    assert m.Admission(False, "released", 100.0, {"holds_lane": True, "release_by": 0}).release_by == 100.0
    assert m.Admission(False, "unknown").release_by is None


def test_release_in_s_is_clamped_and_none_when_unknown():
    a = m.Admission(False, "released", lease_expires_at=100.0)
    assert a.release_in_s(40.0) == 60.0
    assert a.release_in_s(250.0) == 0.0
    assert m.Admission(False, "unknown").release_in_s(0.0) is None


@pytest.mark.parametrize("cycle, status, body, want_adm, want_state", [
    (None, 404, None, True, "no_lease_surface"),
    (HELD, 404, None, False, "no_lease_surface"),
    (None, 500, None, None, "unknown"),          # silence is "not proven", never a refusal
    (HELD, 500, None, False, "unknown"),
    (None, None, None, None, "unknown"),
    (NOT_HELD, None, None, None, "unknown"),     # a cycle that does not hold the lane changes nothing
    (None, 200, {"state": "serving"}, True, "serving"),
    (HELD, 200, {"state": "serving"}, False, "serving"),
    (None, 200, {"state": "SERVING"}, True, "serving"),
    (None, 200, {"state": "draining"}, False, "draining"),
    (None, 200, {"state": "restoring"}, False, "restoring"),
    (None, 200, {}, False, "unknown"),           # an answer without a state is read as lent
    (None, 200, None, False, "unknown"),
])
def test_admission_table(cycle, status, body, want_adm, want_state):
    a = m.admission_from(cycle, status, body)
    assert a.admitting is want_adm and a.engine_state == want_state and a.cycle is cycle


def test_lease_expiry_parsing():
    assert m.admission_from(None, 200, {"state": "released", "lease": {"expires_at": 12}}).lease_expires_at == 12.0
    assert isinstance(m.admission_from(None, 200, {"state": "released", "lease": {"expires_at": 12}}).lease_expires_at, float)
    assert m.admission_from(None, 200, {"state": "released", "lease": {"expires_at": "12"}}).lease_expires_at is None
    assert m.admission_from(None, 200, {"state": "released", "lease": None}).lease_expires_at is None
    assert m.admission_from(None, 404).lease_expires_at is None


@pytest.mark.parametrize("err, err_at, since, want", [
    ("restore: oom", 200.0, 100.0, "restore: oom"),   # an error of this lease
    ("restore: oom", 100.0, 100.0, "restore: oom"),   # same instant counts
    ("restore: oom", 50.0, 100.0, ""),                # an earlier cycle's error is history
    ("restore: oom", None, 100.0, ""),                # undated: cannot prove it is current
    ("restore: oom", 50.0, None, "restore: oom"),     # no lease to compare with
    ("", 200.0, 100.0, ""),
])
def test_only_this_leases_error_is_reported(err, err_at, since, want):
    lease = {"expires_at": 900.0} if since is None else {"expires_at": 900.0, "acquired_at": since}
    body = {"state": "released", "lease": lease, "last_error": err, "last_error_at": err_at}
    assert m.admission_from(None, 200, body).detail == want


class Script:
    """A reader that plays back readings, a fake monotonic clock that sleep advances."""

    def __init__(self, readings):
        self.readings, self.calls, self.now, self.sleeps = list(readings), 0, 1000.0, []

    def reader(self):
        a = self.readings[min(self.calls, len(self.readings) - 1)]
        self.calls += 1
        return a

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s

    def clock(self):
        return self.now


def lent(back_in_s, wall=0.0):
    return m.Admission(False, "released", lease_expires_at=None if back_in_s is None else wall + back_in_s)


def run(readings, budget, probe=2.0, said=None):
    s = Script(readings)
    out = m.await_admission(s.reader, budget, sleep=s.sleep, clock=s.clock, wall=lambda: 0.0,
                            probe_s=probe, say=None if said is None else said.append)
    return s, out


def test_admitting_or_unknown_returns_at_once():
    for first in (m.Admission(True, "serving"), m.Admission(None, "unknown")):
        s, out = run([first], 120.0)
        assert out is first and s.calls == 1 and s.sleeps == []


def test_lent_without_a_return_time_or_beyond_the_budget_is_reported_at_once():
    for first in (lent(None), lent(121.0)):
        s, out = run([first], 120.0)
        assert out is first and s.calls == 1 and s.sleeps == []


def test_a_lane_back_soon_is_waited_for_and_announced_once():
    said = []
    readings = [lent(5.0), lent(3.0), lent(1.0), m.Admission(True, "serving")]
    s, out = run(readings, 120.0, said=said)
    assert out.admitting is True and s.calls == 4 and s.sleeps == [2.0, 2.0, 2.0] and len(said) == 1


def test_an_expired_lease_on_an_occupied_card_waits_out_the_budget_exactly():
    s, out = run([lent(0.0)], 7.0, probe=2.0)     # remaining 0: always "about to come back"
    assert out.admitting is False
    assert s.sleeps == [2.0, 2.0, 2.0, 1.0]         # the last sleep never passes the budget
    assert s.calls == 1 + math.ceil(7.0 / 2.0)


def test_zero_or_negative_budget_never_sleeps():
    for budget in (0.0, -5.0):
        s, out = run([lent(0.0)], budget)
        assert s.sleeps == [] and s.calls == 1 and out.admitting is False


def test_random_waits_respect_the_budget_and_the_return_rule():
    rng = random.Random(21)
    for _ in range(400):
        budget, probe = rng.uniform(0, 30), rng.choice([0.5, 1.0, 2.0, 3.0])
        readings = []
        for _ in range(rng.randint(1, 40)):
            kind = rng.random()
            readings.append(m.Admission(True, "serving") if kind < 0.1 else
                            m.Admission(None, "unknown") if kind < 0.15 else
                            lent(None if kind < 0.2 else rng.uniform(0, 40)))
        s, out = run(readings, budget, probe)
        assert sum(s.sleeps) <= max(0.0, budget) + 1e-9
        assert s.calls <= 1 + math.ceil(max(0.0, budget) / probe) + 1e-9
        assert all(0 <= x <= probe for x in s.sleeps)
        played = [readings[min(i, len(readings) - 1)] for i in range(s.calls)]
        assert out is played[-1]
        assert all(a.admitting is False for a in played[:-1])          # it stops at the first non-False
        if out.admitting is False:                                      # and a False is returned only by rule
            left = 1000.0 + max(0.0, budget) - s.now
            rem = out.release_in_s(0.0)
            assert left <= 1e-9 or rem is None or rem > left


# ------------------------------------------------------------------ oracle: the real lane_admission
def _real():
    return pytest.importorskip("backend.core.ouroboros.governance.lane_admission")


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_urlopen(status, body):
    import urllib.error

    def urlopen(url, timeout=None):
        assert url.endswith("/v1/lease")
        if status is None:
            raise urllib.error.URLError("connection refused")
        if status != 200:
            raise urllib.error.HTTPError(url, status, "x", {}, io.BytesIO(b""))
        return _Resp(json.dumps(body).encode() if body is not None else b"")
    return urlopen


@pytest.mark.oracle
@pytest.mark.parametrize("cycle", [None, HELD, NOT_HELD])
@pytest.mark.parametrize("status, body", [
    (404, None), (500, None), (None, None), (200, {"state": "serving"}), (200, {"state": "Draining"}),
    (200, {}), (200, None),
    (200, {"state": "released", "lease": {"expires_at": 42, "acquired_at": 10},
           "last_error": "restore: x", "last_error_at": 11}),
    (200, {"state": "released", "lease": {"expires_at": 42.5, "acquired_at": 10},
           "last_error": "old", "last_error_at": 9}),
    (200, {"state": "serving", "lease": None, "last_error": "e", "last_error_at": 3}),
])
def test_verdict_matches_the_real_read_admission(monkeypatch, cycle, status, body):
    la = _real()
    monkeypatch.setattr(la.urllib.request, "urlopen", _fake_urlopen(status, body))
    real = la.read_admission("http://127.0.0.1:9", timeout_s=1.0, cycle_reader=lambda: cycle)
    mine = m.admission_from(cycle, status, body)
    assert (mine.admitting, mine.engine_state, mine.lease_expires_at) == \
           (real.admitting, real.engine_state, real.lease_expires_at)
    assert mine.release_by == real.release_by
    if status == 200:
        assert mine.detail == real.detail
    assert m.EXIT_LANE_LENT == la.EXIT_LANE_LENT and m.SERVING == la._SERVING


@pytest.mark.oracle
def test_defaults_match_the_real_siblings_module(monkeypatch):
    ts = pytest.importorskip("backend.core.ouroboros.governance.trinity_siblings")
    monkeypatch.delenv("JARVIS_TRINITY_PROBE_TIMEOUT_S", raising=False)
    monkeypatch.delenv("JARVIS_JPRIME_START_BUDGET_S", raising=False)
    assert ts.probe_timeout_s() == m.DEFAULT_PROBE_TIMEOUT_S
    assert ts.jprime_ready_budget_s() == m.DEFAULT_READY_BUDGET_S


@pytest.mark.oracle
def test_wait_matches_the_real_await_admission(monkeypatch):
    la = _real()
    rng = random.Random(5)
    for _ in range(150):
        budget, probe = rng.uniform(0, 20), rng.choice([1.0, 2.0, 3.0])
        monkeypatch.setattr(la, "_probe_timeout_s", lambda p=probe: p)
        base = time.time()
        # wall-clock offsets; a tie with a random float budget to within microseconds is improbable
        plan = [(True, None) if r < 0.1 else (None, None) if r < 0.15 else
                (False, None) if r < 0.2 else (False, float(rng.randint(0, 25)) + 0.5)
                for r in (rng.random() for _ in range(rng.randint(1, 30)))]
        mine_read = [m.Admission(a, "released", None if off is None else base + off) for a, off in plan]
        real_read = [la.LaneAdmission(a, "released", lease_expires_at=None if off is None else base + off)
                     for a, off in plan]
        s1 = Script(mine_read)
        out1 = m.await_admission(s1.reader, budget, sleep=s1.sleep, clock=s1.clock, wall=time.time,
                                 probe_s=probe)
        s2 = Script(real_read)
        out2 = la.await_admission("http://x", budget, say=lambda _l: None, reader=lambda _u: s2.reader(),
                                  sleep=s2.sleep, clock=s2.clock)
        assert s1.sleeps == pytest.approx(s2.sleeps) and s1.calls == s2.calls
        assert out1.admitting is out2.admitting
