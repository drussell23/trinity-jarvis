"""Tests for Exercise 5.4. Run: pytest docs/architecture/paper_assets/exercises/part-v -k ex_5_4"""
from __future__ import annotations

import random
import types

import pytest

from _exlib import load

m = load("ex_5_4_posture_hysteresis")

SIGNALS = list(m.DEFAULT_WEIGHTS)


def raw(**kw):
    d = {s: 0.0 for s in SIGNALS}
    d.update(kw)
    return d


def test_cold_signals_fall_back_to_maintain():
    s = m.scores(raw())
    assert s == {p: 0.0 for p in m.POSTURES}
    assert m.pick_winner(s) == ("CONSOLIDATE", 0.0, 0.0)       # tie-break order, not dict order
    assert m.infer(raw()) == ("MAINTAIN", 0.0)


def test_a_clear_harden_reading():
    s = m.scores(raw(fix_ratio=1.0, postmortem_failure_rate=0.5))
    assert s["HARDEN"] == pytest.approx(1.6) and s["EXPLORE"] == pytest.approx(-0.8)
    assert m.infer(raw(fix_ratio=1.0, postmortem_failure_rate=0.5)) == ("HARDEN", pytest.approx(1.0))


def test_normalization_clips_and_scales_orphans():
    n = m.normalize(raw(feat_ratio=1.7, fix_ratio=-0.2, worktree_orphan_count=25))
    assert (n["feat_ratio"], n["fix_ratio"], n["worktree_orphan_count"]) == (1.0, 0.0, 1.0)
    assert m.normalize(raw(worktree_orphan_count=3))["worktree_orphan_count"] == pytest.approx(0.3)


def test_winner_tie_break_and_confidence_edges():
    assert m.pick_winner({"MAINTAIN": 1.0, "HARDEN": 1.0, "EXPLORE": 1.0, "CONSOLIDATE": 0.5})[0] == "EXPLORE"
    assert m.pick_winner({"MAINTAIN": 0.3, "HARDEN": 0.2, "EXPLORE": 0.1, "CONSOLIDATE": 0.0}) == ("MAINTAIN", 0.3, 0.2)
    assert m.confidence(0.5, 0.5) == 0.0
    assert m.confidence(1.0, 0.25) == pytest.approx(0.75)
    assert m.confidence(-0.2, -0.5) == 1.0                    # clamped
    assert m.confidence(0.0, -1.0) == 1.0                      # eps denominator, then clamped


def test_floor_keeps_the_low_confidence():
    r = raw(feat_ratio=1.0, test_docs_ratio=1.0)              # EXPLORE 0.8, CONSOLIDATE 0.1, HARDEN 0.0, MAINTAIN 0.3
    posture, conf = m.infer(r)
    assert posture == "EXPLORE" and conf == pytest.approx(0.5 / 0.8)
    assert m.infer(r, floor=0.7) == ("MAINTAIN", pytest.approx(0.625))


def test_gate_timeline_at_the_300s_cadence():
    g = m.PostureGate()
    R = m.Reading
    assert g.offer(R("EXPLORE", 0.5, 0), 0) == (True, True)
    assert g.offer(R("HARDEN", 0.5, 300), 300) == (False, False)
    assert g.offer(R("HARDEN", 0.74, 600), 600) == (False, False)
    assert g.offer(R("HARDEN", 0.5, 900), 900) == (True, True)            # 900 s since the change: >=
    assert g.offer(R("EXPLORE", 0.75, 1200), 1200) == (True, True)        # bypass at exactly 0.75
    assert g.offer(R("EXPLORE", 0.2, 1500), 1500) == (True, False)        # refresh
    assert g.current == R("EXPLORE", 0.2, 1500) and g.last_change_at == 1200
    assert g.offer(R("HARDEN", 0.6, 1800), 1800) == (False, False)        # window counts from the change
    assert g.offer(R("HARDEN", 0.6, 2100), 2100) == (True, True)


def test_restart_without_marker_uses_the_last_refresh_and_override_wins():
    R = m.Reading
    g = m.PostureGate(current=R("EXPLORE", 0.5, 1000.0), last_change_at=None)
    assert g.offer(R("HARDEN", 0.1, 1500), 1500) == (False, False)
    assert g.offer(R("HARDEN", 0.1, 1899), 1899.9) == (False, False)
    assert g.offer(R("HARDEN", 0.1, 1900), 1900) == (True, True) and g.last_change_at == 1900
    h = m.PostureGate(current=R("EXPLORE", 0.5, 0.0), last_change_at=0.0)
    assert h.offer(R("HARDEN", 0.0, 10), 10, override_active=True) == (True, True)
    assert h.offer(R("CONSOLIDATE", 0.0, 20), 20, override_active=True) == (True, True)
    assert h.offer(R("EXPLORE", 0.1, 30), 30) == (False, False)           # override off: window from 20


def test_property_low_confidence_changes_are_at_least_a_window_apart():
    rng = random.Random(54)
    for _ in range(50):
        g = m.PostureGate()
        changes, t = [], 0.0
        for _ in range(200):
            t += 300.0
            d = g.offer(m.Reading(rng.choice(m.POSTURES), rng.uniform(0.0, 0.749), t), t)
            if d.changed:
                changes.append(t)
            assert g.current is not None
        assert all(b - a >= 900.0 for a, b in zip(changes, changes[1:]))
        assert changes[0] == 300.0
        # and the rate bound: at most one change per 3 cycles after the cold start
        assert len(changes) - 1 <= (200 - 1) // 3 + 1


# ---------------------------------------------------------------- oracle: the real inferrer and observer

def _env(monkeypatch):
    for v in ("JARVIS_POSTURE_HYSTERESIS_WINDOW_S", "JARVIS_POSTURE_HIGH_CONFIDENCE_BYPASS",
              "JARVIS_POSTURE_OBSERVER_INTERVAL_S", "JARVIS_POSTURE_CONFIDENCE_FLOOR",
              "JARVIS_POSTURE_WEIGHTS_OVERRIDE", "JARVIS_DIRECTION_INFERRER_ARC_CONTEXT_ENABLED"):
        monkeypatch.delenv(v, raising=False)


@pytest.mark.oracle
def test_inference_agrees_with_the_real_direction_inferrer(monkeypatch):
    di = pytest.importorskip("backend.core.ouroboros.governance.direction_inferrer")
    from backend.core.ouroboros.governance.posture import Posture, SignalBundle
    _env(monkeypatch)
    assert di.confidence_floor() == m.CONFIDENCE_FLOOR
    assert tuple(p.value for p in di._TIE_BREAK_ORDER) == m.TIE_BREAK_ORDER
    assert {s: {p.value: w for p, w in row.items()} for s, row in di.DEFAULT_WEIGHTS.items()} == m.DEFAULT_WEIGHTS
    assert list(di._SIGNAL_NAMES) == SIGNALS
    inf = di.DirectionInferrer()
    rng = random.Random(37)
    for i in range(400):
        vals = {s: rng.choice([0.0, 1.0, rng.uniform(-0.2, 1.2)]) for s in SIGNALS}
        vals["worktree_orphan_count"] = rng.randint(0, 15)
        reading = inf._infer_impl(SignalBundle(**vals))
        posture, conf = m.infer(vals)
        assert (reading.posture.value, reading.confidence) == (posture, pytest.approx(conf))
        sc = {p.value: v for p, v in di.DirectionInferrer._score(inf, inf._normalize(SignalBundle(**vals)),
                                                                   inf._resolve_weights()).items()}
        assert m.pick_winner(sc) == tuple(x.value if isinstance(x, Posture) else x
                                          for x in di.DirectionInferrer._pick_winner(
                                              {Posture(k): v for k, v in sc.items()}))


@pytest.mark.oracle
def test_gate_agrees_with_the_real_process_bundle(monkeypatch):
    po = pytest.importorskip("backend.core.ouroboros.governance.posture_observer")
    from backend.core.ouroboros.governance.posture import Posture, PostureReading
    _env(monkeypatch)
    assert (po.observer_interval_s(), po.hysteresis_window_s(), po.high_confidence_bypass()) == (
        m.OBSERVER_INTERVAL_S, m.HYSTERESIS_WINDOW_S, m.HIGH_CONFIDENCE_BYPASS)
    clock = [0.0]
    monkeypatch.setattr(po, "time", types.SimpleNamespace(time=lambda: clock[0]))
    rng = random.Random(12)
    for trial in range(30):
        store = types.SimpleNamespace(current=None, writes=[])
        store.append_history = lambda r: None
        store.append_audit = lambda r: None
        store.load_current = lambda s=store: s.current

        def write_current(r, change_marker_at=None, s=store):
            s.current = r
            s.writes.append(change_marker_at)
        store.write_current = write_current
        override = types.SimpleNamespace(active=None)
        override.is_expired = lambda: False
        override.active_posture = lambda o=override: o.active
        nxt = {}
        obs = object.__new__(po.PostureObserver)
        obs._inferrer = types.SimpleNamespace(infer=lambda bundle, arc_context=None: nxt["r"])
        obs._store, obs._override = store, override
        obs._last_change_at, obs._cycle_epoch = None, 0
        obs._cycles_ok = obs._cycles_skipped_hysteresis = 0
        start = rng.choice([None, "warm"])
        gate = m.PostureGate()
        if start:
            store.current = PostureReading(posture=Posture.EXPLORE, confidence=0.5, evidence=(), inferred_at=0.0,
                                           signal_bundle_hash="x", all_scores=())
            gate = m.PostureGate(current=m.Reading("EXPLORE", 0.5, 0.0))
        t = 0.0
        for _ in range(40):
            t += rng.choice([300.0, 300.0, 600.0, 899.0, 900.0])
            clock[0] = t
            p = rng.choice(m.POSTURES)
            c = rng.choice([0.1, 0.5, 0.74, 0.75, 0.9])
            ov = rng.random() < 0.1
            override.active = Posture.HARDEN if ov else None
            nxt["r"] = PostureReading(posture=Posture(p), confidence=c, evidence=(), inferred_at=t,
                                      signal_bundle_hash="x", all_scores=())
            ok_before = obs._cycles_ok
            out = obs._process_bundle(object(), build_arc_ctx=False)
            d = gate.offer(m.Reading(p, c, t), t, override_active=ov)
            assert (obs._cycles_ok > ok_before) == d.promoted
            assert (out.on_change_args is not None) == d.changed
            assert obs._last_change_at == gate.last_change_at
            assert (store.current.posture.value, store.current.confidence, store.current.inferred_at) == tuple(gate.current)
