"""Tests for Exercise 12.3. Run: pytest docs/architecture/paper_assets/exercises/part-xii -k ex_12_3"""
from __future__ import annotations

import asyncio
import hashlib
import random
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_12_3_voice_gate")


def test_notification_id_is_per_op_and_type():
    assert m.notification_id("op-1", "DECISION") == hashlib.sha256(b"op-1:DECISION").hexdigest()[:12]
    assert m.notification_id("op-1", "DECISION") != m.notification_id("op-1", "INTENT")


@pytest.mark.parametrize("t, payload, want", [
    ("INTENT", {}, "signal_detected"),
    ("DECISION", {"outcome": "standard", "reason_code": "urgency_route:x"}, "applied"),   # a ROUTE decision
    ("DECISION", {"outcome": "notify_apply"}, "applied"),
    ("DECISION", {"outcome": "blocked"}, "approve"),
    ("DECISION", {"outcome": "blocked", "reason_code": "duplication"}, "duplication_blocked"),
    ("DECISION", {"reason_code": "similarity_escalation", "outcome": "escalated"}, "similarity_escalated"),
    ("DECISION", None, "applied"),
    ("POSTMORTEM", {"root_cause": "verify_regression: 2 failed", "failed_phase": "VERIFY"}, "verify_regression"),
    ("POSTMORTEM", {"root_cause": "none", "failed_phase": None}, "postmortem"),
    ("POSTMORTEM", {"root_cause": 7}, "postmortem"),
    ("PLAN", {}, "signal_detected"),
])
def test_map_phase(t, payload, want):
    assert m.map_phase(t, payload) == want


def test_one_yellow_op_as_the_narrator_hears_it():
    g = m.NarrationGate()
    script = [("INTENT", {}), ("DECISION", {"outcome": "standard"}), ("DECISION", {"outcome": "notify_apply"}),
              ("DECISION", {"outcome": "applied", "reason_code": "verified_landed"}),
              ("POSTMORTEM", {"root_cause": "none", "failed_phase": None})]
    for t, p in script:
        assert g.send(t, "op-1", p) == "queued"
    out = [g.narrate_next(now=1000.0 + i) for i in range(5)]
    assert [o[0] for o in out] == ["narrated", "narrated", "duplicate", "duplicate", "narrated"]
    assert out[1][3] == "applied"                       # the ROUTE decision is the one announced
    assert g.send("DECISION", "op-1", {"outcome": "applied"}) == "duplicate"   # pre-check at send
    assert g.send("INTENT", "op-2") == "queued"
    assert g.narrate_next(now=1004.0 + 30.0)[0] == "debounced"   # 30 s after op-1's POSTMORTEM
    assert g.send("INTENT", "op-3") == "queued"
    assert g.narrate_next(now=1004.0 + 60.0)[0] == "narrated"    # exactly 60 s: not < 60
    assert g.narrate_next(now=0.0) is None


def test_debounce_never_applies_to_decision_or_postmortem():
    g = m.NarrationGate(debounce_s=60.0)
    g.send("INTENT", "a"); g.send("DECISION", "b"); g.send("POSTMORTEM", "c")
    assert [g.narrate_next(5.0)[0] for _ in range(3)] == ["narrated"] * 3


def test_disabled_filtered_and_silent():
    assert m.NarrationGate(enabled=False).send("INTENT", "a") == "disabled"
    g = m.NarrationGate(synth_available=False)
    assert g.send("HEARTBEAT", "a") == "filtered" and g.send("PLAN", "a") == "filtered"
    g.send("INTENT", "a"); g.send("INTENT", "a")         # silent records nothing, so no dedup either
    assert [g.narrate_next(0.0)[0] for _ in range(2)] == ["silent", "silent"]
    assert g.narrated_ids() == ()
    g.send("INTENT", "b")
    assert g.narrate_next(1.0)[0] == "silent"            # and the debounce clock never started


def test_queue_drops_oldest_whatever_its_type():
    g = m.NarrationGate()
    g.send("POSTMORTEM", "first")
    for i in range(m.QUEUE_MAXSIZE):
        g.send("INTENT", f"op{i}")
    assert g.shed_count == 1
    assert len(g.queued()) == m.QUEUE_MAXSIZE
    assert g.queued()[0] == ("op0", "INTENT") and ("first", "POSTMORTEM") not in g.queued()


def test_narrated_set_is_fifo_bounded_not_lru():
    g = m.NarrationGate()
    for i in range(m.MAX_NARRATED_IDS):
        g.send("DECISION", f"op{i}")
        g.narrate_next(float(i))
    assert g.send("DECISION", "op0") == "duplicate"      # a hit does not refresh op0
    g.send("DECISION", "new")
    g.narrate_next(5000.0)
    assert len(g.narrated_ids()) == m.MAX_NARRATED_IDS
    assert m.notification_id("op0", "DECISION") not in g.narrated_ids()
    assert g.send("DECISION", "op0") == "queued"


class _Model:
    """A transparent model of the same rules, for the randomized comparison."""

    def __init__(self, deb):
        self.q, self.ids, self.last, self.shed, self.deb = [], [], float("-inf"), 0, deb

    def send(self, t, op):
        nid = m.notification_id(op, t)
        if t not in ("INTENT", "DECISION", "POSTMORTEM"):
            return "filtered"
        if nid in self.ids:
            return "duplicate"
        if len(self.q) == 50:
            self.q.pop(0); self.shed += 1
        self.q.append((op, t))
        return "queued"

    def step(self, now):
        if not self.q:
            return None
        op, t = self.q.pop(0)
        nid = m.notification_id(op, t)
        if nid in self.ids:
            return "duplicate"
        if t == "INTENT" and now - self.last < self.deb:
            return "debounced"
        self.ids.append(nid)
        self.ids = self.ids[-1000:]
        self.last = now
        return "narrated"


def test_random_traces_against_a_model():
    rng = random.Random(68)
    g, ref, now = m.NarrationGate(debounce_s=20.0), _Model(20.0), 0.0
    for _ in range(5000):
        if rng.random() < 0.6:
            t = rng.choice(["INTENT", "DECISION", "POSTMORTEM", "HEARTBEAT"])
            op = f"op{rng.randint(0, 60)}"
            assert g.send(t, op) == ref.send(t, op)
        else:
            now += rng.choice([0.0, 1.0, 7.0, 25.0])
            got = g.narrate_next(now)
            want = ref.step(now)
            assert (got[0] if got else None) == want
    assert g.shed_count == ref.shed


# ---- oracle: the real VoiceNarrator with a stub synthesizer and arbiter --------------------------

def _drive_real(monkeypatch, synth_on, trace):
    vn = pytest.importorskip("backend.core.ouroboros.governance.comms.voice_narrator")
    cp = pytest.importorskip("backend.core.ouroboros.governance.comm_protocol")
    monkeypatch.setenv("OUROBOROS_NARRATOR_ENABLED", "true")
    monkeypatch.setenv("JARVIS_KAREN_SYNTH_ENABLED", "true")
    clock = SimpleNamespace(t=0.0)
    monkeypatch.setattr(vn, "time", SimpleNamespace(monotonic=lambda: clock.t))
    fired = []

    class Synth:
        async def synthesize(self, view):
            yield "ok"

    class Arb:
        def fire_filler(self):
            fired.append(1)

        def submit(self, req):
            pass

    async def say(*a, **k):
        return True

    mine = m.NarrationGate(debounce_s=30.0, synth_available=synth_on)

    async def run():
        n = vn.VoiceNarrator(say_fn=say, debounce_s=30.0,
                             synthesizer=Synth() if synth_on else None, arbiter=Arb() if synth_on else None)
        n._ensure_drain_started = lambda: None        # we play the drain worker ourselves
        for step in trace:
            if step[0] == "send":
                _, t, op, payload = step
                await n.send(cp.CommMessage(cp.MessageType[t], op, 1, None, dict(payload)))
                mine.send(t, op, payload)
            else:
                clock.t = step[1]
                got = mine.narrate_next(step[1])
                before = len(fired)
                if n._narrate_queue.empty():
                    assert got is None
                else:
                    await n._narrate_one(n._narrate_queue.get_nowait())
                    assert (len(fired) > before) == (got[0] == "narrated")
            assert tuple(n._narrated_ids) == mine.narrated_ids()
            assert n._shed_count == mine.shed_count
            assert tuple((x.op_id, x.msg_type.name) for x in list(n._narrate_queue._queue)) == mine.queued()
    asyncio.run(run())


def _trace(seed):
    rng = random.Random(seed)
    out, now = [], 0.0
    for _ in range(1500):
        if rng.random() < 0.65:
            t = rng.choice(["INTENT", "DECISION", "POSTMORTEM", "PLAN", "HEARTBEAT"])
            p = rng.choice([{}, {"outcome": "applied", "reason_code": "x", "target_files": ["a.py"]},
                            {"root_cause": "verify_regression: x", "failed_phase": "VERIFY"}])
            out.append(("send", t, f"op{rng.randint(0, 80)}", p))
        else:
            now += rng.choice([0.0, 5.0, 31.0])
            out.append(("step", now))
    return out


@pytest.mark.oracle
def test_oracle_real_narrator_with_synthesis(monkeypatch):
    _drive_real(monkeypatch, True, _trace(1))


@pytest.mark.oracle
def test_oracle_real_narrator_without_synthesis_is_silent(monkeypatch):
    _drive_real(monkeypatch, False, _trace(2))


@pytest.mark.oracle
def test_oracle_constants_and_phase_map():
    vn = pytest.importorskip("backend.core.ouroboros.governance.comms.voice_narrator")
    cp = pytest.importorskip("backend.core.ouroboros.governance.comm_protocol")
    assert {t.name for t in vn._NARRATE_TYPES} == m.NARRATE_TYPES
    assert (vn._MAX_NARRATED_IDS, vn._NARRATE_QUEUE_MAXSIZE) == (m.MAX_NARRATED_IDS, m.QUEUE_MAXSIZE)
    rng = random.Random(3)
    for _ in range(300):
        t = rng.choice(list(cp.MessageType))
        p = {k: rng.choice(vals) for k, vals in {
            "outcome": ["applied", "validated", "blocked", "standard", "notify_apply", ""],
            "reason_code": ["duplication", "similarity_escalation", "x"],
            "root_cause": ["verify_regression: y", "none", 3]}.items() if rng.random() < 0.7}
        msg = cp.CommMessage(t, "op", 1, None, p)
        assert m.map_phase(t.name, p) == vn.VoiceNarrator._map_phase(msg)
