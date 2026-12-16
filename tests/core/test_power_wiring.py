"""Where JARVIS takes its power leases, and where their state is shown.

backend/core/power_kernel (the kernel's microphone, voice turns, O+V beside
it, the HUD), the enrollment desk, Ghost Hands, O+V's operations and service,
the terminal footer, the O+V cockpit header and the voice tool. Each test
runs against a registry that asks no real assertion of macOS and writes only
under the test's own folder.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import power_kernel as pk
from backend.core import power_leases as pl
from backend.core import power_source as ps
from backend.core import policy_file
# Imported before the state-folder guard below: importing them reads the
# state folders' locations (never writes there).
from backend.core.supervisor import elite_dashboard as ed
from backend.core.supervisor import unified_voice_orchestrator as uvo

ROOT = Path(__file__).resolve().parents[2]


class Events:
    def __init__(self, on_change, *, read, stop_wait_s):
        self.on_change = on_change

    def start(self):
        return True

    def stop(self):
        pass


@pytest.fixture
def registry(tmp_path, monkeypatch):
    """The process's registry, replaced by one that asks nothing of macOS."""
    from backend.core import state_dirs

    def refused():
        raise AssertionError("a test asked for the real state folders")
    monkeypatch.setattr(state_dirs, "get", refused)
    power = {"now": ps.PowerReading(ps.AC, None, None, False, ps.NOMINAL)}
    reg = pl.Registry(assertions=pl.Assertions(real=False), read_power=lambda: power["now"], events=Events,
                      ledger=tmp_path / "ledger.jsonl", states=tmp_path / "states",
                      trace=type("T", (), {"start": staticmethod(lambda *a, **k: None),
                                           "finish": staticmethod(lambda *a, **k: None)})())
    reg.power = power
    monkeypatch.setattr(pl, "_REGISTRY", [reg])
    yield reg


async def settle(reg):
    for _ in range(5):
        await asyncio.sleep(0)
        await reg.settled()


# -- the kernel ----------------------------------------------------------------------------------------------------------

class Sibling:
    def __init__(self):
        self.told: List[str] = []
        self.kinds: List[str] = []

    async def on_power(self, spared, kind=""):
        self.told.append(spared)
        self.kinds.append(kind)


def test_the_kernel_starts_the_registry_and_the_microphone_keeps_the_mac_awake_on_mains(registry, monkeypatch):
    from backend.core import ov_sibling
    sibling = Sibling()
    monkeypatch.setattr(ov_sibling, "get", lambda: sibling)

    async def run():
        got = await pk.begin(owns_microphone=lambda: True)
        await settle(registry)
        held = registry.state()
        await pk.end()
        return got, held, registry.state()
    got, held, after = asyncio.run(run())
    assert got is registry and held.system_awake and held.holders == ("the microphone is listening (jarvis-audiod)",)
    assert not registry.assertions.held() and set(sibling.told) == {""}          # never spared


def test_without_the_microphone_nothing_is_held_and_unplugging_lets_go(registry, monkeypatch):
    from backend.core import ov_sibling
    sibling = Sibling()
    monkeypatch.setattr(ov_sibling, "get", lambda: sibling)

    async def run():
        await pk.begin(owns_microphone=lambda: False)
        await settle(registry)
        state = registry.state()
        await pk.end()
        return state
    assert asyncio.run(run()).system_awake is False


def test_a_voice_turn_is_one_lease_from_hearing_to_idle(registry):
    from backend.core import voice_activity

    async def run():
        await registry.start()
        turns = pk.VoiceTurns(registry, asyncio.get_running_loop())
        turns.apply(voice_activity.HEARING)
        first = turns._lease
        turns.apply(voice_activity.THINKING)
        turns.apply(voice_activity.SPEAKING)
        same = turns._lease is first
        await settle(registry)
        during = registry.state()
        turns.apply(voice_activity.IDLE)
        await settle(registry)
        return first, same, during, registry.state()
    first, same, during, after = asyncio.run(run())
    assert same and first.holder == "active_turn" and first.scope == "speaking"
    assert during.holders == ("a reply is under way (speaking)",) and first.ended == "released"
    assert not after.system_awake


def test_a_turn_noted_from_another_thread_reaches_the_registry_on_its_loop(registry):
    import threading
    from backend.core import voice_activity

    async def run():
        await registry.start()
        turns = pk.VoiceTurns(registry, asyncio.get_running_loop())
        thread = threading.Thread(target=turns.changed, args=(voice_activity.HEARING,))
        thread.start()
        thread.join()
        for _ in range(20):
            await asyncio.sleep(0)
        await settle(registry)
        return turns._lease
    assert asyncio.run(run()).holder == "active_turn"


def test_a_safety_yield_is_spoken_through_the_one_speech_function(registry, monkeypatch):
    from backend.core import ov_sibling
    said: List[tuple] = []

    async def safe_say(text, **kw):
        said.append((text, kw))
        return True
    monkeypatch.setattr(uvo, "safe_say", safe_say)
    sibling = Sibling()
    monkeypatch.setattr(ov_sibling, "get", lambda: sibling)

    async def run():
        await pk.begin(owns_microphone=lambda: True)
        await settle(registry)
        registry._on_reading(ps.PowerReading(ps.AC, None, None, True, ps.NOMINAL))
        await settle(registry)
        for _ in range(5):
            await asyncio.sleep(0)
        await pk.end()
    asyncio.run(run())
    assert said == [("Low Power Mode is on, so I've stopped keeping the Mac awake.",
                     {"wait": False, "source": "power_lease"})]
    assert sibling.told[-1] == "Low Power Mode is on" and set(sibling.told[:-1]) == {""}
    assert sibling.kinds[-1] == "low_power_mode" and set(sibling.kinds[:-1]) == {""}    # which: the policy answers it


def test_the_hud_payload_carries_every_key_the_swift_power_event_decodes(registry):
    swift = (ROOT / "JARVIS-Apple/JARVISKit/Sources/JARVISKit/Networking/APITypes.swift").read_text()
    body = swift[swift.index("public struct PowerEvent"):]
    body = body[:body.index("\n}\n")]
    keys = body[body.index("enum CodingKeys"):]
    names = set(re.findall(r"case (\w+(?:, \w+)*)$", keys, re.M))
    plain = {n.strip() for line in names for n in line.split(",") if "=" not in n}
    mapped = set(re.findall(r'= "(\w+)"', keys))

    async def run():
        await registry.start()
        return pk.payload(registry.state())
    sent = asyncio.run(run())
    assert sent["type"] == "power" and (plain | mapped) <= set(sent), (plain | mapped) - set(sent)


def test_a_face_that_connects_is_told_the_power_state_at_once(registry):
    assert pk.cold_frames() == []                                          # nothing decided yet: nothing said

    async def run():
        await registry.start()
        return pk.cold_frames()
    frame, = asyncio.run(run())
    assert frame.startswith("event:power\ndata:") and frame.endswith("\n\n")
    assert json.loads(frame.split("data:", 1)[1])["badge"] == "AC · Sleep allowed"


def test_each_change_is_broadcast_to_the_faces(registry, monkeypatch):
    from backend.core import event_stream, ov_sibling
    sent: List[tuple] = []

    class Stream:
        async def broadcast_event(self, channel, payload):
            sent.append((channel, payload))
            return 1
    monkeypatch.setattr(event_stream, "get_event_stream_if_initialized", lambda: Stream())
    monkeypatch.setattr(ov_sibling, "get", lambda: Sibling())

    async def run():
        await pk.begin(owns_microphone=lambda: True)
        await settle(registry)
        for _ in range(5):
            await asyncio.sleep(0)
        await pk.end()
    asyncio.run(run())
    assert sent and all(channel == "governance" and p["type"] == "power" for channel, p in sent)
    assert sent[-1][1]["badge"] == "AC · Awake (the microphone is listening (jarvis-audiod))"


# -- the enrollment desk --------------------------------------------------------------------------------------------------

def test_an_enrollment_in_progress_holds_a_lease_and_every_way_out_lets_go(registry):
    from backend.voice import voiceprint_enrollment as ve

    async def run():
        await registry.start()
        sessions = ve._HeldSessions()
        sessions["a"] = object()
        sessions["b"] = object()
        await settle(registry)
        both = registry.state().holders
        sessions["a"] = object()                                           # replaced: one lease, not two
        await settle(registry)
        replaced = len(registry._leases)
        sessions.pop("a", None)
        del sessions["b"]
        await settle(registry)
        none = registry.state().holders
        sessions["c"] = object()
        sessions.clear()
        sessions.pop("missing", None)
        await settle(registry)
        return both, replaced, none, registry.state().holders, len(registry._leases)
    both, replaced, none, cleared, left = asyncio.run(run())
    assert both == ("your voice is being enrolled",) * 2 and replaced == 2
    assert none == () and cleared == () and left == 0


def test_the_desk_keeps_its_sessions_in_the_held_dict():
    from backend.voice import voiceprint_enrollment as ve
    assert isinstance(ve.VoiceEnrollmentDesk()._sessions, ve._HeldSessions)


# -- Ghost Hands ---------------------------------------------------------------------------------------------------------

def test_the_hands_hold_a_lease_for_the_whole_run_and_let_go_however_it_ends(registry, monkeypatch):
    from backend.core import app_hands
    seen: List[Any] = []

    async def alone(app, goal, *args, **kwargs):
        await settle(registry)
        seen.append(registry.state().holders)
        raise RuntimeError("the step failed")
    monkeypatch.setattr(app_hands, "_operate_alone", alone)

    async def run():
        await registry.start()
        with pytest.raises(RuntimeError):
            await app_hands.operate("TextEdit", "type hello")
        await settle(registry)
        return registry.state()
    after = asyncio.run(run())
    assert seen == [("a task on the screen is running (TextEdit)",)] and not after.system_awake


# -- O+V ------------------------------------------------------------------------------------------------------------------

def _function(path: str, name: str) -> str:
    source = (ROOT / path).read_text()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(source, node) or ""
    raise AssertionError(f"{name} not in {path}")


def test_each_o_v_operation_runs_inside_its_lease():
    run = _function("backend/core/ouroboros/governance/orchestrator.py", "run")
    hold = run.index('_power_leases.get(role="ov").hold("ov_worktree_op", str(ctx.op_id))')
    assert hold < run.index("_phase8_terminal_ctx = await self._run_pipeline(ctx)")


def test_o_v_no_longer_holds_caffeinate_for_its_whole_life():
    service = (ROOT / "backend/core/ouroboros/governance/governed_loop_service.py").read_text()
    assert "caffeinate" not in service.replace("`caffeinate -w <pid>`", "") and "assert_power_lock" not in service
    assert not (ROOT / "backend/core/ouroboros/governance/power_supervisor.py").exists()
    build = _function("backend/core/ouroboros/governance/governed_loop_service.py", "_build_components")
    assert build.index('self._power_resident = _power.acquire("ov_resident")') < build.index("run_boot_preflight(")
    stop = _function("backend/core/ouroboros/governance/governed_loop_service.py", "stop")
    assert "_power_leases.get().release(_resident)" in stop and "if getattr(self, \"_power_registry_owned\", False):" in stop


def test_o_v_s_resident_lease_is_idle_and_counts_on_mains_only():
    holders = pl.checked(policy_file.section("power_management"))["leases"]["holders"]
    assert holders["ov_resident"] == {"kind": pl.IDLE, "ttl_s": None, "display": False, "said": "O+V is running"}


# -- the kernel's hooks ----------------------------------------------------------------------------------------------------

def test_the_kernel_starts_the_registry_after_the_microphone_is_decided_and_stops_it_at_shutdown():
    source = (ROOT / "unified_supervisor.py").read_text()
    boot = source.index("self._audio_daemon = await _audiod_boot()")
    begin = source.index("await self._start_state_faces()")
    assert boot < begin < source.index("_audio_probe_boot()")
    faces = source[source.index("async def _start_state_faces"):source.index("async def _startup_impl")]
    assert "await _power_kernel.begin(owns_microphone=" in faces and "_sight_indicator.start(hud=True)" in faces
    stop = source.index("await _audiod_stop()")
    assert stop < source.index("await _power_kernel.end()") < source.index("await _hud_face_stop()")


def test_a_connecting_face_is_given_the_power_frames():
    frames = (ROOT / "backend/api/unified_websocket.py").read_text()
    start = frames.index("def _bus_lifecycle_frames")
    replay = frames[start:frames.index("return StreamingResponse", start)]
    faces = replay[replay.index("for face in ("):]
    for face in ("backend.api.readiness_face", "backend.core.power_kernel", "backend.core.sight_indicator"):
        assert f'"{face}"' in faces.splitlines()[0], face
    assert "frames.extend(importlib.import_module(face).cold_frames())" in faces


# -- what shows it ---------------------------------------------------------------------------------------------------------

def test_the_terminal_footer_shows_the_badge_coloured_by_what_it_means(registry):
    assert ed._power_markup() == ""

    async def run():
        await registry.start()
        quiet = ed._power_markup()
        lease = registry.acquire("active_turn")
        await settle(registry)
        awake = ed._power_markup()
        registry.release(lease)
        registry._on_reading(ps.PowerReading(ps.BATTERY, 10, False, False, ps.NOMINAL))
        await settle(registry)
        return quiet, awake, ed._power_markup()
    quiet, awake, yielded = asyncio.run(run())
    assert quiet == "[dim]AC · Sleep allowed[/]"
    assert awake == "[yellow]AC · Awake (a reply is under way)[/]"
    assert yielded == "[bold red]Battery 10% · Yielded: the battery is at 10%[/]"


def test_the_cockpit_header_shows_each_live_process_s_badge(registry, monkeypatch):
    from backend.core.ouroboros.battle_test import cockpit_truth
    from backend.core.ouroboros.ui import truth_header
    live = [{"role": "kernel", "badge": "AC · Awake (the microphone is listening)"},
            {"role": "ov", "badge": "AC · Awake (O+V is working on code (op-1))"}]
    monkeypatch.setattr(pl, "live_states", lambda where=None: live)
    truth = cockpit_truth._power()
    assert truth_header._power(truth) == ("AC · Awake (the microphone is listening) | "
                                          "OV: AC · Awake (O+V is working on code (op-1))")
    assert ("power", truth_header._power(truth)) in truth_header.fields(truth)
    monkeypatch.setattr(pl, "live_states", lambda where=None: [])
    assert cockpit_truth._power() == {} and truth_header._power({}) == ""
    assert truth_header._power({"power": "nonsense"}) == ""


def test_the_cockpit_watches_both_state_files(monkeypatch, tmp_path):
    from backend.core.ouroboros.battle_test import cockpit_truth
    monkeypatch.setattr(pl, "states_dir", lambda: tmp_path / "power")
    watched = cockpit_truth.watched()
    assert tmp_path / "power" / "kernel.json" in watched and tmp_path / "power" / "ov.json" in watched


def test_live_states_are_only_those_whose_process_is_there(tmp_path):
    where = tmp_path / "power"
    where.mkdir()
    (where / "kernel.json").write_text(json.dumps({"role": "kernel", "pid": os.getpid(), "badge": "x"}))
    (where / "ov.json").write_text(json.dumps({"role": "ov", "pid": 2 ** 22 + 4321, "badge": "y"}))
    (where / "broken.json").write_text("{")
    (where / "zero.json").write_text(json.dumps({"role": "z", "pid": 0}))
    assert [s["role"] for s in pl.live_states(where)] == ["kernel"]
    assert pl.live_states(tmp_path / "absent") == []


def test_the_voice_tool_answers_from_the_live_state(registry):
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    from backend.core.action_contract import declared_actions
    assert declared_actions(RuntimeTaskOrchestrator)["power_status"].reflex is True

    async def run():
        before = await RuntimeTaskOrchestrator._dispatch_to_power_status(None, "are you keeping my mac awake", {})
        await registry.start()
        lease = registry.acquire("ghost_hands", "Mail")
        await settle(registry)
        during = await RuntimeTaskOrchestrator._dispatch_to_power_status(None, "", {})
        registry.release(lease)
        return before, during
    before, during = asyncio.run(run())
    assert before == {"success": True, "awake": False,
                      "result": "No. JARVIS's power control has not started, so I'm not keeping the Mac awake."}
    assert during["awake"] is True and during["holders"] == ["a task on the screen is running (Mail)"]
    assert during["result"].startswith("Yes, since ") and during["power"] == "on mains power"


def test_a_pid_of_zero_or_below_is_never_signalled(tmp_path, monkeypatch):
    """kill(0) is this process group and kill(-1) every process: neither is
    the process a state file names, whatever the signal call answers."""
    where = tmp_path / "power"
    where.mkdir()
    for role, pid in (("zero", 0), ("all", -1), ("none", None)):
        (where / f"{role}.json").write_text(json.dumps({"role": role, "pid": pid}))
    signalled: List[int] = []
    monkeypatch.setattr(pl.os, "kill", lambda pid, sig: signalled.append(pid))
    assert pl.live_states(where) == [] and signalled == []
