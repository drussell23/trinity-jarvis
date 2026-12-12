"""The Coding Council is a request to O+V. It executes nothing.

It was an engine of its own: it picked a framework (Aider, MetaGPT,
OpenHands, a Claude or J-Prime writer), wrote into the working tree, kept
"savepoints" by stashing and then DROPPING whatever was uncommitted, took
HTTP and Trinity triggers, booted a dozen loops -- and none of it passed
through the gates the rest of the system's self-modification passes
through. Now a request is handed to O+V's operator seam and everything after
that is O+V's.
"""
from __future__ import annotations

import ast
import asyncio
import json
import subprocess
import threading
from pathlib import Path
from typing import Any, List, Tuple

import pytest

import backend.core.coding_council as council
from backend.core.coding_council import config as council_config
from backend.core.coding_council import integration
from backend.core.ouroboros.governance import chat_repl_backlog_executor as executor
from backend.core.ouroboros.governance import chat_response_style as receipts
from backend.core.ouroboros.governance.intake.sensors import backlog_sensor

REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / "backend" / "core" / "coding_council"


@pytest.fixture
def door(monkeypatch, tmp_path):
    """The door switched on, in an empty repository, with no pipeline in the process."""
    monkeypatch.setenv(council_config.ENABLED_ENV, "true")
    council_config.reset_config()
    monkeypatch.setattr(executor, "_OPERATOR_DISPATCH", None)
    monkeypatch.setattr(integration, "_voice_handler", None)
    yield tmp_path
    council_config.reset_config()


def _backlog(root: Path) -> List[dict]:
    path = root / ".jarvis" / "backlog.json"
    return json.loads(path.read_text()) if path.exists() else []


def _tree(root: Path) -> List[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


# -- the request ---------------------------------------------------------------

def test_with_the_pipeline_in_the_process_the_request_is_dispatched_and_nothing_is_written(door, monkeypatch):
    seen: List[Tuple[str, Any, str]] = []

    def dispatcher(message: str, turn: Any) -> str:
        seen.append((message, turn, threading.current_thread().name))
        return "op-0190-chat"
    monkeypatch.setattr(executor, "_OPERATOR_DISPATCH", dispatcher)

    receipt = asyncio.run(council.request_evolution_async(
        "add a weather command", origin="voice", request_id="voice-1a2b3c4d", project_root=door))

    assert (receipt.state, receipt.reference, receipt.accepted) == ("dispatched", "op-0190-chat", True)
    (message, turn, thread), = seen
    assert message == "add a weather command"
    assert (turn.turn_id, turn.origin) == ("voice-1a2b3c4d", "voice")     # the door it came through travels with it
    assert thread != threading.main_thread().name                          # intake's verdict is awaited off the loop
    assert _tree(door) == []                                               # the council wrote nothing, anywhere


def test_with_no_pipeline_here_the_request_is_filed_for_it_and_said_to_be_filed(door):
    receipt = council.request_evolution("add a weather command", origin="voice",
                                        request_id="voice-1a2b3c4d", project_root=door)
    assert receipt.state == "filed" and receipt.accepted and receipt.reference == "chat:voice-1a2b3c4d"
    entry, = _backlog(door)
    assert entry["description"] == "add a weather command" and entry["status"] == "pending"
    assert entry["source"] in backlog_sensor.OPERATOR_FILED_SOURCES and entry["origin"] == "voice"
    assert _tree(door) == [".jarvis/backlog.json", ".jarvis/backlog.json.lock"]   # the inbox and its lock, no other
    said = receipt.spoken().lower()
    assert "filed" in said and "nothing has been changed" in said


class _Intake:
    def __init__(self, verdict: str = "enqueued") -> None:
        self.verdict, self.envelopes = verdict, []

    async def ingest(self, envelope):
        self.envelopes.append(envelope)
        return self.verdict


def _sensor(root: Path, intake: _Intake) -> backlog_sensor.BacklogSensor:
    return backlog_sensor.BacklogSensor(root / ".jarvis" / "backlog.json", root, intake,
                                        proposals_ledger_path=root / "no-proposals.jsonl")


def test_a_filed_request_is_collected_by_the_pipeline_as_the_operators_goal_once(door, monkeypatch):
    """The hand-off across processes. An operator's goal filed without files
    was skipped by the Backlog sensor (every entry without ``target_files``
    was): "filed, it will be picked up" described something that never
    happened."""
    monkeypatch.setenv("JARVIS_BACKLOG_AUTO_PROPOSED_ENABLED", "false")
    council.request_evolution("add a weather command", origin="voice", request_id="voice-1a2b3c4d", project_root=door)
    intake = _Intake()
    sensor = _sensor(door, intake)

    produced = asyncio.run(sensor._scan_backlog_json())
    envelope, = intake.envelopes
    assert produced == [envelope]
    assert envelope.source == "operator_chat" and envelope.description == "add a weather command"
    assert tuple(envelope.target_files) == () and envelope.urgency == "high" and envelope.confidence == 1.0
    assert envelope.requires_human_ack is False and envelope.causal_id.startswith("op-")
    assert envelope.evidence["task_id"] == "chat:voice-1a2b3c4d" and envelope.evidence["origin"] == "voice"

    assert asyncio.run(sensor._scan_backlog_json()) == [] and len(intake.envelopes) == 1     # once


@pytest.mark.parametrize("verdict, offered_again", [("backpressure", True), ("deduplicated", False),
                                                    ("pending_ack", False)])
def test_a_goal_intake_did_not_take_is_offered_again_and_one_it_holds_is_not(door, monkeypatch, verdict, offered_again):
    monkeypatch.setenv("JARVIS_BACKLOG_AUTO_PROPOSED_ENABLED", "false")
    council.request_evolution("add a weather command", origin="voice", project_root=door)
    intake = _Intake(verdict)
    sensor = _sensor(door, intake)
    asyncio.run(sensor._scan_backlog_json())
    asyncio.run(sensor._scan_backlog_json())
    assert len(intake.envelopes) == (2 if offered_again else 1)


def test_only_an_operators_entry_is_collected_without_files(door, monkeypatch):
    monkeypatch.setenv("JARVIS_BACKLOG_AUTO_PROPOSED_ENABLED", "false")
    path = door / ".jarvis" / "backlog.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([
        {"task_id": "mined-1", "description": "a task a sensor mined", "target_files": [], "status": "pending"},
        {"task_id": "forged", "description": "x", "target_files": [], "status": "pending", "source": "someone_else"},
        {"task_id": "chat:blank", "description": "  ", "target_files": [], "status": "pending", "source": "chat_repl"},
        {"task_id": "chat:files", "description": "with files", "target_files": ["a.py"], "status": "pending",
         "source": "chat_repl"},
    ]))
    intake = _Intake()
    asyncio.run(_sensor(door, intake)._scan_backlog_json())
    envelope, = intake.envelopes                                   # the one with files, by the ordinary path
    assert envelope.source == "backlog" and tuple(envelope.target_files) == ("a.py",)


def test_switched_off_the_door_takes_nothing(door, monkeypatch):
    called: List[str] = []
    monkeypatch.setattr(executor, "_OPERATOR_DISPATCH", lambda message, turn: called.append(message) or "op-x")
    monkeypatch.setenv(council_config.ENABLED_ENV, "false")
    council_config.reset_config()
    receipt = council.request_evolution("add a weather command", origin="voice", project_root=door)
    assert receipt.state == council.DISABLED and not receipt.accepted
    assert called == [] and _tree(door) == []
    assert council.status()["status"] == council.DISABLED and council.status()["executes"] is False


def test_an_empty_request_and_a_broken_seam_are_refused_and_never_raise(door, monkeypatch):
    assert council.request_evolution("   ", origin="voice", project_root=door).state == "refused"

    def broken(*args, **kwargs):
        raise RuntimeError("the seam moved")
    monkeypatch.setattr(executor.BacklogChatActionExecutor, "dispatch_backlog", broken)
    receipt = council.request_evolution("add a weather command", origin="voice", project_root=door)
    assert receipt.state == "refused" and not receipt.accepted and "nothing was changed" in receipt.spoken().lower()


def test_the_door_speaks_the_receipt_grammar_of_its_owner():
    """``chat_response_style`` owns what a receipt means; the door has a
    sentence for each state it can report, and reads them through it."""
    states = {receipts.RECEIPT_DISPATCHED, receipts.RECEIPT_FILED, receipts.RECEIPT_DEDUPLICATED,
              receipts.RECEIPT_REFUSED}
    assert states | {council.DISABLED} == set(council._SPOKEN)
    assert council._ACCEPTED_STATES == states - {receipts.RECEIPT_REFUSED}
    assert receipts.receipt_state("op-0190-chat") == receipts.RECEIPT_DISPATCHED
    assert receipts.receipt_state("chat:voice-1") == receipts.RECEIPT_FILED
    assert receipts.receipt_state(receipts.make_dedup_receipt("abc", 3, 600, True)) == receipts.RECEIPT_DEDUPLICATED
    for nothing_done in ("", "error-append-failed-1", "logged-1"):
        assert receipts.receipt_state(nothing_done) == receipts.RECEIPT_REFUSED
    for state in council._SPOKEN:                                  # no sentence claims a change was made
        said = council.EvolutionReceipt(state, "ref").spoken().lower()
        assert "i changed" not in said and "i've changed" not in said and "done" not in said


# -- the spoken door ------------------------------------------------------------

def _handed(monkeypatch) -> List[str]:
    handed: List[str] = []
    monkeypatch.setattr(executor, "_OPERATOR_DISPATCH", lambda message, turn: handed.append(message) or "op-voice")
    return handed


def test_a_spoken_request_is_verified_then_confirmed_then_handed_over_once(door, monkeypatch):
    handed = _handed(monkeypatch)
    monkeypatch.setattr(council, "repo_root", lambda: door)
    handler = integration.get_voice_evolution_handler()
    say = "update the code to add a weather command"

    assert asyncio.run(handler.process_voice_command("what's the weather")) == {"is_evolution": False, "handled": False}
    unverified = asyncio.run(handler.process_voice_command(say, speaker_verified=False))
    assert unverified["action"] == "require_verification" and handed == []

    asked = asyncio.run(handler.process_voice_command(say, speaker_verified=True))
    assert asked["action"] == "require_confirmation" and handed == []             # asking hands nothing over
    confirmed = asyncio.run(handler.confirm_evolution(asked["confirmation_id"]))
    assert handed == [say] and confirmed["success"] and confirmed["action"] == "dispatched"
    assert confirmed["reference"] == "op-voice"

    again = asyncio.run(handler.confirm_evolution(asked["confirmation_id"]))      # a confirmation is used once
    assert handed == [say] and again["success"] is False and again["action"] == "unknown_confirmation"


@pytest.mark.parametrize("phrase", ["just do it", "without approval", "auto approve"])
def test_no_spoken_phrase_skips_the_confirmation(door, monkeypatch, phrase):
    """"just do it" used to switch the confirmation off and run the engine at once."""
    handed = _handed(monkeypatch)
    answer = asyncio.run(integration.get_voice_evolution_handler().process_voice_command(
        f"update the code {phrase}", speaker_verified=True))
    assert answer["action"] == "require_confirmation" and handed == []


def test_a_request_nobody_confirmed_expires_and_the_waiting_list_is_bounded(door, monkeypatch):
    handed = _handed(monkeypatch)
    handler = integration.get_voice_evolution_handler()
    clock = [1000.0]
    monkeypatch.setattr(integration.time, "monotonic", lambda: clock[0])
    monkeypatch.setenv("JARVIS_EVOLUTION_CONFIRM_TTL_S", "30")
    monkeypatch.setenv("JARVIS_EVOLUTION_CONFIRM_MAX", "2")
    codes = [asyncio.run(handler.process_voice_command(f"update the code, part {i}", speaker_verified=True))
             ["confirmation_id"] for i in range(3)]
    assert list(handler._pending) == codes[1:]                                    # the oldest gave way
    clock[0] += 31
    assert asyncio.run(handler.confirm_evolution(codes[2]))["action"] == "unknown_confirmation" and handed == []


# -- what the package is not ----------------------------------------------------

def _modules() -> List[Path]:
    return sorted(p for p in PACKAGE.rglob("*.py") if "__pycache__" not in p.parts)


def test_the_engine_is_gone():
    present = {str(p.relative_to(PACKAGE)) for p in _modules()}
    for gone in ("orchestrator.py", "startup.py", "trinity_integration.py", "voice_announcer.py", "types.py"):
        assert gone not in present
    for package in ("adapters", "advanced", "async_tools", "edge_cases", "ide", "observability", "safety"):
        assert not list((PACKAGE / package).rglob("*.py")), package      # (a stale __pycache__ may keep the folder)


#: Imports that would make the package an actor again: a way to run a
#: process, to serve HTTP, or to call a model.
_NOT_A_FRONT_DOORS = ("subprocess", "fastapi", "starlette", "anthropic", "openai", "aiohttp", "httpx", "requests",
                      "websockets", "git")


def _imports(path: Path) -> List[str]:
    names: List[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.append(node.module)
    return names


def test_nothing_in_the_package_can_run_a_process_serve_a_route_or_call_a_model():
    offenders = [f"{path.relative_to(REPO)} imports {name}" for path in _modules() for name in _imports(path)
                 if name.split(".")[0] in _NOT_A_FRONT_DOORS]
    assert not offenders, "\n".join(offenders)
    for path in _modules():
        source = path.read_text()
        assert "create_subprocess" not in source and "APIRouter" not in source, path


def test_the_two_doors_reach_o_and_v_only_through_its_operator_seam():
    """The front door and the spoken door import from O+V the executor the
    cockpit's chat uses and its receipt reader -- and, to tell whether ``ov``
    is running, the probe of its attach socket (a bounded connect, a read)."""
    allowed = {"backend.core.ouroboros.governance.chat_repl_backlog_executor",
               "backend.core.ouroboros.governance.chat_response_style",
               "backend.core.ouroboros.battle_test.cockpit_attach",
               "backend.core.ouroboros.cli.thin_client"}
    for path in (PACKAGE / "__init__.py", PACKAGE / "integration.py"):
        reached = {name for name in _imports(path) if "ouroboros" in name}
        assert reached <= allowed, (path.name, reached - allowed)
        source = path.read_text()
        for writing in ("write_text(", "write_bytes(", "open(", "os.remove", "unlink(", "rmtree"):
            assert writing not in source, (path.name, writing)


def test_the_backend_boots_no_council_and_mounts_none_of_its_routes():
    main = (REPO / "backend" / "main.py").read_text()
    for gone in ("coding_council.startup", "create_coding_council_router", "register_coding_council_routes",
                 "initialize_coding_council_startup", "coding_council_init", "get_coding_council_health"):
        assert gone not in main, gone
    handlers = (REPO / "backend" / "system" / "trinity_handlers.py").read_text()
    assert "register_evolution_handlers" not in handlers and '"evolve_code":' not in handlers
    voice_api = (REPO / "backend" / "api" / "jarvis_voice_api.py").read_text()
    assert "/voice/coding-council/" not in voice_api


def test_no_first_party_code_imports_what_the_council_no_longer_has():
    tracked = subprocess.run(["git", "ls-files", "-z", "--", "*.py"], cwd=REPO, capture_output=True,
                             check=True).stdout.decode().split("\0")
    dangling: List[str] = []
    for relative in filter(None, tracked):
        path = REPO / relative
        if relative.startswith("archive/") or not path.exists():
            continue
        source = path.read_text(errors="replace")
        if "coding_council" not in source:
            continue
        try:
            names = _imports(path)
        except SyntaxError:
            continue
        for name in names:
            module = name if name.startswith("backend.") else f"backend.{name}"
            if not module.startswith("backend.core.coding_council"):
                continue
            target = REPO / module.replace(".", "/")
            if not (target.with_suffix(".py").exists() or (target / "__init__.py").exists()):
                dangling.append(f"{relative}: {name}")
    assert not dangling, "\n".join(dangling)
