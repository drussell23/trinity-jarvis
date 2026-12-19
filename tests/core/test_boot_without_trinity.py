"""A boot with J-Prime and Reactor off reaches READY, and answers on Claude.

2026-12-16 17:23, the first boot with ``JARVIS_TRINITY_ENABLED=false`` on the
16 GB Mac:

* it failed at its last step -- ``LifecycleFatalError('Invalid transition:
  starting_intelligence + ready')``: the lifecycle reaches READY only through
  STARTING_TRINITY, and the kernel entered that state inside
  ``_phase_trinity()``, the phase's body, which runs only with Trinity on;
* the pre-flight checklist's "Answering" was refused -- ``UnheldPaidRequest``:
  ``prime_router``, the router most commands go through, sent its Claude
  requests on a client of its own, around the paid-call seam, and the
  transport guard refuses a billed request that is not held. With J-Prime
  away nothing it routed could answer.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
import types
from pathlib import Path
from typing import Iterator, List

import pytest

REPO = Path(__file__).resolve().parents[2]
SUPERVISOR = REPO / "unified_supervisor.py"


# -- the lifecycle -------------------------------------------------------------

def _functions(tree: ast.AST) -> Iterator[ast.AST]:
    return (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))


def _is_trinity_start(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "TRINITY_START"


def _calls_phase_trinity(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_phase_trinity"
               for n in ast.walk(node))


def _guards_on_trinity_enabled(node: ast.If) -> bool:
    return any(isinstance(n, ast.Attribute) and n.attr == "trinity_enabled" for n in ast.walk(node.test))


@pytest.fixture(scope="module")
def supervisor() -> ast.Module:
    return ast.parse(SUPERVISOR.read_text(encoding="utf-8"))


def test_the_phase_body_does_not_enter_the_phase(supervisor: ast.Module) -> None:
    [body] = [f for f in _functions(supervisor) if f.name == "_phase_trinity"]
    assert not any(_is_trinity_start(n) for n in ast.walk(body)), (
        "_phase_trinity runs only with Trinity on: entering STARTING_TRINITY there leaves a boot with "
        "it off unable to reach READY")


def test_the_kernel_enters_phase_five_before_asking_whether_trinity_is_on(supervisor: ast.Module) -> None:
    """In the startup sequence, phase 5 is entered (the TRINITY_START
    transition, inline or by a method that makes it) before the
    ``if ... trinity_enabled`` that runs the phase's body -- and outside it,
    so neither branch can skip it."""
    enterers = {f.name for f in _functions(supervisor)
                if f.name != "_phase_trinity" and any(_is_trinity_start(n) for n in ast.walk(f))}
    [owner] = [f for f in _functions(supervisor)
               if any(_calls_phase_trinity(n) for n in ast.walk(f)) and f.name != "_phase_trinity"]

    def enters(node: ast.AST) -> bool:
        return _is_trinity_start(node) or (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in enterers)

    gates = [n for n in ast.walk(owner)
             if isinstance(n, ast.If) and _guards_on_trinity_enabled(n) and _calls_phase_trinity(n)]
    assert gates, "the startup sequence no longer gates the phase body on trinity_enabled"
    entries = [n.lineno for n in ast.walk(owner) if enters(n)]
    assert entries and min(entries) < min(g.lineno for g in gates)
    assert not any(enters(n) for g in gates for n in ast.walk(g))


def test_a_boot_that_skips_the_phase_body_still_reaches_running() -> None:
    from backend.core.kernel_lifecycle_engine import KernelState, LifecycleEngine, LifecycleEvent

    engine = LifecycleEngine()
    for event in (LifecycleEvent.PREFLIGHT_START, LifecycleEvent.BRINGUP_START, LifecycleEvent.BACKEND_START,
                  LifecycleEvent.INTEL_START, LifecycleEvent.TRINITY_START):
        engine.transition(event, actor="test", reason="phase boundary")
    assert engine.transition(LifecycleEvent.READY, actor="test", reason="all phases complete") == KernelState.RUNNING


# -- the router's Claude lane ------------------------------------------------------

def _router(pr):
    router = pr.PrimeRouter.__new__(pr.PrimeRouter)
    router._config = pr.PrimeRouterConfig()
    return router


def test_the_routers_answer_is_a_held_call_under_the_policys_job(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import prime_router as pr, voice_brain_lane
    from backend.core.interactive_brain_router import claude_job_for

    seen = {}

    async def held(job, payload, *, max_tokens, **params):
        seen.update(job=job, payload=payload, max_tokens=max_tokens, params=params)
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=" ready ")],
                                     model="the-policys-model", usage=None)

    monkeypatch.setattr(voice_brain_lane, "claude_request", held)
    context = [{"role": "user", "content": "earlier"}]
    response = asyncio.run(_router(pr)._generate_cloud("Reply ready", None, context, 8, 0.0, stop=["\n"]))
    assert seen["job"] == claude_job_for("heavy") != ""
    assert seen["payload"]["messages"] == [*context, {"role": "user", "content": "Reply ready"}]
    assert seen["payload"]["system"] and seen["max_tokens"] == 8
    assert seen["params"] == {"stop_sequences": ["\n"]}          # no sampling parameter: current models refuse one
    assert context == [{"role": "user", "content": "earlier"}]   # the caller's list is not changed
    assert response.content == "ready" and response.source == "cloud_claude" and pr.generation_ok(response)
    assert response.model == "the-policys-model"


def test_the_lane_follows_its_authority_not_a_client(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import prime_router as pr

    router = pr.PrimeRouter()
    router._prime_client = None                 # J-Prime away: the 16 GB Mac
    router._is_memory_emergency = lambda: False
    for allowed, route in ((True, pr.RoutingDecision.CLOUD_CLAUDE), (False, pr.RoutingDecision.DEGRADED)):
        monkeypatch.setattr(pr, "_cloud_lane_allowed", lambda allowed=allowed: allowed)
        assert router._decide_route() == route
        assert router.get_status()["cloud_client"]["available"] is allowed


def test_a_policy_with_no_job_fails_as_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import interactive_brain_router as ibr, prime_router as pr

    monkeypatch.setattr(ibr, "claude_job_for", lambda complexity="light": "")
    with pytest.raises(RuntimeError, match="names no Claude job"):
        pr._cloud_job()


def test_the_model_and_the_job_come_from_one_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import interactive_brain_router as ibr
    from backend.core.voice_brain_lane import job_model

    monkeypatch.delenv("JARVIS_INTERACTIVE_CLAUDE_MODEL", raising=False)
    for complexity in ("trivial", "light", "heavy", "complex", "no-such-complexity"):
        assert ibr.claude_model_for(complexity) == job_model(ibr.claude_job_for(complexity))[1]
    assert ibr.claude_job_for("no-such-complexity") == ibr.claude_job_for("light")


def test_each_complexity_is_answered_by_its_own_policy_job() -> None:
    """Every interactive job the policy declares is the one its complexity
    resolves to -- read from the policy, so a new complexity needs no test."""
    from backend.core import interactive_brain_router as ibr, policy_file

    jobs = [j for j in (policy_file.section("assistant_models").get("jobs") or {})
            if j.startswith(ibr._CLAUDE_JOB_PREFIX)]
    assert len(jobs) > 1
    for job in jobs:
        assert ibr.claude_job_for(job[len(ibr._CLAUDE_JOB_PREFIX):]) == job


# -- the ratchet: who builds a Claude client without holding its calls ---------------

#: Modules that obtain a Claude client from ``anthropic_seam`` and never hold a
#: paid call (``voice_brain_lane.paid_call``). Every billed request they send
#: is refused by the transport guard, as the router's was. This list only
#: shrinks: each entry is either deleted (the 16 GB Mac cleanup) or sent
#: through the seam. Measured 2026-12-16 after prime_router left it.
UNHELD_CLIENT_BUILDERS = frozenset({
    "backend/agi_os/jarvis_integration.py",
    "backend/autonomy/autonomous_agent.py",
    "backend/autonomy/hardware_control.py",
    "backend/chatbots/claude_chatbot.py",
    "backend/chatbots/claude_vision_chatbot.py",
    "backend/context_intelligence/automation/claude_streamer.py",
    "backend/context_intelligence/handlers/predictive_query_handler.py",
    "backend/context_intelligence/managers/ocr_strategy_manager.py",
    "backend/core/proactive_command_detector.py",
    "backend/intelligence/unified_model_serving.py",
    "backend/neural_mesh/agents/predictive_planning_agent.py",
    "backend/neural_mesh/agents/visual_browser_agent.py",
    "backend/system_control/claude_command_interpreter.py",
    "backend/vision/claude_vision_analyzer_main.py",
    "backend/vision/memory_efficient_vision_analyzer.py",
    "backend/vision/omniparser_core.py",
    "backend/vision/optimized_claude_vision.py",
    "backend/vision/screen_capture_fallback.py",
    "backend/voice/jarvis_voice.py",
    "backend/voice/ml_enhanced_voice_system.py",
    "backend/voice/voice_ml_trainer.py",
    "backend/voice_unlock/security/visual_context_integration.py",
})


#: O+V's own client builders. Exempt by the operator's decision (2026-12-18):
#: O+V holds every call it makes through ``metered_claude`` (each one a
#: ``voice_brain_lane.paid_call`` under an ``ouroboros:`` job), in modules
#: other than the one that builds the client, which the per-file check
#: below cannot see.
OV_HELD_ELSEWHERE = frozenset({
    "backend/core/ouroboros/governance/aegis_provider_bridge.py",
    "backend/core/ouroboros/governance/providers.py",
})


def _tracked_python() -> List[str]:
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--", "backend/*.py"],
                         capture_output=True, check=True).stdout.decode()
    return [p for p in out.split("\0") if p]


def _builds_a_client(tree: ast.AST) -> bool:
    """Reaches ``anthropic_seam`` (imported, or one of its builders called)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("anthropic_seam"):
            return True
        if isinstance(node, ast.ImportFrom) and any(a.name == "anthropic_seam" for a in node.names):
            return True
        if isinstance(node, ast.Import) and any(a.name.endswith("anthropic_seam") for a in node.names):
            return True
    return False


def _holds_its_calls(tree: ast.AST) -> bool:
    names = {n.attr if isinstance(n, ast.Attribute) else n.id
             for n in ast.walk(tree) if isinstance(n, (ast.Attribute, ast.Name))}
    return bool(names & {"paid_call", "open_call", "claude_request", "claude_stream", "claude_message"})


def test_no_new_module_builds_a_claude_client_it_does_not_hold() -> None:
    unheld = set()
    for rel in _tracked_python():
        if rel.endswith("anthropic_seam.py") or rel == "backend/core/voice_brain_lane.py":
            continue
        source = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        if "anthropic_seam" not in source:
            continue
        tree = ast.parse(source)
        if _builds_a_client(tree) and not _holds_its_calls(tree):
            unheld.add(rel)
    assert OV_HELD_ELSEWHERE <= unheld, f"O+V exemption names a file that no longer builds a client: {sorted(OV_HELD_ELSEWHERE - unheld)}"
    unheld -= OV_HELD_ELSEWHERE
    assert not unheld - UNHELD_CLIENT_BUILDERS, (
        "a module builds a Claude client without holding its calls: send through voice_brain_lane "
        f"(claude_request / claude_stream): {sorted(unheld - UNHELD_CLIENT_BUILDERS)}")
    assert "backend/core/prime_router.py" not in unheld
    gone = UNHELD_CLIENT_BUILDERS - unheld
    assert not gone, f"left the list (deleted, or now held): remove them from UNHELD_CLIENT_BUILDERS: {sorted(gone)}"
