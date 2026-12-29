"""The unified-supervisor defect sweep of 2026-10-19: each test pins one
defect a read-only review of unified_supervisor.py found and verified."""
from __future__ import annotations

import asyncio
import os
import time
import types
from pathlib import Path

import pytest

SRC = Path("unified_supervisor.py")


def _src() -> str:
    return SRC.read_text(encoding="utf-8")


# ---------------------------------------------- 1. what an invocation is
@pytest.mark.parametrize("argv, kind", [
    ([], "kernel"),
    (["--verbose"], "kernel"),
    (["--dry-run"], "command"),
    (["--dry"], "command"),                       # an abbreviation argparse accepts
    (["--task", "open notes"], "command"),
    (["--task=open notes"], "command"),
    (["-t", "open notes"], "command"),
    (["--test", "zone5"], "command"),
    (["--status"], "command"),
    (["--install-watchdog"], "command"),          # handled before the parser
    (["--approve-op", "op-1"], "command"),
    (["--takeover"], "own_kernel"),
    (["-f"], "own_kernel"),
    (["--restart"], "own_kernel"),
    (["--headless"], "own_kernel"),
])
def test_an_invocation_is_judged_by_its_parsed_options(argv, kind):
    """--dry-run, --test, --task, --takeover and -f were not in the control
    list: with a kernel running they attached to it, or -- when the checkout
    had moved on -- shut it down before doing their job."""
    import unified_supervisor as us
    assert us._invocation_kind(argv) == kind


def test_main_asks_the_parsed_classification():
    src = _src()
    start = src.index("def main() -> int:")
    assert '_is_control_invocation = _invocation_kind(sys.argv[1:]) != "kernel"' in src[start:start + 6000]
    assert "_CONTROL_FLAGS" not in src


# ----------------------------------- 2. one Trinity restart authority
def _integrator(us, monkeypatch, *, healthy, auto_restart=None, process=None):
    integ = object.__new__(us.TrinityIntegrator)
    comp = us.TrinityComponent(name="jarvis-prime")
    comp.sibling_key = "jprime"
    comp.state = "healthy" if healthy else "unhealthy"
    comp.process = process
    integ._jprime, integ._reactor = comp, None
    integ._max_restarts = 3
    integ._restart_budget_cooldown_seconds = 0.0
    integ.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None,
                                         debug=lambda *a, **k: None, success=lambda *a, **k: None,
                                         error=lambda *a, **k: None)
    calls = {"start": 0, "stop": 0}

    async def check(component):
        return healthy

    async def start(component):
        calls["start"] += 1
        return True

    async def stop(name):
        calls["stop"] += 1
        return True

    integ._check_health = check
    integ._start_component = start
    integ.stop_component = stop
    if auto_restart is None:
        monkeypatch.delenv("JARVIS_TRINITY_AUTO_RESTART", raising=False)
    else:
        monkeypatch.setenv("JARVIS_TRINITY_AUTO_RESTART", auto_restart)
    monkeypatch.setenv("JARVIS_TRINITY_RESTART_GRACE_S", "0")
    return integ, comp, calls


def test_a_serving_sibling_is_never_restarted(monkeypatch):
    """J-Prime adopted through trinity_siblings has no Popen; read by
    comp.process alone it looked dead and the DMS stopped and relaunched it."""
    import unified_supervisor as us
    integ, _, calls = _integrator(us, monkeypatch, healthy=True)
    assert asyncio.run(integ.restart_component("jarvis-prime")) is True
    assert calls == {"start": 0, "stop": 0}


def test_an_unhealthy_sibling_is_restarted_under_the_budget(monkeypatch):
    import unified_supervisor as us
    integ, comp, calls = _integrator(us, monkeypatch, healthy=False)
    assert asyncio.run(integ.restart_component("jarvis-prime")) is True
    assert calls == {"start": 1, "stop": 0}               # an adopted sibling has no child to stop
    assert comp.restart_count == 1


def test_the_auto_restart_opt_out_reaches_the_authority(monkeypatch):
    import unified_supervisor as us
    integ, _, calls = _integrator(us, monkeypatch, healthy=False, auto_restart="false")
    assert asyncio.run(integ.restart_component("jarvis-prime")) is False
    assert calls == {"start": 0, "stop": 0}


def test_an_exhausted_budget_stops_nothing(monkeypatch):
    import unified_supervisor as us
    integ, comp, calls = _integrator(us, monkeypatch, healthy=False,
                                     process=types.SimpleNamespace(returncode=None))
    comp.restart_count = 3
    assert asyncio.run(integ.restart_component("jarvis-prime")) is False
    assert calls == {"start": 0, "stop": 0}


def test_status_reads_an_adopted_siblings_state():
    src = _src()
    start = src.index("            # Check if process is running. A sibling adopted")
    assert "elif comp.sibling_key:" in src[start:start + 1200]


def test_the_kernel_no_longer_runs_a_second_restarter():
    src = _src()
    assert "_trinity_watchdog_loop" not in src
    assert "Auto-restart watchdog active" not in src


# --------------------------------------- 3. stale state after a clean exit
def test_the_kernel_clears_its_state_on_a_clean_shutdown(monkeypatch, tmp_path):
    import unified_supervisor as us
    from backend.core import state_dirs

    monkeypatch.setattr(us.Path, "home", classmethod(lambda cls: tmp_path))
    # This machine's data folder (backend.core.state_dirs) is home/.jarvis, as
    # on a machine whose ~/.jarvis is adopted.
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / ".jarvis"))
    state_dirs.reset_for_tests()
    port = tmp_path / ".jarvis" / "backend_port.json"
    port.parent.mkdir(parents=True)
    port.write_text("{}")
    us._cleanup_stale_state_on_exit()
    assert not port.exists()


def test_stale_state_is_cleared_by_the_kernel_not_by_atexit():
    """atexit never fires (the entry point ends with os._exit), and in a
    viewer or --status it would delete a live kernel's state."""
    src = _src()
    assert "_atexit.register(_cleanup_stale_state_on_exit)" not in src
    start = src.index('log_startup_checkpoint("shutdown_complete")')
    assert "await asyncio.to_thread(_cleanup_stale_state_on_exit)" in src[start:start + 600]
    assert src.count("await asyncio.to_thread(_cleanup_stale_state_on_exit)") == 2  # + expected emergency


# ------------------------------------------ 4. the Ouroboros event stream
def test_the_proactive_stream_is_one_module_under_both_names():
    import importlib
    a = importlib.import_module("backend.agi_os.proactive_event_stream")
    b = importlib.import_module("agi_os.proactive_event_stream")
    assert a is b


def test_spinal_cord_gets_a_stream_that_can_broadcast():
    from backend.core.event_stream import EventStreamProtocol
    assert hasattr(EventStreamProtocol, "broadcast_event")
    src = _src()
    start = src.index("_daemon = OuroborosDaemon(")
    assert "event_stream=_core_event_stream()," in src[start:start + 1200]


# ------------------------------------------- 5. intelligence phase budget
def _kernel_stub(us):
    k = object.__new__(us.JarvisSystemKernel)
    k._phase_deadlines = {}
    return k


def test_a_step_is_sized_to_what_is_left_of_its_phase(monkeypatch):
    import unified_supervisor as us
    monkeypatch.setenv("JARVIS_PHASE_STEP_MARGIN_S", "5")
    k = _kernel_stub(us)
    assert k._within_phase_budget("intelligence", 90.0) == 90.0      # no deadline recorded
    k._phase_deadlines["intelligence"] = time.monotonic() + 20.0
    assert 14.0 <= k._within_phase_budget("intelligence", 90.0) <= 15.0
    k._phase_deadlines["intelligence"] = time.monotonic() - 1.0
    assert k._within_phase_budget("intelligence", 90.0) == 1.0


def test_a_phase_timeout_recovers_model_serving():
    src = _src()
    start = src.index('self.logger.info("[Kernel] Intelligence phase cancelled')
    body = src[start:start + 1200]
    assert 'self._schedule_model_serving_recovery("intelligence_phase_timeout")' in body
    assert "if not (self._is_shutting_down or self._signal_handler.shutdown_requested):" in body


# ------------------------------------------- 6. governance fallback budget
def test_the_fallback_is_bounded_by_the_sum_of_its_steps():
    import unified_supervisor as us
    budgets = us.JarvisSystemKernel._governance_step_budgets()
    assert set(budgets) == {"stack", "governed_loop", "intake", "proactive_drive"}
    src = _src()
    assert "sum(self._governance_step_budgets().values())" in src
    assert "timeout=45.0," not in src


def test_a_service_that_does_not_start_in_time_is_stopped_not_abandoned(monkeypatch):
    import unified_supervisor as us
    monkeypatch.setenv("JARVIS_PHASE_STEP_MARGIN_S", "0.5")
    k = object.__new__(us.JarvisSystemKernel)
    k.logger = types.SimpleNamespace(warning=lambda *a, **k: None)
    seen = {"stopped": False, "start_cancelled": False}

    class Slow:
        async def start(self):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                seen["start_cancelled"] = True
                raise

        async def stop(self):
            seen["stopped"] = True

    assert asyncio.run(k._start_service_bounded(Slow(), "Slow", 0.2)) is False
    assert seen == {"stopped": True, "start_cancelled": True}


def test_a_service_that_starts_is_reported_started():
    import unified_supervisor as us
    k = object.__new__(us.JarvisSystemKernel)
    k.logger = types.SimpleNamespace(warning=lambda *a, **k: None)

    class Quick:
        async def start(self):
            return None

    assert asyncio.run(k._start_service_bounded(Quick(), "Quick", 1.0)) is True


# ------------------------------------------------- 7. .env precedence
def test_no_env_file_overrides_the_real_environment(monkeypatch, tmp_path):
    """The kernel applies the ONE layering: the shell beats every file, the
    root .env beats the overlays, and an overlay only fills."""
    import unified_supervisor as us
    from backend.core import env_bootstrap
    root = tmp_path / ".env"
    root.write_text("JARVIS_SWEEP_EXPLICIT=from-file\nJARVIS_SWEEP_LAYERED=root\n")
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / ".env").write_text("JARVIS_SWEEP_LAYERED=backend\nJARVIS_SWEEP_FILLED=backend\n")
    monkeypatch.setattr(env_bootstrap, "_repo_root", lambda: tmp_path)
    monkeypatch.delenv("JARVIS_ENV_FILE", raising=False)
    monkeypatch.setattr(env_bootstrap, "_LOADED", False)
    monkeypatch.setattr(env_bootstrap, "_SOURCES", {})
    monkeypatch.setattr(env_bootstrap, "_SHADOWED", {})
    monkeypatch.setattr(env_bootstrap, "_APPLIED", ())
    monkeypatch.setenv("JARVIS_SWEEP_EXPLICIT", "from-shell")
    monkeypatch.delenv("JARVIS_SWEEP_LAYERED", raising=False)
    monkeypatch.delenv("JARVIS_SWEEP_FILLED", raising=False)
    loaded = us._load_environment_files()
    assert os.environ["JARVIS_SWEEP_EXPLICIT"] == "from-shell"     # the shell wins
    assert os.environ["JARVIS_SWEEP_LAYERED"] == "root"            # the root beats an overlay
    assert os.environ["JARVIS_SWEEP_FILLED"] == "backend"          # an overlay fills
    assert loaded == [".env", ".env"]
    monkeypatch.delenv("JARVIS_SWEEP_LAYERED", raising=False)
    monkeypatch.delenv("JARVIS_SWEEP_FILLED", raising=False)


# ------------------------------------------ 8. the spoken goodbye is bounded
def test_shutdown_narration_cannot_hold_cleanup():
    """It is no longer awaited before the stop at all: it is started
    (_begin_farewell) and given a bounded time just before the voice stops
    (_finish_farewell) -- behaviour in tests/core/test_stop_steps.py."""
    src = _src()
    start = src.index("async def _finish_farewell(")
    body = src[start:src.index("def _shutdown_honoured", start)]
    assert '_teardown_seconds("farewell_wait_s"' in body
    assert "await asyncio.wait({task}, timeout=left)" in body and "task.cancel()" in body
    assert "await self._narrator.narrate_shutdown" not in src


# --------------------------------------- breadcrumbs reach a real directory
def test_phase_breadcrumbs_are_not_written_to_drive_root_tmp():
    src = _src()
    for name in ("jarvis_governance_trace.log", "jarvis_zone68_crash.log",
                 "jarvis_zone612_gate.log", "jarvis_zone612_status.log", "jarvis_zone612_crash.log"):
        assert f'"/tmp/{name}"' not in src, name
