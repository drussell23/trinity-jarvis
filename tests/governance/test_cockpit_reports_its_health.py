"""The organism judges whether it can work and says so; the cockpit pins what it said (Item 4, audit 2026-12-01).

* ``capability_state._read_ops`` read past sessions' summaries: a LIST read as
  one record (every count 0), empty unless an autonomy flag was set, and never
  the running session -- so "recovered" could never be reached.
* The cockpit judged capability in ITS OWN process, where no op counts exist
  and the remote host was never contacted.
* The organism's account of itself was printed into the transcript at each
  change and scrolled away.
"""
from __future__ import annotations

import asyncio
import inspect
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core.ouroboros.battle_test import cockpit_truth as ct
from backend.core.ouroboros.battle_test import session_recorder
from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachBridge
from backend.core.ouroboros.cli import ov
from backend.core.ouroboros.governance import capability_state as cs
from backend.core.ouroboros.governance import op_context
from backend.core.ouroboros.ui import truth_header as th
from backend.core.ouroboros.ui.truth_header import HealthSnapshot


def drawn(rows: Any) -> List[str]:
    """The rows as the operator sees them: through the strip's own renderer
    (``bipartite_layout.dynamic_row_lines``), escape codes removed."""
    import re
    from backend.core.ouroboros.battle_test.bipartite_layout import dynamic_row_lines
    return [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in dynamic_row_lines(rows)]

HEALTH = {"state": "degraded", "badge": "degraded", "reason": "2/3 ops completed, 1 failed", "funding_issue": False,
          "attempted": 3, "completed": 2, "failed": 1, "provenance": "fused"}


class Recorder:
    def __init__(self, attempted=0, completed=0, failed=0):
        self.counts = {"attempted": attempted, "completed": completed, "failed": failed,
                       "cancelled": 0, "queued": 0}

    @property
    def stats(self):
        return dict(self.counts)


@pytest.fixture
def recorder():
    held = Recorder()
    session_recorder.set_active_recorder(held)                            # type: ignore[arg-type]
    yield held
    session_recorder.set_active_recorder(None)


# ------------------------------------------------------------------ the counts are this session's, live
def test_the_counts_are_the_running_sessions(recorder):
    recorder.counts.update(attempted=5, completed=3, failed=2)
    assert cs.CapabilityEvaluator._read_ops() == (5, 3, 2, True)


def test_with_no_session_running_here_the_counts_are_unreadable_not_zero():
    session_recorder.set_active_recorder(None)
    assert cs.CapabilityEvaluator._read_ops() == (0, 0, 0, False)


def test_a_recorder_that_cannot_be_read_is_unreadable(recorder, monkeypatch):
    monkeypatch.setattr(Recorder, "stats", property(lambda self: {"attempted": 1}))
    assert cs.CapabilityEvaluator._read_ops() == (0, 0, 0, False)


def test_recovery_is_reached_when_an_op_completes_after_the_trouble(recorder, monkeypatch):
    """The rule it could never reach: blocked until strictly more ops have
    completed than when it degraded."""
    lanes = {"dry": True}
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_lanes", staticmethod(lambda: (lanes["dry"], "dw", True)))
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_remote", staticmethod(lambda: ("absent", "", True)))
    evaluator = cs.CapabilityEvaluator()
    recorder.counts.update(attempted=4, completed=2)
    assert evaluator.evaluate(fresh=True).state is cs.Capability.UNFUNDED
    lanes["dry"] = False
    held = evaluator.evaluate(fresh=True)
    assert held.state is cs.Capability.BLOCKED and held.held_by_hysteresis
    recorder.counts.update(attempted=5, completed=3)
    back = evaluator.evaluate(fresh=True)
    assert back.state is cs.Capability.HEALTHY and back.reason.startswith("recovered — 1 op(s)")


def test_a_fresh_reading_is_read_now_and_a_drawn_one_may_be_cached(recorder, monkeypatch):
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_lanes", staticmethod(lambda: (False, "", True)))
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_remote", staticmethod(lambda: ("absent", "", True)))
    monkeypatch.setenv(cs.TTL_ENV, "60")
    evaluator = cs.CapabilityEvaluator()
    recorder.counts.update(attempted=1, completed=1)
    assert evaluator.evaluate().completed == 1
    recorder.counts.update(attempted=2, completed=2)
    assert evaluator.evaluate().completed == 1                           # within the window: the cached reading
    assert evaluator.evaluate(fresh=True).completed == 2


# ------------------------------------------------------------------ one typed snapshot
def test_a_snapshot_is_made_from_the_verdict_and_reads_back_whole():
    reading = cs.CapabilityReading(state=cs.Capability.UNKNOWN, reason="no capability signal readable",
                                   attempted=1, completed=0, failed=1, provenance="partial")
    made = HealthSnapshot.from_reading(reading)
    assert made == HealthSnapshot(state="unknown", badge="blocked", reason="no capability signal readable",
                                  funding_issue=False, attempted=1, completed=0, failed=1, provenance="partial")
    assert HealthSnapshot.parse(made.to_dict()) == made
    unfunded = cs.CapabilityReading(state=cs.Capability.UNFUNDED, reason="dw is out of credit")
    assert HealthSnapshot.from_reading(unfunded).funding_issue is True


@pytest.mark.parametrize("change", [
    {"badge": "  "}, {"badge": 3}, {"reason": None}, {"attempted": -1}, {"completed": True},
    {"failed": 1.0}, {"funding_issue": "no"}, {"state": None}, {"provenance": 0},
])
def test_a_snapshot_not_of_its_shape_is_not_half_read(change):
    assert HealthSnapshot.parse({**HEALTH, **change}) is None


@pytest.mark.parametrize("found", [None, [], "healthy", {k: v for k, v in HEALTH.items() if k != "failed"}])
def test_no_snapshot_is_none(found):
    assert HealthSnapshot.parse(found) is None


def test_the_header_says_the_health_first_and_why_unless_healthy():
    assert th.fields({"health": HEALTH, "mode": "observe"})[0] == ("health", "degraded — 2/3 ops completed, 1 failed")
    assert th.line({"health": {**HEALTH, "badge": "healthy", "reason": "3/3 ops completed"}}) == "health healthy"
    assert th.line({"health": {**HEALTH, "reason": "  "}}) == "health degraded"
    assert th.line({"health": {"badge": "healthy"}, "mode": "observe"}) == "mode OBSERVE"   # not its shape: not drawn


# ------------------------------------------------------------------ judged in the organism
def test_the_organisms_report_carries_its_health_read_fresh(monkeypatch, tmp_path):
    from backend.core import kernel_checkout
    from backend.core.ouroboros.governance import landing_apply
    monkeypatch.setattr(kernel_checkout, "running_from", lambda root: None)
    monkeypatch.setattr(landing_apply, "status", lambda root: landing_apply.Report(True, "0 waiting"))
    asked: List[bool] = []

    class Evaluator:
        def evaluate(self, *, fresh=False, **kw):
            asked.append(fresh)
            return cs.CapabilityReading(state=cs.Capability.DEGRADED, reason="2/3 ops completed, 1 failed",
                                        attempted=3, completed=2, failed=1)
    monkeypatch.setattr(cs, "get_default_evaluator", lambda: Evaluator())
    found = ct.snapshot({}, root=tmp_path)
    assert found["health"] == HEALTH and asked == [True]

    def broken():
        raise RuntimeError("no verdict")
    monkeypatch.setattr(cs, "get_default_evaluator", broken)
    assert "health" not in ct.snapshot({}, root=tmp_path)                 # absent, never guessed


def test_a_lane_running_dry_is_watched():
    from backend.core.ouroboros.governance import provider_liquidity_ledger
    path = provider_liquidity_ledger.ledger_path()
    assert path.is_absolute() and path in ct.watched()


@pytest.fixture
def sock():
    folder = tempfile.mkdtemp(prefix="ovh", dir="/tmp")
    yield Path(folder) / "a.sock"
    shutil.rmtree(folder, ignore_errors=True)


async def until(check, tries: int = 400) -> bool:
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.01)
    return False


def test_an_operation_ending_says_it_again_and_a_phase_on_the_way_does_not(sock, tmp_path):
    counts = {"completed": 0}
    sent: List[Dict[str, Any]] = []
    ledger = tmp_path / "ready.json"
    ledger.write_text("[]")

    async def go():
        bridge = CockpitAttachBridge(path=sock, truth_provider=lambda: {"health": {"completed": counts["completed"]}},
                                     truth_paths=lambda: [ledger])
        real = bridge._broadcast
        bridge._broadcast = lambda frame: sent.append(frame) or real(frame)    # type: ignore[method-assign]
        assert await bridge.start()
        assert await until(lambda: bridge._truth != {})
        counts["completed"] = 1
        op_context._notify_phase_transition("op-1", "VALIDATE")             # on the way: nothing ended
        await asyncio.sleep(0.2)
        quiet = list(sent)
        op_context._notify_phase_transition("op-1", "COMPLETE")
        assert await until(lambda: len(sent) > len(quiet))
        counts["completed"] = 2
        op_context._notify_phase_transition("op-2", "POSTMORTEM")           # failing ends it too
        assert await until(lambda: sent[-1]["truth"]["health"]["completed"] == 2)
        await bridge.stop()
        return quiet
    quiet = asyncio.run(go())
    assert [f["truth"]["health"]["completed"] for f in sent if f.get("type") == "truth"] == [0, 1, 2]
    assert len([f for f in quiet if f.get("type") == "truth"]) == 1


def test_a_stopped_bridge_is_told_of_no_ending(sock):
    reads: List[int] = []
    before = list(op_context._PHASE_TRANSITION_OBSERVERS)

    async def go():
        bridge = CockpitAttachBridge(path=sock, truth_provider=lambda: reads.append(1) or {"mode": "observe"},
                                     truth_paths=lambda: [])
        assert await bridge.start()
        assert await until(lambda: len(reads) == 1)
        await bridge.stop()
        op_context._notify_phase_transition("op-1", "COMPLETE")
        await asyncio.sleep(0.2)
    asyncio.run(go())
    assert reads == [1] and op_context._PHASE_TRANSITION_OBSERVERS == before   # its observer left with it


def test_an_ending_on_another_thread_wakes_an_idle_loop_at_once(sock):
    """The loop is asleep in its selector (nothing else to do): only a
    thread-safe hand-off wakes it; a bare set would wait for its next timer."""
    import threading
    import time
    reads: List[int] = []

    async def go():
        loop = asyncio.get_running_loop()
        again = asyncio.Event()

        def provider():
            reads.append(1)
            if len(reads) == 2:
                loop.call_soon_threadsafe(again.set)
            return {"n": len(reads)}
        bridge = CockpitAttachBridge(path=sock, truth_provider=provider, truth_paths=lambda: [])
        assert await bridge.start()
        assert await until(lambda: len(reads) == 1)
        await asyncio.sleep(0.2)                                           # settled: the loop has nothing to do
        threading.Timer(0.3, op_context._notify_phase_transition, args=("op-1", "CANCELLED")).start()
        started = time.monotonic()
        await asyncio.wait_for(again.wait(), 5)                            # the loop's only timer: 5 s away
        took = time.monotonic() - started
        await bridge.stop()
        return took
    assert asyncio.run(go()) < 1.5


# ------------------------------------------------------------------ the cockpit pins what it was told
def ui_told(truth: Any) -> Any:
    ui = ov.AttachUI()
    ui.on_truth(truth)
    return ui


def test_the_account_is_pinned_above_the_status_line_and_held_as_a_copy():
    told = {"health": HEALTH, "mode": "observe"}
    ui = ov.AttachUI()
    repaints: List[int] = []
    ui._invalidate = lambda: repaints.append(1)                            # type: ignore[method-assign]
    assert ui.on_truth(told) is True and ui.on_truth(dict(told)) is False and repaints == [1]
    told["mode"] = "act"
    assert ui._truth["mode"] == "observe"
    rows = ui._status_rows()
    assert drawn(rows) == [f"  {th.line(ui._truth)}"]
    assert ui.on_truth(None) is True and ui._status_rows() == []


def test_markup_in_what_it_said_is_shown_not_obeyed():
    ui = ui_told({"health": {**HEALTH, "reason": "lane [bold]dw[/bold] failed"}})
    row = drawn(ui._truth_rows())[0]
    assert "lane [bold]dw[/bold] failed" in row                            # shown as typed, not styled


def test_with_contact_lost_it_is_kept_and_marked_as_last_reported(monkeypatch):
    ui = ui_told({"health": HEALTH})
    monkeypatch.setattr(ui, "_heartbeat_age", lambda: None)
    assert drawn(ui._truth_rows())[0].endswith(" (as last reported)") is False   # no heartbeat ever: not lost
    ui._heartbeat_arrived = 12.0
    assert drawn(ui._truth_rows())[0].endswith(" (as last reported)")
    monkeypatch.setattr(ui, "_heartbeat_age", lambda: 0.5)
    assert "as last reported" not in drawn(ui._truth_rows())[0]


def test_the_status_line_follows_the_pinned_account(monkeypatch):
    ui = ui_told({"health": HEALTH})
    from backend.core.ouroboros.battle_test import status_line
    monkeypatch.setattr(status_line, "payload_to_snapshot", lambda payload: object())
    monkeypatch.setattr(status_line, "render_snapshot", lambda snap, width: "GENERATE · $0.00")
    monkeypatch.setattr(ui, "_heartbeat_age", lambda: 0.5)
    assert drawn(ui._status_rows()) == drawn(ui._truth_rows()) + ["  GENERATE · $0.00"]
    monkeypatch.setattr(status_line, "render_snapshot", lambda snap, width: (_ for _ in ()).throw(ValueError()))
    assert drawn(ui._status_rows()) == drawn(ui._truth_rows())              # a broken status line keeps the account


def test_what_it_said_of_its_health_is_read_back():
    assert ov.AttachUI().reported_health() is None
    assert ui_told({"health": HEALTH}).reported_health() == HealthSnapshot.parse(HEALTH)


class Console:
    def __init__(self) -> None:
        self.printed: List[Any] = []

    def print(self, *args, **kw) -> None:
        self.printed.append(args)


@pytest.mark.parametrize("append_only,printed", [(False, 0), (True, 1)])
def test_a_change_is_printed_only_where_nothing_can_be_pinned(monkeypatch, append_only, printed):
    ui = ov.AttachUI()
    monkeypatch.setattr(type(ui), "append_only", property(lambda self: append_only))
    console = Console()
    assert ov._on_truth_frame(console, ui, {"health": HEALTH}) is bool(printed)
    assert ov._on_truth_frame(console, ui, {"health": HEALTH}) is False     # no change: nothing said
    assert len(console.printed) == printed


def test_the_attach_card_pins_the_account_it_carries():
    """Read from whichever function holds the session's hydration handler
    (it moved from ``run_attach`` into ``_attach_once`` when the window learned
    to reconnect): named, it went stale the day it moved."""
    holders = [fn for _, fn in inspect.getmembers(ov, inspect.isfunction)
               if fn.__module__ == ov.__name__ and "def _on_hydration" in inspect.getsource(fn)]
    assert len(holders) == 1, [fn.__name__ for fn in holders]
    source = inspect.getsource(holders[0])
    handler = source[source.index("def _on_hydration"):source.index("hydrated.set()")]
    assert 'ui.on_truth(payload.get("truth"))' in handler


def test_the_cockpit_judges_nothing_itself():
    source = inspect.getsource(ov)
    assert "get_default_evaluator" not in source and ".evaluate(" not in source


@pytest.mark.parametrize("health,warned", [({**HEALTH, "funding_issue": True}, True), (HEALTH, False), (None, False)])
def test_the_spend_warning_follows_the_organisms_word(monkeypatch, health, warned):
    from rich.console import Console as RichConsole
    import io
    out = io.StringIO()
    console = RichConsole(file=out, width=200, force_terminal=False)
    truth = {} if health is None else {"health": health}
    ov._render_hydration(console, {"truth": truth, "model": "m",
                                   "status": {"cost_budget_usd": 0.71, "cost_spent_usd": 0.0}})
    assert ("POLICY LIMIT" in out.getvalue()) is warned


def test_silence_alone_marks_it_as_last_reported_even_on_a_socket_left_open(monkeypatch):
    """A hung organism may leave the socket half-open and simply stop sending:
    the mark is set by the clock (the ONE window the pulse and roster retire
    on, attach_heartbeat.heartbeat_stale_after_s), not by the socket."""
    import time
    from backend.core.ouroboros.battle_test import attach_heartbeat
    monkeypatch.setenv("JARVIS_ATTACH_HEARTBEAT_STALE_S", "5")
    ui = ui_told({"health": HEALTH})
    ui._heartbeat_arrived = time.monotonic() - 1                           # a frame a second ago
    assert "as last reported" not in drawn(ui._truth_rows())[0]
    ui._heartbeat_arrived = time.monotonic() - attach_heartbeat.heartbeat_stale_after_s() - 1
    assert drawn(ui._truth_rows())[0].endswith(" (as last reported)")
