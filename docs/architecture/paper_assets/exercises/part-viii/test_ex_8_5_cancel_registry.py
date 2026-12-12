"""Tests for Exercise 8.5. Run: pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_5"""
from __future__ import annotations

import asyncio
import random
import re
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_8_5_cancel_registry")

A = "op-019a3f2c-1d2e-7aaa-8bbb-000000000001-cau"
B = "op-019a3f2c-1d2f-7ccc-9ddd-000000000002-cau"     # same first 12 characters as A
C = "op-019a4000-0000-7eee-afff-000000000003-cau"


def _gls(*ops, operator=()):
    g = m.LoopService()
    for op in ops:
        g.start(op, operator=op in operator)
    return g


def test_prefix_cancels_every_match():
    g = _gls(A, B, C)
    assert g.request_cancel(A[:12]) is True
    assert g.is_cancel_requested(A) and g.is_cancel_requested(B) and not g.is_cancel_requested(C)
    assert g.request_cancel("op-") is True and g.is_cancel_requested(C)     # probe 3 of §52.13
    assert g.request_cancel("op-x") is False
    assert not g.is_cancel_requested(A[:12])                                 # membership is exact


def test_cancel_set_is_never_pruned():
    g = _gls(A, B)
    g.request_cancel("op-")
    g.finish(A)
    g.finish(B)
    assert g.cancel_set_size() == 2 and g.is_cancel_requested(A)
    assert g.request_cancel(A) is False                                      # only ACTIVE ops match


def test_cancel_all_reports_only_new_marks_sorted():
    g = _gls(C, B, A)
    g.request_cancel(B)
    assert g.request_cancel_all() == sorted([A, C])
    assert g.request_cancel_all() == []
    assert _gls().request_cancel_all() == []


def test_operator_ops_most_recent_first_and_only_active():
    g = _gls(A, B, C, operator=(A, C))
    g.start(A, operator=True)              # A again: most recent now, listed once
    assert g.operator_ops_active() == [A, C]
    g.finish(A)
    assert g.operator_ops_active() == [C]


def test_bare_cancel_targets_only_the_operators_own_work():
    g = _gls(A, B)                                       # autonomous work only
    assert m.handle_cancel(g, "") == (m.NOTHING_OF_YOURS, None)
    assert m.handle_cancel(g, "   ") == (m.NOTHING_OF_YOURS, None)
    assert not g.is_cancel_requested(A) and not g.is_cancel_requested(B)
    g.start(C, operator=True)
    msg, d = m.handle_cancel(g, None)
    assert msg == f"Cancel requested for {C}{m.FOUND_SUFFIX}" and d is None
    assert g.is_cancel_requested(C) and not g.is_cancel_requested(A)


def test_messages_and_class_d_argument():
    g = _gls(A, B)
    msg, d = m.handle_cancel(g, A[:12], immediate=True)
    assert msg == f"Cancel requested for {A[:12]}{m.FOUND_SUFFIX_IMMEDIATE}" and d == A[:12]
    assert m.handle_cancel(g, "op-zzz") == ("No active operation matching 'op-zzz'", None)
    msg, _ = m.handle_cancel(g, " " + A)                 # not stripped before matching
    assert msg == f"No active operation matching ' {A}'"


def test_token_registry_unique_or_nothing():
    r = m.TokenRegistry()
    for op in (A, B, C):
        r.get_or_create(op)
    assert r.find_by_prefix(A[:12]) is None              # ambiguous
    assert r.find_by_prefix(A[:16]) == A
    assert m.resolve_class_d(r, A[:12]) == A[:12]        # the record carries the prefix ...
    assert not r.is_cancelled(A) and not r.is_cancelled(B)   # ... and stops nothing
    assert m.resolve_class_d(r, C[:12]) == C and r.is_cancelled(C)
    assert m.resolve_class_d(r, A, enabled=False) is None and not r.is_cancelled(A)
    r.discard(B)
    assert r.find_by_prefix(A[:12]) == A and not r.is_cancelled("op-unknown")


def test_the_displayed_short_id_never_cancels_anything():
    assert m.short_id("op-019d6fbd-e010-7f4a-a118-7972ac22de4c-jarvis") == "7f4aa1"   # the docstring's id
    assert m.short_id("abc") == "abc" and m.short_id("op-0123456789") == "456789"
    g = _gls(A, B, C)
    for op in (A, B, C):
        s = m.short_id(op)
        assert s[0] == "7"                                   # the version digit, then 5 random digits
        assert m.handle_cancel(g, s) == (f"No active operation matching '{s}'", None)
    assert g.cancel_set_size() == 0


@pytest.mark.parametrize("args, want", [
    (("SAFE_AUTO", True, True), ["pre_generate", "green_preview", "pre_apply"]),
    (("SAFE_AUTO", False, True), ["pre_generate", "pre_apply"]),
    (("SAFE_AUTO", True, True, 0.0), ["pre_generate", "pre_apply"]),
    (("NOTIFY_APPLY", False, True), ["pre_generate", "yellow_window", "pre_apply"]),
    (("NOTIFY_APPLY", True, True, 2.0, 0.0), ["pre_generate", "pre_apply"]),
    (("NOTIFY_APPLY", True, False), ["pre_generate", "pre_apply"]),
    (("APPROVAL_REQUIRED", True, True), ["pre_generate", "pre_apply"]),
])
def test_checkpoints(args, want):
    assert [n for n, _ in m.checkpoints(*args)] == want


def test_checkpoint_reasons_and_observation():
    pts = m.checkpoints("NOTIFY_APPLY", True, True)
    assert m.observed(pts, 0) == ("pre_generate", "user_cancelled")
    assert m.observed(pts, 1) == ("yellow_window", "user_rejected_notify_apply")
    assert m.observed(pts, 2) == ("pre_apply", "user_cancelled")
    assert m.observed(pts, 3) is None
    g = m.checkpoints("SAFE_AUTO", True, True, diff_nonempty=False)
    assert [r for _, r in g] == ["user_cancelled", "user_cancelled"]
    assert dict(m.checkpoints("SAFE_AUTO", True, True))["green_preview"] == "user_rejected_safe_auto_preview"


def test_random_against_a_set_model():
    rng = random.Random(16)
    hexd = "0123456789abcdef"
    ids = [f"op-019a{''.join(rng.choice(hexd[:3]) for _ in range(4))}-{i:04x}-7000-8000-{i:012x}-cau"
           for i in range(30)]
    g, active, marked = m.LoopService(), set(), set()
    for _ in range(600):
        r = rng.random()
        if r < 0.35:
            op = rng.choice(ids)
            g.start(op)
            active.add(op)
        elif r < 0.55 and active:
            op = rng.choice(sorted(active))
            g.finish(op)
            active.discard(op)
        elif r < 0.95:
            p = rng.choice(ids)[: rng.randint(3, 20)]
            hit = {a for a in active if a.startswith(p)}
            assert g.request_cancel(p) is bool(hit)
            marked |= hit
        else:
            new = sorted(active - marked)
            assert g.request_cancel_all() == new
            marked |= set(new)
        assert g.cancel_set_size() == len(marked)
    assert all(g.is_cancel_requested(x) == (x in marked) for x in ids)


# ---------------------------------------------------------------------------- oracle

def _real_gls(active, operator=()):
    gm = pytest.importorskip("backend.core.ouroboros.governance.governed_loop_service")
    g = object.__new__(gm.GovernedLoopService)
    g._active_ops = set(active)
    g._cancel_requested = set()
    g._operator_ops = list(operator)
    return g


@pytest.mark.oracle
def test_loop_service_agrees_with_the_real_one():
    real = _real_gls([A, B, C], operator=[A, C, A])
    mine = _gls(A, B, C)
    for op in (A, C, A):
        mine.start(op, operator=True)
    assert real.operator_ops_active() == mine.operator_ops_active()
    for p in (A[:12], "op-x", C, "op-"):
        assert real.request_cancel(p) == mine.request_cancel(p)
        assert real._cancel_requested == {x for x in (A, B, C) if mine.is_cancel_requested(x)}
    real2, mine2 = _real_gls([A, B, C]), _gls(A, B, C)
    real2.request_cancel(B)
    mine2.request_cancel(B)
    assert real2.request_cancel_all() == mine2.request_cancel_all()


@pytest.mark.oracle
def test_verb_and_class_d_agree_with_the_real_repl(monkeypatch):
    sf = pytest.importorskip("backend.core.ouroboros.battle_test.serpent_flow")
    ct = pytest.importorskip("backend.core.ouroboros.governance.cancel_token")
    monkeypatch.delenv("JARVIS_MID_OP_CANCEL_ENABLED", raising=False)
    monkeypatch.delenv("JARVIS_MID_OP_CANCEL_REPL_IMMEDIATE", raising=False)
    strip = lambda s: re.sub(r"\[/?[a-z_ ]+\]", "", s).strip()   # Rich markup
    for active, operator, arg, imm in [
        ([A, B], [], "", False), ([A, B, C], [C], "", True), ([A, B], [], A[:12], True),
        ([A, B], [], "op-zzz", False), ([A], [], A, False),
    ]:
        printed, emitted = [], []
        real_gls = _real_gls(active, operator)
        stub = SimpleNamespace(_gls=real_gls,
                               _flow=SimpleNamespace(console=SimpleNamespace(
                                   print=lambda s, **k: printed.append(s))),
                               _emit_class_d_cancel=emitted.append)
        asyncio.run(sf.SerpentREPL._cancel_operation(stub, arg, imm))
        g = _gls(*active, operator=operator)
        msg, d = m.handle_cancel(g, arg, imm)
        assert strip(printed[-1]) == msg
        assert emitted == ([d] if d else [])
        assert real_gls._cancel_requested == {x for x in active if g.is_cancel_requested(x)}
    for prefix in (A[:12], A[:16], "op-zzz"):
        reg, mine = ct.CancelTokenRegistry(), m.TokenRegistry()
        for op in (A, B):
            reg.get_or_create(op)
            mine.get_or_create(op)
        sf.SerpentREPL._emit_class_d_cancel(SimpleNamespace(_gls=SimpleNamespace(_cancel_token_registry=reg)),
                                            prefix)
        m.resolve_class_d(mine, prefix)
        assert [reg.get(op).is_cancelled for op in (A, B)] == [mine.is_cancelled(op) for op in (A, B)]
        f = reg.find_by_prefix(prefix)
        assert (f.op_id if f else None) == mine.find_by_prefix(prefix)
    for op in (A, B, C, "op-019d6fbd-e010-7f4a-a118-7972ac22de4c-jarvis", "abc", "op-0123456789"):
        assert m.short_id(op) == sf._short_id(op)
    g = _real_gls([A, B, C])
    assert not any(g.request_cancel(sf._short_id(op)) for op in (A, B, C))
