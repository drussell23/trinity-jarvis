"""Tests for Exercise 12.1. Run: pytest docs/architecture/paper_assets/exercises/part-xii -k ex_12_1"""
from __future__ import annotations

import asyncio
import random

import pytest

from _exlib import load

m = load("ex_12_1_comm_protocol")


class Rec:
    def __init__(self):
        self.got = []

    def send(self, msg):
        self.got.append(msg)


class Boom:
    def send(self, msg):
        raise RuntimeError("transport down")


def test_sequence_parents_and_keys_for_one_op():
    rec = Rec()
    e = m.Emitter([rec], boot_id="b00t")
    for t in ("INTENT", "PLAN", "HEARTBEAT", "DECISION", "POSTMORTEM"):
        e.emit(t, "op-1")
    assert [x.seq for x in rec.got] == [1, 2, 3, 4, 5]
    # PLAN after INTENT has parent 1: the code, not the _prev_seq docstring.
    assert [x.causal_parent_seq for x in rec.got] == [None, 1, 2, 3, 4]
    assert rec.got[3].idempotency_key == "op-1:b00t:decision:4"
    assert [x.global_seq for x in rec.got] == [1, 2, 3, 4, 5]


def test_second_intent_has_no_parent_and_decision_first_has_none():
    e = m.Emitter([], boot_id="b")
    e.emit("INTENT", "a")
    again = e.emit("INTENT", "a")
    assert (again.seq, again.causal_parent_seq) == (2, None)
    d = e.emit("DECISION", "cross-prime-1")          # CrossRepoNarrator with no INTENT first
    assert (d.seq, d.causal_parent_seq) == (1, None)


def test_global_seq_spans_ops_and_correlation_defaults_to_op():
    e = m.Emitter([], boot_id="b", global_start=40)
    a = e.emit("INTENT", "a")
    b = e.emit("INTENT", "b")
    e.set_correlation_id("saga-9")
    c = e.emit("PLAN", "a")
    assert [a.global_seq, b.global_seq, c.global_seq] == [40, 41, 42]
    assert (a.correlation_id, b.correlation_id, c.correlation_id) == ("a", "b", "saga-9")
    assert c.seq == 2


def test_failing_transport_is_isolated():
    r1, r2 = Rec(), Rec()
    e = m.Emitter([r1, Boom(), r2], boot_id="b")
    e.emit("INTENT", "x")
    e.emit("PLAN", "x")
    assert len(r1.got) == len(r2.got) == 2
    assert e.failures == [(1, 1), (1, 2)]


def test_unknown_type_raises_and_counts_nothing():
    e = m.Emitter([], boot_id="b")
    with pytest.raises(ValueError):
        e.emit("THOUGHT", "x")
    assert e.emit("INTENT", "x").seq == 1


@pytest.mark.parametrize("payload, want", [
    ({"failed_phase": "VERIFY", "root_cause": "x"}, True),
    ({"failed_phase": None, "root_cause": "none"}, False),     # a landed change closes with a POSTMORTEM too
    ({"failed_phase": ""}, False),
    ({}, False), (None, False), (["failed_phase"], False), ("VERIFY", False),
])
def test_postmortem_is_failure(payload, want):
    assert m.postmortem_is_failure(payload) is want


def _msg(t, op, seq, parent, key=None):
    return m.Message(t, op, seq, parent, {}, key or f"{op}:b:{t.lower()}:{seq}")


def test_audit_flags_each_violation():
    s = [
        _msg("DECISION", "c", 1, None),          # first_not_intent only
        _msg("INTENT", "a", 1, None),
        _msg("HEARTBEAT", "a", 3, 2),            # seq_gap (2 missing), parent fine
        _msg("HEARTBEAT", "a", 2, 1),            # arrives late: seq_regress
        _msg("HEARTBEAT", "a", 2, 1),            # same key: duplicate, nothing else
        _msg("POSTMORTEM", "a", 4, 2),           # bad_parent
        _msg("HEARTBEAT", "a", 5, 4),            # after_postmortem
    ]
    assert m.audit(s) == [
        ("c", "first_not_intent", 1), ("a", "seq_gap", 3), ("a", "seq_regress", 2),
        ("a", "duplicate", 2), ("a", "bad_parent", 4), ("a", "after_postmortem", 5),
    ]
    assert m.open_ops(s) == ["c"]


def test_audit_accepts_a_clean_emitter_stream_and_open_ops():
    rec = Rec()
    e = m.Emitter([rec], boot_id="b")
    e.emit("INTENT", "a"); e.emit("INTENT", "b"); e.emit("PLAN", "a"); e.emit("POSTMORTEM", "a")
    assert m.audit(rec.got) == []
    assert m.open_ops(rec.got) == ["b"]


def test_random_interleavings_are_clean_and_perturbations_are_caught():
    rng = random.Random(12)
    for _ in range(200):
        rec = Rec()
        e = m.Emitter([rec], boot_id="b")
        scripts = {f"op{i}": ["INTENT"] + [rng.choice(["PLAN", "HEARTBEAT", "DECISION"])
                                           for _ in range(rng.randint(0, 5))] + ["POSTMORTEM"]
                   for i in range(rng.randint(1, 4))}
        while scripts:
            op = rng.choice(sorted(scripts))
            e.emit(scripts[op].pop(0), op)
            if not scripts[op]:
                del scripts[op]
        s = rec.got
        assert m.audit(s) == [] and m.open_ops(s) == []
        bad = list(s)
        kind = rng.choice(["drop", "dup", "swap"])
        i = rng.randrange(len(bad))
        if kind == "drop":
            del bad[i]
        elif kind == "dup":
            bad.insert(i + 1, bad[i])
        else:
            j = next((j for j in range(i + 1, len(bad)) if bad[j].op_id == bad[i].op_id), None)
            if j is None:
                bad.insert(i + 1, bad[i])
            else:
                bad[i], bad[j] = bad[j], bad[i]
        assert m.audit(bad) or m.open_ops(bad), kind


# ---- oracle: the real CommProtocol on the same calls ------------------------------------------

@pytest.mark.oracle
def test_oracle_matches_real_comm_protocol():
    cp = pytest.importorskip("backend.core.ouroboros.governance.comm_protocol")

    class ARec:
        def __init__(self):
            self.got = []

        async def send(self, msg):
            self.got.append(msg)

    class ABoom:
        async def send(self, msg):
            raise RuntimeError("down")

    real_rec = ARec()
    real = cp.CommProtocol(transports=[ABoom(), real_rec])
    mine_rec = Rec()
    mine = m.Emitter([Boom(), mine_rec], boot_id=real._boot_id)
    rng = random.Random(5)
    calls = []
    for _ in range(300):
        op = rng.choice(["op-a", "op-b", "op-c"])
        t = rng.choice(m.MESSAGE_TYPES)
        calls.append((t, op))
        if rng.random() < 0.05:
            calls.append(("CORR", f"saga-{rng.randint(1, 3)}"))

    async def drive():
        for t, op in calls:
            if t == "CORR":
                real.set_correlation_id(op)
                continue
            if t == "INTENT":
                await real.emit_intent(op, "g", [], "safe_auto", 1)
            elif t == "PLAN":
                await real.emit_plan(op, [], "none")
            elif t == "HEARTBEAT":
                await real.emit_heartbeat(op, "GENERATE", 0.0)
            elif t == "DECISION":
                await real.emit_decision(op, "applied", "x")
            else:
                await real.emit_postmortem(op, "none", None)
    asyncio.run(drive())
    for t, op in calls:
        if t == "CORR":
            mine.set_correlation_id(op)
        else:
            mine.emit(t, op)
    assert len(real_rec.got) == len(mine_rec.got)
    for r, x in zip(real_rec.got, mine_rec.got):
        assert (r.msg_type.value, r.op_id, r.seq, r.causal_parent_seq, r.idempotency_key, r.correlation_id) == \
               (x.msg_type, x.op_id, x.seq, x.causal_parent_seq, x.idempotency_key, x.correlation_id)
    gs = [r.global_seq for r in real_rec.got]
    assert all(b == a + 1 for a, b in zip(gs, gs[1:]))           # the process sequencer, consecutive
    for p in [{"failed_phase": "APPLY"}, {"failed_phase": None}, None, [1], "x", {}]:
        assert m.postmortem_is_failure(p) == cp.CommProtocol.postmortem_is_failure(p)
    assert m.MESSAGE_TYPES == tuple(t.value for t in cp.MessageType)
