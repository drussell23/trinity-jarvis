"""The boot judges the mind it has started, not one it has yet to start (PR 13).

2026-11-18 12:44-12:52 (supervisor-20261118-124204.log):

* the J-Prime gate ran BEFORE the Trinity launch: five 2 s probes of a
  J-Prime nobody had started spent its restart budget, and it was TERMINAL at
  12:45:22 -- the second the launch began (pid 71038, answering at 12:45:52);
* the pre-flight "Answering" check asked at 12:45:37, reached Claude, and
  reported Anthropic's "credit balance is too low" -- which nothing recorded;
* the boot ran the Google sign-in script, opened a browser unasked and held
  the kernel for 120 s;
* the kernel ended with no teardown, and the J-Prime it had started ran on.
"""
from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import sys
import types
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import jprime_lifecycle_controller as jlc
from backend.core.ouroboros.governance import trinity_siblings as ts

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _no_real_port_holders(monkeypatch):
    """The bring-up asks this host who holds a sibling's port (S3); a test of
    it must not read the operator's machine (2026-11-28: a real orphan held
    :8090 and failed a test that had nothing to do with it)."""
    from backend.core.ouroboros.governance import trinity_siblings as _ts
    monkeypatch.setattr(_ts, "_holders", lambda base: [])
    monkeypatch.setattr(_ts, "_serving_pids", lambda base: set())


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


@pytest.fixture
def _sibling_env(monkeypatch, tmp_path):
    for k in ("JARVIS_PRIME_URL", "JARVIS_TRINITY_AUTOSTART", "REACTOR_CORE_API_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("JARVIS_LOCAL_PRIME_ENABLED", "true")
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_NAME", "qwen3-coder-ov:30b")
    monkeypatch.setenv("JARVIS_TRINITY_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("JARVIS_JPRIME_START_BUDGET_S", "30")
    monkeypatch.setenv("JARVIS_JPRIME_START_CMD", "run-mind --port {port}")
    monkeypatch.setattr(ts, "sibling_staleness", lambda sib, base: None)
    monkeypatch.setattr(ts, "_STARTED", {})
    monkeypatch.setattr(ts, "_LAUNCHING", {})


# -- the launcher says what it is starting -----------------------------------------------------

def test_a_sibling_being_started_is_launching_until_it_answers(_sibling_env):
    clock = Clock()
    seen: List[str] = []

    spawned_at: List[int] = []

    def probe(url, _timeout):
        seen.append(ts.launching("localhost:8000"))           # however the address is written
        return clock.t >= 5.0

    def spawn(cmd, values):
        spawned_at.append(len(seen))

    out = ts.ensure_sibling("jprime", say=lambda m: None, probe=probe, spawn=spawn,
                            sleep=clock.sleep, clock=clock, lent=lambda sib, base: "")
    assert out.state == "started"
    (at,) = spawned_at
    assert at >= 1 and all(s == "" for s in seen[:at])      # before it is decided, nothing is starting
    assert all("jprime is being started by this process" in s for s in seen[at:-1])
    assert ts.launching("http://127.0.0.1:8000") == ""       # it answered: no longer starting
    assert ts.launching("http://127.0.0.1:8090") == ""       # another address is not it


def test_a_launch_past_its_ready_budget_is_not_starting_any_more(_sibling_env, monkeypatch):
    monkeypatch.setenv("JARVIS_JPRIME_START_BUDGET_S", "3")
    clock = Clock()
    seen: List[str] = []
    spawned: List[str] = []
    outlasted: List[str] = []

    def probe(url, _timeout):
        if spawned and not outlasted:
            # A probe that does not come back until the budget is spent: the
            # bring-up is still inside its loop, and it is no longer starting.
            clock.t += 10.0
            outlasted.append(ts.launching("http://127.0.0.1:8000"))
        seen.append(ts.launching("http://127.0.0.1:8000"))
        return False

    out = ts.ensure_sibling("jprime", say=lambda m: None, probe=probe,
                            spawn=lambda cmd, values: spawned.append(cmd),
                            sleep=clock.sleep, clock=clock, lent=lambda sib, base: "")
    assert out.state == "failed"
    assert outlasted == [""]
    assert seen[-1] == "" and ts.launching("http://127.0.0.1:8000") == ""


def test_siblings_are_spawned_tethered_to_this_process(_sibling_env, monkeypatch):
    calls: List[Any] = []

    def popen(argv, **kw):
        calls.append((argv, kw))
        return types.SimpleNamespace(pid=None)

    monkeypatch.setattr(ts.subprocess, "Popen", popen)
    ts._spawn("run-mind --port {port}", {"port": "8000"})
    argv, kw = calls[0]
    assert argv[1].endswith("tethered_run.py") and argv[2] == "--" and argv[3:] == ["run-mind", "--port", "8000"]
    assert kw["env"]["JARVIS_PARENT_PID"] == str(os.getpid()) and kw["start_new_session"] is True


def test_a_tethered_sibling_ends_when_its_starter_is_killed(tmp_path, monkeypatch):
    """The real spawn, the real tether: a starter ended with no teardown (as
    the kernel at 12:52) leaves no sibling running."""
    monkeypatch.setenv("JARVIS_TRINITY_LOG_DIR", str(tmp_path))
    starter = subprocess.Popen([sys.executable, "-c", (
        "import sys, time; sys.path.insert(0, %r)\n"
        "from backend.core.ouroboros.governance import trinity_siblings as ts\n"
        "p = ts._spawn('sleep 60', {})\n"
        "print(p.pid, flush=True); time.sleep(60)\n") % str(ROOT)], stdout=subprocess.PIPE, text=True,
        env={**os.environ, "JARVIS_TRINITY_LOG_DIR": str(tmp_path)})
    tether = int(starter.stdout.readline())
    try:
        deadline = __import__("time").monotonic() + 15
        while len(_group(tether)) < 2 and __import__("time").monotonic() < deadline:
            __import__("time").sleep(0.05)
        assert len(_group(tether)) >= 2                     # the tether and the sibling
        starter.kill()
        starter.wait()
        deadline = __import__("time").monotonic() + 15
        while _group(tether) and __import__("time").monotonic() < deadline:
            __import__("time").sleep(0.05)
        assert _group(tether) == []
    finally:
        for pid in _group(tether):
            try:
                os.kill(pid, 9)
            except OSError:
                pass


def _group(pgid: int) -> List[int]:
    out = subprocess.run(["ps", "-axo", "pid=,pgid="], capture_output=True, text=True).stdout.splitlines()
    return [int(a) for a, b in (line.split() for line in out if line.strip()) if int(b) == pgid]


# -- the controller does not call a starting service down ---------------------------------------

class _Probe:
    def __init__(self, verdicts: List[jlc.HealthVerdict]) -> None:
        self.verdicts = list(verdicts)

    async def check(self) -> jlc.HealthResult:
        verdict = self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]
        return jlc.HealthResult(verdict, ready_for_inference=verdict == jlc.HealthVerdict.READY)


def _controller(verdicts, launching) -> jlc.JprimeLifecycleController:
    ctrl = jlc.JprimeLifecycleController(host="127.0.0.1", port=8000)
    ctrl._probe = _Probe(verdicts)
    ctrl._launching = launching

    async def quiet(*_a, **_k):
        return None
    ctrl._prime_router_notify = quiet
    ctrl._prime_client_update = quiet
    return ctrl


def test_a_service_being_launched_is_starting_and_spends_no_restart_budget(monkeypatch):
    monkeypatch.setattr(jlc, "_BOOT_POLL_INTERVAL_S", 0.0)
    U, R = jlc.HealthVerdict.UNREACHABLE, jlc.HealthVerdict.READY
    ctrl = _controller([U] * 12 + [R], lambda: "jprime is being started by this process")
    level = asyncio.run(ctrl.ensure_ready(timeout=10))
    assert level == "LEVEL_0" and ctrl.state == jlc.LifecycleState.READY
    assert ctrl._restart_timestamps == []                    # twelve misses, no restart counted
    reasons = [t.reason_code for t in ctrl._transitions]
    assert "launch_in_flight" in reasons and "restart_budget_exhausted" not in reasons


def test_a_service_nobody_is_starting_is_unhealthy_as_before(monkeypatch):
    monkeypatch.setattr(jlc, "_BOOT_POLL_INTERVAL_S", 0.0)
    ctrl = _controller([jlc.HealthVerdict.UNREACHABLE], lambda: "")
    level = asyncio.run(ctrl.ensure_ready(timeout=10))
    assert level == "LEVEL_2" and ctrl.state == jlc.LifecycleState.TERMINAL
    assert "launch_in_flight" not in [t.reason_code for t in ctrl._transitions]


def test_the_controller_asks_the_launcher_by_its_own_address(monkeypatch):
    asked: List[str] = []
    monkeypatch.setattr(ts, "launching", lambda url: asked.append(url) or "")
    ctrl = jlc.JprimeLifecycleController(host="localhost", port=8123)
    assert ctrl._launch_in_flight() == "" and asked == ["http://localhost:8123"]


# -- the kernel's order --------------------------------------------------------------------------

def _function_source(name: str) -> str:
    src = (ROOT / "unified_supervisor.py").read_text()
    tree = ast.parse(src)
    node = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name == name)
    return ast.get_source_segment(src, node) or ""


def test_the_jprime_gate_runs_after_the_launch_and_before_trinity_is_ready():
    phase = _function_source("_phase_trinity")
    assert "ensure_ready(" not in phase                      # no gate before the launch
    gate = phase.index("await self._settle_jprime_gate()")
    assert phase.index("start_components(") < gate < phase.index('mark_component_ready("trinity"')
    assert "ensure_ready(" in _function_source("_settle_jprime_gate")


def test_the_checklist_waits_for_the_trinity_phase_before_it_judges(monkeypatch):
    import unified_supervisor as us
    from backend.core import console_view
    from backend.core import flight_check as fc

    monkeypatch.setattr(console_view, "narrate", lambda *a, **k: None)
    monkeypatch.setattr(fc, "_REGISTRY", {})
    order: List[str] = []

    async def go():
        async def trinity():
            await asyncio.sleep(0.05)
            order.append("trinity settled")

        kernel = types.SimpleNamespace(
            logger=types.SimpleNamespace(debug=lambda *_: None, warning=lambda *_: None),
            _current_startup_progress=96, _mark_startup_activity=lambda _what, stage: None,
            _trinity_phase_task=asyncio.ensure_future(trinity()))

        async def measure(self):
            return []

        async def broadcast(self, **kw):
            return None

        async def run(extra=()):
            order.append("checklist ran")
            return fc.Report((), 0.0)

        monkeypatch.setattr(fc, "run", run)
        kernel._measure_component_health = types.MethodType(measure, kernel)
        kernel._safe_broadcast = types.MethodType(broadcast, kernel)
        await us.JarvisSystemKernel._run_flight_check(kernel)

    asyncio.run(go())
    assert order == ["trinity settled", "checklist ran"]


def test_the_boot_never_runs_the_google_sign_in():
    src = (ROOT / "unified_supervisor.py").read_text()
    assert "Running OAuth setup" not in src
    tree = ast.parse(src)
    spawns = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
              and getattr(n.func, "attr", "") in ("create_subprocess_exec", "Popen", "run")
              and "google_oauth_setup" in ast.get_source_segment(src, n)]
    assert spawns == []


# -- an unfunded lane is recorded and skipped -----------------------------------------------------

@pytest.fixture
def _ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_PROVIDER_LIQUIDITY_PATH", str(tmp_path / "liq.json"))
    monkeypatch.setenv("JARVIS_PAID_LANE_VERDICT_TTL_S", "0")
    monkeypatch.delenv("JARVIS_PAID_LANES_ENABLED", raising=False)
    from backend.core.ouroboros.governance import paid_lanes
    monkeypatch.setattr(paid_lanes, "_verdict_cache", {})


class _Refused(Exception):
    def __init__(self, status: Any, message: str) -> None:
        super().__init__(message)
        self.status_code = status
        self.body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
        self.response = types.SimpleNamespace(headers={})


def test_an_out_of_credit_refusal_is_recorded_and_the_lane_is_no_longer_used(_ledger):
    from backend.core import prime_router as pr
    from backend.core.ouroboros.governance.economic_state import ECONOMIC, economic_view

    assert pr._cloud_lane_allowed()
    pr._fold_refusal("claude", _Refused(400, "Your credit balance is too low to access the Anthropic API."))
    assert economic_view("claude").get("state") == ECONOMIC
    assert not pr._cloud_lane_allowed()


def test_a_refusal_that_is_not_about_money_and_a_timeout_record_nothing(_ledger):
    from backend.core import prime_router as pr
    from backend.core.ouroboros.governance.economic_state import ECONOMIC, economic_view

    pr._fold_refusal("claude", _Refused(400, "messages: field required"))
    pr._fold_refusal("claude", asyncio.TimeoutError())
    assert economic_view("claude").get("state") != ECONOMIC
    assert pr._cloud_lane_allowed()


def test_the_cloud_call_reports_its_refusal_and_still_raises(_ledger, monkeypatch):
    from backend.core import prime_router as pr

    from backend.core import voice_brain_lane

    refused = _Refused(400, "Your credit balance is too low to access the Anthropic API.")

    async def held(job, payload, *, max_tokens, **params):   # the seam: its verdict, raised from the answer
        raise voice_brain_lane.classify(refused) from refused

    monkeypatch.setattr(voice_brain_lane, "claude_request", held)
    router = pr.PrimeRouter.__new__(pr.PrimeRouter)
    router._config = types.SimpleNamespace(cloud_timeout=5.0)
    with pytest.raises(voice_brain_lane.BrainFault) as raised:
        asyncio.run(router._generate_cloud("hi", None, None, 8, 0.0))
    assert raised.value.__cause__ is refused
    assert not pr._cloud_lane_allowed()
