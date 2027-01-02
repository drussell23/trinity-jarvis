"""O+V's engine runs in one place: the ``ov`` process.

Until 2026-12-29 the kernel, service mode and headless mode could each build a
second one (``OuroborosDaemon`` with every dependency ``None``), the kernel
started a ``GovernanceStack`` on every boot that nothing read, and HUD mode
started a third engine without asking who owned it. Each route is driven here
in a process of its own where the removed modules cannot be imported.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

REPO = Path(__file__).resolve().parents[2]
_O = "backend.core.ouroboros."
#: The old in-kernel engine and what only it used (operator sign-off 2026-12-29).
REMOVED = tuple(
    ["backend.api.ouroboros_actor"]
    + [_O + m for m in (
        "daemon", "daemon_config", "rem_sleep", "rem_epoch", "spinal_cord", "vital_scan",
        "finding_ranker", "exploration_envelope_factory", "cancellation_token")]
    + [_O + "architect." + m for m in (
        "acceptance_runner", "design_prompt", "plan", "plan_decomposer", "plan_store",
        "plan_validator", "reasoning_agent", "saga", "saga_orchestrator")]
    + [_O + "roadmap." + m for m in (
        "hypothesis_cache", "sensor", "synthesis_engine", "synthesis_prompt", "tier0_hints")]
    # Add-ons only the kernel's own engine started.
    + [_O + "governance." + m for m in (
        "autonomy.iteration_service", "autonomy.iteration_planner", "autonomy.iteration_budget",
        "autonomy.iteration_types", "autonomy.preflight", "autonomy.path_utils", "boot_handshake",
        "mcp_http_transport", "mcp_server", "contracts.inventory_handshake_contract")]
    + ["backend.core.topology." + m for m in (
        "proactive_drive_service", "exploration_strategy", "telemetry_schemas")]
    + ["backend.voice.jarvis_voice_bridge", "backend.voice.conversation_manager"])
#: Building one of these is starting an engine.
ENGINE = {"OuroborosDaemon", "GovernedLoopService", "IntakeLayerService", "AutonomyIterationService",
          "ProactiveDriveService"}

_REFUSE = """
import asyncio, sys
REMOVED = frozenset(%r)
class _Refused:
    def find_spec(self, name, path=None, target=None):
        if name in REMOVED:
            raise AssertionError("asked for the removed " + name)
sys.meta_path.insert(0, _Refused())
""" % (REMOVED,)

#: Kernel classes nothing reached, not even with every switch on (operator sign-off 2027-01-01).
#: Modules elsewhere have classes of some of these names; those are their own and stay.
UNREACHED = frozenset({
    "TrainingOrchestrator", "TrinityHealthMonitor", "AGIOrchestrator", "OuroborosEngine", "TrinityIPCHub",
    "CrossRepoExperienceForwarder", "TrinityOrchestrationEngine"})

#: The kernel module, noting who asks it for one of them, however the name was made.
_WATCH = """
import types
import unified_supervisor as us
ASKED = []
class _Watched(types.ModuleType):
    def __getattr__(self, name):
        if name in %r:
            ASKED.append(name)
        raise AttributeError(name)
us.__class__ = _Watched
""" % (sorted(UNREACHED),)


def _drive(body: str, tmp_path: Path, **env: str) -> str:
    """*body* in a fresh process that cannot import a removed module."""
    clean = {k: v for k, v in os.environ.items() if k not in ("JARVIS_GOVERNANCE_OWNER", "JARVIS_MODE")}
    clean.update(PYTHONPATH=str(REPO), HOME=str(tmp_path), JARVIS_HOME=str(tmp_path / "jarvis"),
                 PYTHONDONTWRITEBYTECODE="1", **env)
    done = subprocess.run([sys.executable, "-B", "-c", _REFUSE + body], cwd=str(tmp_path), env=clean,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-4000:]
    return done.stdout


def _parsed(relative: str) -> ast.Module:
    return ast.parse((REPO / relative).read_text(encoding="utf-8", errors="replace"))


def _imports(tree: ast.Module) -> List[str]:
    names: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names += [node.module] + [f"{node.module}.{a.name}" for a in node.names]
    return names


@pytest.mark.parametrize("relative", [
    "unified_supervisor.py", "backend/main.py", "backend/api/converged_headless.py",
    "backend/api/service_surface.py", "backend/core/ov_sibling.py"])
def test_no_entry_point_names_a_removed_module(relative: str) -> None:
    assert sorted(set(_imports(_parsed(relative))) & set(REMOVED)) == []


@pytest.mark.parametrize("relative", ["unified_supervisor.py", "backend/api/converged_headless.py"])
def test_the_kernel_and_headless_mode_build_no_engine(relative: str) -> None:
    built = {getattr(n.func, "id", getattr(n.func, "attr", "")) for n in ast.walk(_parsed(relative))
             if isinstance(n, ast.Call)}
    assert built & ENGINE == set()


def test_the_kernel_holds_no_engine_object() -> None:
    """A read left behind of something nothing sets any more."""
    gone = {"_governance_stack", "_governed_loop", "_intake_layer", "_iteration_service", "_proactive_drive",
            "_ouroboros_daemon", "_governance_mode", "_governance_init_reason", "_owns_governance_loop",
            "_ensure_governance_pipeline"}
    tree = _parsed("unified_supervisor.py")
    held = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    held |= {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert held & gone == set()


def test_the_kernel_loads_without_the_removed_modules(tmp_path: Path) -> None:
    out = _drive("import unified_supervisor as us\nprint(us.JarvisSystemKernel.__name__)", tmp_path)
    assert "JarvisSystemKernel" in out


_HYDRATE = """
from backend.api import converged_headless as ch
subsystems = ch.default_subsystems()
print("SUBSYSTEMS", [s.name for s in subsystems])
"""


def test_headless_mode_hydrates_the_bridge_and_no_engine(tmp_path: Path) -> None:
    out = _drive(_HYDRATE + """
async def go():
    for s in subsystems:
        await s.loader()
asyncio.run(go())
print("HYDRATED")
""", tmp_path)
    assert "SUBSYSTEMS ['governance_bridge']" in out and "HYDRATED" in out


def test_service_mode_mounts_its_surface_without_an_engine(tmp_path: Path) -> None:
    out = _drive("""
from fastapi import FastAPI
from backend.api.service_surface import mount_service_surface
print("MOUNTED", asyncio.run(mount_service_surface(FastAPI())))
""", tmp_path, JARVIS_SERVICE_MODE="1")
    assert "MOUNTED True" in out


_HUD = """
from pathlib import Path
from backend.core.ouroboros.governance.hud_governance_boot import start_hud_governance
ctx = asyncio.run(start_hud_governance(Path(".")))
print("ACTIVE", ctx.is_active, "STACK", ctx.stack is not None)
print("LOADED", "backend.core.ouroboros.governance.governed_loop_service" in sys.modules)
"""


def test_hud_mode_leaves_the_engine_to_its_owner(tmp_path: Path) -> None:
    out = _drive(_HUD, tmp_path, JARVIS_MODE="hud")
    assert "ACTIVE False STACK False" in out and "LOADED False" in out


def test_the_removed_files_are_gone() -> None:
    assert [m for m in REMOVED if (REPO / (m.replace(".", "/") + ".py")).exists()] == []


def test_the_kernel_neither_defines_nor_names_an_unreached_class() -> None:
    """By name, by attribute or in a string that is only the name (a factory's table)."""
    tree = _parsed("unified_supervisor.py")
    found = {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
    found |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    found |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    found |= {n.value.rpartition(".")[2] for n in ast.walk(tree)
              if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert found & UNREACHED == set()


def _asked_of_the_kernel(tree: ast.Module) -> set:
    """Names a file imports from the kernel module, or spells as a path into it."""
    asked = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
             and (n.module or "").endswith("unified_supervisor") for a in n.names}
    asked |= {n.value.rpartition(".")[2] for n in ast.walk(tree) if isinstance(n, ast.Constant)
              and isinstance(n.value, str) and "unified_supervisor" in n.value.rpartition(".")[0]}
    kernel = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.Import)
              for a in n.names if a.name.endswith("unified_supervisor")}
    return asked | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                    and isinstance(n.value, ast.Name) and n.value.id in kernel}


@pytest.mark.parametrize("line", [
    "from unified_supervisor import OuroborosEngine", "import unified_supervisor as us\nus.OuroborosEngine()",
    "load('unified_supervisor.OuroborosEngine')"])
def test_the_search_sees_each_way_of_asking(line: str) -> None:
    assert _asked_of_the_kernel(ast.parse(line)) & UNREACHED == {"OuroborosEngine"}


def test_no_file_asks_the_kernel_for_an_unreached_class() -> None:
    files = subprocess.run(["git", "grep", "-l", "-F", "unified_supervisor", "--", "*.py"], cwd=str(REPO),
                           capture_output=True, text=True, timeout=60).stdout.split("\n")
    assert "tests/core/test_no_engine_outside_ov.py" in files
    assert {f: hit for f in files if f and (hit := _asked_of_the_kernel(_parsed(f)) & UNREACHED)} == {}


@pytest.mark.parametrize("body,mode", [
    ("us.JarvisSystemKernel", {}),
    ("from backend.api import converged_headless as ch\n"
     "async def go():\n    for s in ch.default_subsystems():\n        await s.loader()\nasyncio.run(go())", {}),
    ("from fastapi import FastAPI\nfrom backend.api.service_surface import mount_service_surface\n"
     "assert asyncio.run(mount_service_surface(FastAPI()))", {"JARVIS_SERVICE_MODE": "1"})],
    ids=["kernel", "headless", "web"])
def test_no_start_up_path_asks_for_an_unreached_class(body: str, mode: dict, tmp_path: Path) -> None:
    out = _drive(_WATCH + body + "\nprint('ASKED', ASKED)\n"
                 "getattr(us, 'Ouroboros' + 'Engine', None)\nprint('SEES', ASKED)", tmp_path, **mode)
    assert "ASKED []" in out and "SEES ['OuroborosEngine']" in out


def test_ov_itself_loads_without_them(tmp_path: Path) -> None:
    out = _drive("""
import backend.core.ouroboros.battle_test.harness
import backend.core.ouroboros.governance.governed_loop_service as gls
import backend.core.ouroboros.governance.intake.intake_layer_service
print("OV", gls.GovernedLoopService.__name__)
""", tmp_path)
    assert "OV GovernedLoopService" in out


_TURN = """
from backend.audio.conversation_pipeline import ConversationPipeline, ConversationSession
class Commands:
    async def process_command(self, text, **_):
        return {"success": True, "response": "Opened " + text.split()[-1]}
class Voice:
    said = []
    async def speak(self, text, **_):
        self.said.append(text)
class Intent:
    def predict_intent(self, _text):
        return {"intent": "system_command", "confidence": 0.95, "source": "test"}
async def turn(text):
    line = ConversationPipeline(command_processor=Commands(), tts_engine=Voice(), intent_classifier=Intent())
    line._session = ConversationSession()
    line._session.add_turn("user", text)
    decision = await line._classify_turn_intent(text)
    print("ROUTE", decision["route"], await line._execute_command_turn(text, intent_decision=decision))
    print("SAID", Voice.said, line._session.turns[-1].role)
asyncio.run(turn("open safari"))
"""


def test_a_voice_turn_is_heard_acted_on_and_answered_without_them(tmp_path: Path) -> None:
    # The speaker queue is not under test, and its conductor can outlive a cancel.
    out = _drive(_TURN, tmp_path, JARVIS_TTS_SCHEDULER_ENABLED="false")
    assert "ROUTE execute True" in out
    assert "SAID ['Opened safari'] assistant" in out


def test_the_consciousness_alone_starts_a_stack_and_keeps_it_to_stop(monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace

    import unified_supervisor as us
    from backend.core.ouroboros.governance import integration
    seen = []

    async def start():
        seen.append("started")
    stack = SimpleNamespace(start=start)

    async def create(config, **given):
        seen.append((config, given))
        return stack
    config = SimpleNamespace(startup_timeout_s=1.0)
    monkeypatch.setattr(integration, "create_governance_stack", create)
    monkeypatch.setattr(integration.GovernanceConfig, "from_env_and_args", lambda args: config)
    kernel = object.__new__(us.JarvisSystemKernel)
    kernel._cross_repo_event_bus = "bus"
    assert asyncio.run(kernel._start_consciousness_stack()) is stack
    assert seen == [(config, {"event_bus": "bus"}), "started"]
    assert kernel._consciousness_stack is stack


def test_only_the_consciousness_asks_for_a_stack() -> None:
    """One caller, under its own switch, and one stop."""
    text = (REPO / "unified_supervisor.py").read_text(encoding="utf-8", errors="replace")
    assert text.count("self._start_consciousness_stack()") == 1
    zone = text[text.index("# ---- Zone 6.11: Trinity Consciousness ----"):]
    assert zone.index('"JARVIS_CONSCIOUSNESS_ENABLED"') < zone.index("self._start_consciousness_stack()")
    assert text.count("self._consciousness_stack.stop()") == 1
    assert text.index("self._consciousness.stop()") < text.index("self._consciousness_stack.stop()")


def test_the_consciousness_keeps_its_voice(monkeypatch) -> None:
    """Its briefing was spoken with a name the engine's zones had imported:
    with them gone it would have started silent."""
    import unified_supervisor as us
    from backend.core.supervisor.unified_voice_orchestrator import safe_say
    assert us.JarvisSystemKernel._consciousness_voice() is safe_say
    monkeypatch.setitem(sys.modules, "backend.core.supervisor.unified_voice_orchestrator", None)
    assert us.JarvisSystemKernel._consciousness_voice() is None
    given = [k.value for n in ast.walk(_parsed("unified_supervisor.py")) if isinstance(n, ast.Call)
             and getattr(n.func, "id", "") == "TrinityConsciousness" for k in n.keywords if k.arg == "say_fn"]
    assert [ast.unparse(v) for v in given] == ["self._consciousness_voice()"]
