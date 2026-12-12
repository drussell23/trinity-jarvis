"""Every key and verb the cockpit offers reaches a handler -- and says so.

Pins the 2026-10-20 finding: from an attached `ov` cockpit, y/n on a pending
apply, Esc, `/help`, `/accept`, `/reject` and ~30 more verbs ended in a debug
line. Three breaks stacked: the verbs lived only in SerpentREPL (never built in
a headless daemon), the confirm keys read the daemon's pending table from the
cockpit process (always empty) and sent a bare verb whose handler required an
op id, and bare `cancel` never matched its branch (nor had the REPL its GLS).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from rich.console import Console

from backend.core.ouroboros.battle_test import menu_bindings, pending_apply
from backend.core.ouroboros.battle_test.serpent_flow import SerpentREPL
from backend.core.ouroboros.governance import review_coordinator
from backend.core.ouroboros.governance.approval_narrator import interpret_answer


# ---------------------------------------------------------------------------
# Verdict verbs at an armed gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text,subject,want", [
    ("/accept", "op-1", True),
    ("/reject", "op-1", False),
    ("/accept op-1", "op-1-long-id", True),        # a shown short id counts
    ("/accept op-2", "op-1", None),                # another op's review: not this gate
    ("/accept op-2", "", None),                    # names an op, nothing to compare
    ("/cancel", "op-1", None),                     # Esc is not "refuse this gate"
    ("y", "op-1", True),
    ("no", "op-1", False),
    ("/help", "op-1", None),
])
def test_verdict_verbs(text, subject, want):
    assert interpret_answer(text, subject=subject) is want


# ---------------------------------------------------------------------------
# Open windows: one definition for the strip and the keys
# ---------------------------------------------------------------------------


def _payload(*rows):
    return {"rows": [{"op_id": o, "remaining_s": s, "reason": ""} for o, s in rows]}


def test_open_windows_ages_and_orders():
    payload = _payload(("op-late", 4.0), ("op-soon", 2.0), ("op-gone", 0.5))
    assert pending_apply.open_windows(payload, age_s=1.0) == ["op-soon", "op-late"]
    assert pending_apply.open_windows(payload, age_s=5.0) == []
    assert pending_apply.open_windows(None) == []


def test_confirm_keys_answer_the_soonest_window_by_name():
    from prompt_toolkit.key_binding import KeyBindings

    sent = []
    kb = KeyBindings()
    n = menu_bindings.install_confirm_actions(
        kb, submit=sent.append, windows=lambda: ["op-soon", "op-late"],
    )
    assert n >= 2
    by_desc = {b.handler.__name__ + str(i): b for i, b in enumerate(kb.bindings)}
    for b in kb.bindings:
        b.handler(SimpleNamespace())
    assert "/accept op-soon" in sent and "/reject op-soon" in sent
    assert by_desc  # bindings exist


def test_keys_arm_only_while_a_window_is_open():
    assert menu_bindings.gate_is_pending(lambda: ["op-1"]) is True
    assert menu_bindings.gate_is_pending(lambda: []) is False
    assert menu_bindings.gate_is_pending(lambda: 1 / 0) is False


# ---------------------------------------------------------------------------
# The REPL verb chain
# ---------------------------------------------------------------------------


class _Flow:
    def __init__(self):
        self.console = Console(record=True, width=200)

    def said(self) -> str:
        return self.console.export_text()


class _GLS:
    def __init__(self, mine):
        self._mine = list(mine)
        self.cancelled = []

    def operator_ops_active(self):
        return list(self._mine)

    def request_cancel(self, op_id):
        self.cancelled.append(op_id)
        return True


class _Coordinator:
    def __init__(self, waiting):
        self.waiting = tuple(waiting)
        self.accepted, self.rejected = [], []

    def awaiting_decision(self):
        return self.waiting

    def record_accept(self, op_id):
        self.accepted.append(op_id)
        return op_id in self.waiting

    def record_reject(self, op_id):
        self.rejected.append(op_id)
        return op_id in self.waiting


def _repl(gls=None):
    flow = _Flow()
    return SerpentREPL(flow=flow, gls_resolver=lambda: gls), flow


def _organism(gls=None):
    """A REPL inside its organism: the harness's command registry installed
    (command_plane), so /cancel reaches its one owner as it does in a run."""
    from backend.core.ouroboros.battle_test import command_plane
    from backend.core.ouroboros.battle_test.harness import BattleTestHarness
    command_plane.reset_for_tests()
    repl, flow = _repl(gls)
    h = BattleTestHarness.__new__(BattleTestHarness)
    h._serpent_repl = repl
    h._repl_print = lambda text: flow.console.print(text)
    h._command_plane()
    return repl, flow


@pytest.mark.asyncio
async def test_bare_cancel_stops_my_own_work():
    gls = _GLS(["op-mine"])
    repl, flow = _organism(gls)
    assert await repl._dispatch_repl_command("/cancel") is True
    assert gls.cancelled == ["op-mine"]


@pytest.mark.asyncio
async def test_the_bare_word_cancel_is_plain_text_and_cancels_nothing():
    """2026-12-01: a command starts with "/" (command_line); the word alone is
    a sentence, handed on, never a verb."""
    gls = _GLS(["op-mine"])
    repl, flow = _repl(gls)
    assert await repl._dispatch_repl_command("cancel") is False
    assert gls.cancelled == []


@pytest.mark.asyncio
async def test_bare_cancel_with_nothing_of_mine_says_so():
    repl, flow = _organism(_GLS([]))
    assert await repl._dispatch_repl_command("/cancel") is True
    assert "nothing of yours is running" in flow.said()


@pytest.mark.asyncio
async def test_the_gls_is_resolved_when_asked():
    holder = {"gls": None}
    repl, flow = _organism()
    repl._gls_resolver = lambda: holder["gls"]
    holder["gls"] = _GLS(["op-late-boot"])            # the service started after the REPL
    await repl._dispatch_repl_command("/cancel op-late-boot")
    assert holder["gls"].cancelled == ["op-late-boot"]


@pytest.mark.asyncio
@pytest.mark.parametrize("waiting,line,accepted,phrase", [
    (("op-1",), "/accept", ["op-1"], "Applying it now"),
    ((), "/accept", [], "Nothing is waiting"),
    (("op-1", "op-2"), "/accept", [], "which one?"),
    (("op-1", "op-2"), "/accept op-2", ["op-2"], "Applying it now"),
])
async def test_a_verdict_resolves_against_what_is_waiting(monkeypatch, waiting, line, accepted, phrase):
    coord = _Coordinator(waiting)
    monkeypatch.setattr(review_coordinator, "get_default_coordinator", lambda: coord)
    repl, flow = _repl()
    assert await repl._dispatch_repl_command(line) is True
    assert coord.accepted == accepted
    assert phrase in flow.said()


@pytest.mark.asyncio
async def test_reject_resolves_the_same_way(monkeypatch):
    coord = _Coordinator(("op-1",))
    monkeypatch.setattr(review_coordinator, "get_default_coordinator", lambda: coord)
    repl, flow = _repl()
    await repl._dispatch_repl_command("/reject")
    assert coord.rejected == ["op-1"] and "won't apply" in flow.said()


# ---------------------------------------------------------------------------
# The harness: cockpit lines reach the chain; the unknown is answered
# ---------------------------------------------------------------------------


def _harness(flow, *, interactive=False):
    from backend.core.ouroboros.battle_test.harness import BattleTestHarness

    h = BattleTestHarness.__new__(BattleTestHarness)
    h._serpent_flow = flow
    h._serpent_repl = object() if interactive else None
    h._governed_loop_service = _GLS(["op-mine"])
    return h


@pytest.mark.asyncio
async def test_a_cockpit_line_reaches_the_repl_chain(monkeypatch):
    coord = _Coordinator(("op-1",))
    monkeypatch.setattr(review_coordinator, "get_default_coordinator", lambda: coord)
    flow = _Flow()
    h = _harness(flow)
    assert await h._dispatch_via_repl_chain("/accept") is True
    assert coord.accepted == ["op-1"]
    assert h._repl_chain() is h._repl_chain()           # one dispatch REPL, reused


@pytest.mark.asyncio
async def test_a_daemon_terminal_line_is_not_dispatched_twice():
    from backend.core.ouroboros.battle_test.attach_session import session_scope

    h = _harness(_Flow(), interactive=True)
    assert await h._dispatch_via_repl_chain("/accept") is False     # its own REPL declined it
    with session_scope("cockpit-1"):
        assert await h._dispatch_via_repl_chain("/accept") is True  # a cockpit's line


def test_an_unknown_verb_is_answered_where_the_operator_looks():
    flow = _Flow()
    _harness(flow)._say_unknown_command("/frobnicate now")
    assert "I don't know '/frobnicate'" in flow.said()
