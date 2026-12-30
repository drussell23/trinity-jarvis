"""The O+V header is said only from what the running organism reports of itself.

The old banner printed ``[Sentinel] ARMED`` from the environment of the
process that drew it -- the ``ov`` client, not the organism. These tests pin
the replacement end to end: the organism's own reading (``cockpit_truth``),
its way to the cockpit (the hydration frame and ``truth`` frames over a real
socket), and the one renderer (``ui.truth_header``).
"""
from __future__ import annotations

import asyncio
import io
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import owned_process
from backend.core.ouroboros.battle_test import cockpit_truth as ct
from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachBridge, CockpitAttachClient
from backend.core.ouroboros.ui import truth_header as th

ARMED = {"JARVIS_SENTINEL_MODE_ENABLED": "true", "JARVIS_GOAL_DISCOVERY_ENABLED": "1"}


# -- the renderer: only what was reported --------------------------------------------------------------

@pytest.mark.parametrize("truth, said", [
    ({}, ""),
    (None, ""),
    ("armed", ""),
    ({"mode": "observe"}, "mode OBSERVE"),
    ({"mode": "act", "sentinel_armed": True}, "mode ACT / ARMED"),
    ({"mode": "observe", "sentinel_armed": False}, "mode OBSERVE / sentinel dormant"),
    ({"mode": "propose", "mode_capped": "act is capped"}, "mode PROPOSE (act is capped)"),
    ({"mode": "propose", "mode_capped": "act is capped", "sentinel_armed": True},
     "mode PROPOSE (act is capped) / ARMED"),
    ({"mode_capped": "act is capped"}, ""),                              # a cap of no reported mode: not drawn
    ({"sentinel_armed": True}, "mode ARMED"),
    ({"sentinel_armed": False}, "mode sentinel dormant"),
    ({"sentinel_armed": "yes"}, ""),                                     # not a reported boolean: not drawn
    ({"managed_by": "jarvis"}, "organism started by JARVIS (ends when JARVIS ends)"),
    ({"managed_by": "standalone"}, "organism standalone (goes on when this window closes)"),
    ({"managed_by": "someone"}, ""),
    ({"landings": {"policy": "held", "why": "while JARVIS runs", "ready": 2}},
     "landings HELD (while JARVIS runs), 2 ready"),
    ({"landings": {"policy": "held"}}, "landings HELD"),
    ({"landings": {"policy": "held", "ready": 0}}, "landings HELD, 0 ready"),
    ({"landings": {"policy": "held", "ready": True}}, "landings HELD"),  # a flag is not a count
    ({"landings": {"policy": "direct", "ready": 1}}, "landings applied to the local branch, 1 ready"),
    ({"landings": {"ready": 3}}, ""),
    ({"landings": "held"}, ""),
    ({"quarantined": 0}, "quarantined 0"),
    ({"quarantined": 7}, "quarantined 7"),
    ({"quarantined": 12, "quarantine_storm": True}, "quarantined 12 (STORM: landings paused)"),
    ({"quarantined": 12, "quarantine_storm": "yes"}, "quarantined 12"),
    ({"quarantined": True}, ""),
    ({"quarantined": -1}, ""),
    ({"quarantine_storm": True}, ""),
])
def test_the_header_says_what_was_reported_and_nothing_else(truth, said):
    assert th.line(truth) == said


def test_the_fields_come_in_reading_order_with_the_separator_asked():
    truth = {"landings": {"policy": "held"}, "managed_by": "jarvis", "mode": "propose", "sentinel_armed": False}
    assert [label for label, _ in th.fields(truth)] == ["mode", "organism", "landings"]
    assert [label for label, _ in th.fields({**truth, "quarantined": 2})][-1] == "quarantined"
    assert th.line(truth, separator=" | ") == ("mode PROPOSE / sentinel dormant | organism started by JARVIS "
                                               "(ends when JARVIS ends) | landings HELD")


# -- the organism's own reading -------------------------------------------------------------------------

@pytest.fixture
def quiet(monkeypatch, tmp_path):
    """No kernel, no landings: each reading is the one under test."""
    from backend.core import kernel_checkout
    from backend.core.ouroboros.governance import landing_apply
    monkeypatch.setattr(kernel_checkout, "running_from", lambda root: None)
    monkeypatch.setattr(landing_apply, "status", lambda root: landing_apply.Report(True, "0 waiting"))
    monkeypatch.setattr(ct, "_sense_mode", lambda: "observe")
    monkeypatch.setattr(ct, "_health", lambda: HEALTHY)
    monkeypatch.delenv("JARVIS_ACCUMULATION_PROMOTION_ENABLED", raising=False)
    return tmp_path


HEALTHY = {"state": "healthy", "badge": "healthy", "reason": "lanes viable, idle", "funding_issue": False,
           "attempted": 0, "completed": 0, "failed": 0, "provenance": "fused"}


def test_the_sentinel_is_read_from_the_environment_it_is_given_not_the_callers(quiet, monkeypatch):
    for name, value in ARMED.items():
        monkeypatch.setenv(name, value)                                  # the drawing process is armed...
    assert ct.snapshot({}, root=quiet)["sentinel_armed"] is False        # ...the organism asked about is not
    assert ct.snapshot(dict(ARMED), root=quiet)["sentinel_armed"] is True
    half = {"JARVIS_SENTINEL_MODE_ENABLED": "true"}
    assert ct.snapshot(half, root=quiet)["sentinel_armed"] is False


def test_it_is_jarviss_only_when_bound_to_a_living_parent_that_said_so(quiet):
    mine = {owned_process.PARENT_ENV: str(os.getpid()), ct.OWNER_ENV: "jarvis"}
    assert ct.snapshot(mine, root=quiet)["managed_by"] == "jarvis"
    assert ct.snapshot(mine, root=quiet)["owner_pid"] == os.getpid()
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    for env in ({owned_process.PARENT_ENV: str(os.getpid())},                               # bound, by nobody named
                {ct.OWNER_ENV: "jarvis"},                                                   # named, bound to nothing
                {owned_process.PARENT_ENV: str(gone.pid), ct.OWNER_ENV: "jarvis"},          # its owner is gone
                {owned_process.PARENT_ENV: "soon", ct.OWNER_ENV: "jarvis"}, {}):
        found = ct.snapshot(env, root=quiet)
        assert found["managed_by"] == "standalone" and "owner_pid" not in found


def test_landings_are_held_while_the_kernel_runs_or_promotion_is_off_else_direct(quiet, monkeypatch):
    from backend.core import kernel_checkout
    from backend.core.ouroboros.governance import landing_apply
    assert ct.snapshot({}, root=quiet)["landings"] == {"policy": "held", "why": "promotion is off", "ready": 0}
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_ENABLED", "true")
    assert ct.snapshot({}, root=quiet)["landings"] == {"policy": "direct", "ready": 0}
    monkeypatch.setattr(kernel_checkout, "running_from", lambda root: kernel_checkout.Holder(1, None))
    waiting = landing_apply.Report(True, "2 waiting")
    waiting.waiting = [("a" * 40, "x"), ("b" * 40, "y")]
    monkeypatch.setattr(landing_apply, "status", lambda root: waiting)
    assert ct.snapshot({}, root=quiet)["landings"] == {"policy": "held", "why": "while JARVIS runs", "ready": 2}

    def unreadable(root):
        raise OSError("state unreadable")
    monkeypatch.setattr(kernel_checkout, "running_from", unreadable)
    monkeypatch.setattr(landing_apply, "status", lambda root: landing_apply.Report(False, "status failed"))
    assert ct.snapshot({}, root=quiet)["landings"] == {"policy": "held", "why": "JARVIS's state cannot be read"}


def test_a_reading_that_fails_is_absent_and_the_others_stand(quiet, monkeypatch):
    def broken():
        raise RuntimeError("policy unreadable")
    monkeypatch.setattr(ct, "_sense_mode", broken)
    found = ct.snapshot({}, root=quiet)
    assert "mode" not in found and found["sentinel_armed"] is False and found["managed_by"] == "standalone"
    monkeypatch.setattr(ct, "_landings", lambda root: broken())
    assert "landings" not in ct.snapshot({}, root=quiet)
    assert th.line(ct.snapshot({}, root=quiet)).startswith("health healthy  ·  mode sentinel dormant")


def test_a_capped_act_is_reported_as_the_mode_in_force_and_why(quiet, monkeypatch):
    from backend.core.ouroboros.governance.intake.sensors import sense_sensor
    assert ct._mode_capped() == sense_sensor.capped()                    # read from the mode's one reader
    monkeypatch.setattr(ct, "_sense_mode", lambda: "propose")
    monkeypatch.setattr(ct, "_mode_capped", lambda: "act is capped")
    found = ct.snapshot({}, root=quiet)
    assert (found["mode"], found["mode_capped"]) == ("propose", "act is capped")
    assert "mode PROPOSE (act is capped) / sentinel dormant" in th.line(found)
    monkeypatch.setattr(ct, "_mode_capped", lambda: "")
    assert "mode_capped" not in ct.snapshot({}, root=quiet)              # nothing caps it: nothing is said


def test_the_real_reading_names_the_real_mode_and_the_files_it_is_read_from(tmp_path):
    from backend.core import policy_file, supervisor_singleton
    from backend.core.ouroboros.governance import ready_landings
    from backend.core.ouroboros.governance.intake.sensors import sense_sensor
    assert ct._sense_mode() == sense_sensor.mode()
    from backend.core.ouroboros.governance import boot_recovery_quarantine
    from backend.core import power_leases, sight_indicator
    from backend.core.ouroboros.governance import provider_liquidity_ledger
    power = power_leases.states_dir()
    assert ct.watched(root=tmp_path) == [policy_file.location(), ready_landings.ledger_path(tmp_path),
                                         Path(supervisor_singleton.SUPERVISOR_STATE_FILE),
                                         boot_recovery_quarantine.quarantine_dir().resolve(),
                                         provider_liquidity_ledger.ledger_path(),
                                         sight_indicator.states_dir(),            # each live process's sight
                                         power / "kernel.json", power / "ov.json"]


def test_the_sibling_tells_the_organism_whose_it_is():
    from backend.core import ov_sibling
    assert (ov_sibling.OWNER_ENV, ov_sibling.OWNER) == (ct.OWNER_ENV, th.JARVIS)


# -- over a real socket: hydration, then a frame on each change -----------------------------------------------

@pytest.fixture
def sock():
    folder = tempfile.mkdtemp(prefix="ovt", dir="/tmp")                  # a socket path must be short
    yield Path(folder) / "a.sock"
    shutil.rmtree(folder, ignore_errors=True)


async def until(check, tries: int = 400) -> bool:
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.01)
    return False


def test_a_cockpit_is_told_at_attach_and_again_when_a_watched_file_changes(sock, tmp_path):
    ledger = tmp_path / "ready.json"
    ledger.write_text("[]")
    held: Dict[str, Any] = {"mode": "observe", "managed_by": "jarvis"}
    hydrated: List[Dict[str, Any]] = []
    told: List[Dict[str, Any]] = []

    async def go():
        bridge = CockpitAttachBridge(path=sock, truth_provider=lambda: dict(held), truth_paths=lambda: [ledger])
        assert await bridge.start()
        assert await until(lambda: bridge._truth == held)
        client = CockpitAttachClient(path=sock, on_hydration=hydrated.append, on_truth=told.append)
        assert await client.connect()
        assert hydrated[0]["truth"] == held and told == []
        await asyncio.sleep(0.2)                                         # the bridge is watching by now
        held["landings"] = {"policy": "held", "ready": 1}
        ledger.write_text("[1]")
        assert await until(lambda: bool(told))
        ledger.write_text("[1] ")                                        # a change that changes nothing said
        await asyncio.sleep(0.3)
        await client.close()
        await bridge.stop()
        return bridge
    bridge = asyncio.run(go())
    assert told == [held] and bridge._truth_task is None


def test_before_the_first_reading_nothing_is_claimed_and_a_failed_reading_is_empty(sock):
    hydrated: List[Dict[str, Any]] = []

    def failing():
        raise RuntimeError("git unavailable")

    async def go():
        bridge = CockpitAttachBridge(path=sock, truth_provider=failing, truth_paths=lambda: [])
        assert bridge._hydration_payload()["truth"] == {}
        assert await bridge.start()
        client = CockpitAttachClient(path=sock, on_hydration=hydrated.append)
        assert await client.connect()
        assert await bridge.refresh_truth() is False                     # {} again: nothing to tell
        await client.close()
        await bridge.stop()
    asyncio.run(go())
    assert hydrated[0]["truth"] == {}


def test_refresh_tells_only_on_a_difference_and_holds_a_copy(sock):
    held = {"mode": "observe"}
    sent: List[Dict[str, Any]] = []

    async def go():
        bridge = CockpitAttachBridge(path=sock, truth_provider=lambda: held, truth_paths=lambda: [])
        bridge._broadcast = sent.append                                   # type: ignore[method-assign]
        assert await bridge.refresh_truth() is True
        assert await bridge.refresh_truth() is False
        held["mode"] = "act"
        assert await bridge.refresh_truth() is True
        return bridge
    bridge = asyncio.run(go())
    assert [(m["type"], m["truth"]) for m in sent] == [("truth", {"mode": "observe"}), ("truth", {"mode": "act"})]
    assert bridge._truth == {"mode": "act"} and bridge._truth is not held
    assert bridge._hydration_payload()["truth"] is not bridge._truth


def test_a_truth_frame_that_is_not_a_mapping_reaches_the_cockpit_as_nothing_reported():
    told: List[Any] = []
    client = CockpitAttachClient(on_truth=told.append)
    assert CockpitAttachClient(on_hydration=lambda m: None)._on_truth({"mode": "x"}) is None   # no handler: ignored
    client._safe_cb(client._on_truth, {})
    assert told == [{}]


# -- drawn by ov: one renderer for the attached cockpit and the in-process boot ---------------------------------

def drawn(render) -> str:
    from rich.console import Console
    out = io.StringIO()
    render(Console(file=out, width=200, color_system=None, force_terminal=False))
    return out.getvalue()


def test_ov_draws_the_organisms_report_and_nothing_when_there_is_none():
    from backend.core.ouroboros.cli import ov
    truth = {"mode": "observe", "sentinel_armed": False, "managed_by": "jarvis",
             "landings": {"policy": "held", "why": "while JARVIS runs", "ready": 0}}
    said = drawn(lambda c: ov._render_truth(c, truth))
    for part in ("mode OBSERVE / sentinel dormant", "organism started by JARVIS (ends when JARVIS ends)",
                 "landings HELD (while JARVIS runs), 0 ready"):
        assert part in said
    assert said.count("\n") == 1
    assert drawn(lambda c: ov._render_truth(c, {})) == "" and drawn(lambda c: ov._render_truth(c, None)) == ""
    assert ov._render_truth(object(), truth) is False                    # a console that cannot print: no raise


def test_the_attach_card_carries_the_report_from_the_frame_never_from_this_process(monkeypatch):
    from backend.core.ouroboros.cli import ov
    for name, value in ARMED.items():
        monkeypatch.setenv(name, value)                                  # this (drawing) process is armed
    frame = {"status": {"phase": "IDLE"}, "truth": {"mode": "observe", "sentinel_armed": False}}
    said = drawn(lambda c: ov._render_hydration(c, frame))
    assert "sentinel dormant" in said and "ARMED" not in said
    older = drawn(lambda c: ov._render_hydration(c, {"status": {"phase": "IDLE"}}))
    assert "ARMED" not in older and "sentinel" not in older and "attached" in older


def test_no_banner_is_typed_into_ov_any_more():
    source = Path(sys.modules["backend.core.ouroboros.cli.ov"].__file__).read_text()
    assert "[Sentinel] ARMED" not in source and "[Sentinel] dormant" not in source
    assert source.count("_render_truth(console, cockpit_truth.snapshot())") == 1


# -- what mutation testing showed was unpinned -----------------------------------------------------------------

def test_fields_is_a_list_whatever_it_is_given():
    assert th.fields(None) == [] and th.fields({}) == [] and th.fields({"landings": {"ready": object()}}) == []

    class Hostile(dict):
        def get(self, *_a):
            raise RuntimeError("no")
    assert th.fields(Hostile(mode="x")) == []


def test_the_reading_carries_the_mode_and_defaults_to_the_organisms_own_checkout(quiet, monkeypatch):
    from backend.core.ouroboros.cli import thin_client
    seen: List[Any] = []
    monkeypatch.setattr(ct, "_landings", lambda root: seen.append(root) or {"policy": "held"})
    assert ct.snapshot({})["mode"] == "observe"
    ct.snapshot({}, root=quiet)
    assert seen == [thin_client.repo_root(), quiet]
    assert ct.watched()[1].is_relative_to(thin_client.repo_root())


def test_a_parent_of_zero_owns_nothing(quiet):
    env = {owned_process.PARENT_ENV: "0", ct.OWNER_ENV: "jarvis"}
    assert ct.snapshot(env, root=quiet)["managed_by"] == "standalone"


def test_a_bridge_given_no_provider_reads_the_organisms_own(sock, monkeypatch, tmp_path):
    monkeypatch.setattr(ct, "snapshot", lambda: {"mode": "propose"})
    monkeypatch.setattr(ct, "watched", lambda: [tmp_path / "p.yaml"])
    bridge = CockpitAttachBridge(path=sock)
    assert bridge._read_truth() == {"mode": "propose"} and bridge._truth_watched() == [tmp_path / "p.yaml"]
    named = CockpitAttachBridge(path=sock, truth_paths=lambda: [str(tmp_path / "a"), tmp_path / "b"])
    assert named._truth_watched() == [tmp_path / "a", tmp_path / "b"]

    def unknown():
        raise OSError("no")
    assert CockpitAttachBridge(path=sock, truth_paths=unknown)._truth_watched() == []
    assert CockpitAttachBridge(path=sock, truth_paths=lambda: None)._truth_watched() == []


def test_with_nothing_to_watch_it_is_read_again_only_when_an_operation_ends(sock, monkeypatch):
    """No file can be watched: no file watch is made, and the follower stays
    -- an operation's end still changes what it says (its health)."""
    from backend.core import file_watch
    reads: List[int] = []

    def provider():
        reads.append(1)
        return {"mode": "observe"}

    async def go(paths, available=True):
        monkeypatch.setattr(file_watch, "available", lambda: available)
        made: List[Any] = []
        real = file_watch.FileWatch
        monkeypatch.setattr(file_watch, "FileWatch", lambda p: made.append(real(p)) or made[-1])
        from backend.core.ouroboros.governance import op_context
        bridge = CockpitAttachBridge(path=sock, truth_provider=provider, truth_paths=lambda: paths)
        assert await bridge.start()
        before = len(reads)
        assert await until(lambda: len(reads) == before + 1)               # the first reading
        await asyncio.sleep(0.1)
        assert not bridge._truth_task.done() and len(reads) == before + 1  # waiting, not re-reading
        op_context._notify_phase_transition("op-1", "COMPLETE")
        assert await until(lambda: len(reads) == before + 2)
        await bridge.stop()
        monkeypatch.setattr(file_watch, "FileWatch", real)
        return made
    assert asyncio.run(go([])) == [] and reads == [1, 1]
    assert asyncio.run(go([Path("/tmp/never-watched")], available=False)) == [] and reads == [1, 1, 1, 1]


def test_an_operation_starting_or_ending_its_wait_for_memory_is_said_at_once(sock, monkeypatch):
    """Who waits for memory is in the header (``burst_gate``): a change there
    re-reads the truth without a file changing, and a stopped follower stops
    listening."""
    from backend.core import file_watch
    from backend.core.ouroboros.governance import burst_gate
    monkeypatch.setattr(file_watch, "available", lambda: False)
    reads: List[int] = []

    def provider():
        reads.append(1)
        return {"mode": "observe"}

    async def go():
        bridge = CockpitAttachBridge(path=sock, truth_provider=provider, truth_paths=lambda: [])
        assert await bridge.start()
        assert await until(lambda: len(reads) == 1)
        listening = len(burst_gate._LISTENERS)
        for listener in list(burst_gate._LISTENERS):
            listener()                                                     # what the gate does on a change
        assert await until(lambda: len(reads) == 2)
        await bridge.stop()
        return listening, len(burst_gate._LISTENERS)
    listening, after = asyncio.run(go())
    assert listening >= 1 and after == listening - 1


def test_the_follower_reads_once_per_change_and_stopping_closes_its_watch(sock, tmp_path, monkeypatch):
    from backend.core import file_watch
    ledger = tmp_path / "ready.json"
    ledger.write_text("[]")
    reads: List[int] = []
    made: List[Any] = []
    real = file_watch.FileWatch
    monkeypatch.setattr(file_watch, "FileWatch", lambda p: made.append(real(p)) or made[-1])

    def provider():
        reads.append(1)
        return {"n": len(reads)}

    async def go():
        loop = asyncio.get_running_loop()
        removed: List[int] = []
        real_remove = loop.remove_reader
        monkeypatch.setattr(loop, "remove_reader", lambda fd: removed.append(fd) or real_remove(fd))
        bridge = CockpitAttachBridge(path=sock, truth_provider=provider, truth_paths=lambda: [ledger])
        assert await bridge.start()
        assert await until(lambda: bool(made))
        await asyncio.sleep(0.3)
        quiet_reads = len(reads)                                         # waiting on the file: it does not spin
        ledger.write_text("[1]")
        assert await until(lambda: len(reads) > quiet_reads)
        await asyncio.sleep(0.3)
        after_one_change = len(reads)
        task = bridge._truth_task
        await bridge.stop()
        await asyncio.sleep(0.05)
        ended_by_stop = task.done()                                      # by stop(), not by the loop closing
        return quiet_reads, after_one_change, task, removed, bridge, ended_by_stop
    quiet_reads, after_one_change, task, removed, bridge, ended_by_stop = asyncio.run(go())
    assert quiet_reads == 1 and after_one_change <= 3                    # one write is one or two kernel events
    assert ended_by_stop and task.cancelled() and bridge._truth_task is None
    [watch] = made
    assert watch._closed is True and len(removed) == 1


def test_a_new_bridge_follows_nothing_until_started(sock):
    bridge = CockpitAttachBridge(path=sock)
    assert bridge._truth_task is None and bridge._truth == {}
