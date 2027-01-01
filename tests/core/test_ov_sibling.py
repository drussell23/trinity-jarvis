"""backend.core.ov_sibling -- O+V beside a running JARVIS (Senses -> O+V, step 5).

Adopted when one is already there; started only when the policy says so and
the memory authority admits it; the kernel's own (tethered, promotion off);
stopped when the authority reports pressure and brought back when it eases.
Nothing here starts the real organism: the daemon is a harmless stand-in.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.core import memory_budget_broker as mbb
from backend.core import ov_sibling as ovs
from backend.core import policy_file
from backend.core.memory_types import PressureTier
from backend.core.ouroboros.cli import thin_client

POLICY = {"start": True, "memory_mb": 800, "grant_ttl_s": 30,
          "standby": {"teardown_fallback_s": 5, "ipc_slack_s": 5},
          "yield_at": "CRITICAL", "resume_below": "CONSTRAINED",
          "autonomy": {"sentinel": True, "idle_stop_s": 0, "boot_recovery_quarantine": True,
                       "oracle_isolation": False, "oracle_lifecycle": "on_demand", "oracle_idle_evict_s": 600},
          "resume": {"cooldown_s": 0, "backoff": 2.0, "max_cooldown_s": 0, "calm_after_s": 3600},
          "footprint": {"headroom": 1.25, "quantile": 0.95, "samples": 8},
          "retry": {"first_s": 0, "backoff": 2.0, "max_s": 0},
          "power": {"low_power_mode": "stop", "low_battery": "stop", "hot": "stop"},
          "power_change_debounce_s": 0,
          "burst": {"phases": ["GENERATE", "VERIFY"], "seed_mb": 300, "release_after_s": 0}}


class Grant:
    def __init__(self, granted_bytes: int = 0) -> None:
        self.events: List[Any] = []
        self._committed = False
        self.granted_bytes = granted_bytes                                 # as the broker's grant carries it

    async def commit(self, actual: int) -> None:
        self._committed = True
        self.events.append(("commit", actual))

    async def release(self) -> None:
        self.events.append("release")

    async def rollback(self, reason: str = "") -> None:
        self.events.append(("rollback", reason))


class Broker:
    def __init__(self, *, grants: bool = True) -> None:
        self.grants, self.asked, self.observers, self.given = grants, [], [], []
        self.admission: List[Any] = []

    async def request(self, component, wanted, priority, phase, *, ttl_seconds):
        self.asked.append((component, wanted, priority.name, phase.name, ttl_seconds))
        if not self.grants:
            raise mbb.BudgetDeniedError("Priority BACKGROUND not allowed in phase BOOT_OPTIONAL")
        self.given.append(Grant(wanted))
        return self.given[-1]

    def register_pressure_observer(self, callback) -> None:
        self.observers.append(callback)

    def register_admission_observer(self, callback) -> None:
        self.admission.append(callback)


@pytest.fixture(autouse=True)
def world(monkeypatch, tmp_path):
    held: Dict[str, Any] = {"policy": dict(POLICY), "socket": "absent", "incumbent": None, "broker": Broker()}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(held["policy"]))
                        if n == "ov_sibling" else real(n, *a, **k))

    async def probe(path, **kw):
        held["probed"] = (Path(path), kw)
        return held["socket"]
    monkeypatch.setattr(thin_client, "probe_socket", probe)
    monkeypatch.setattr(thin_client, "_live_incumbent", lambda: held["incumbent"])

    async def never_serves(path, **kw):                                    # the stand-in daemon binds no socket
        poll = kw.get("child_poll")
        held.setdefault("awaited", []).append((Path(path), poll() if poll else "no child named"))
        return held.get("serves", False)
    monkeypatch.setattr(thin_client, "await_socket", never_serves)
    monkeypatch.setattr(thin_client, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(mbb, "get_memory_budget_broker", lambda: held["broker"])
    monkeypatch.setattr(ovs, "footprint_path", lambda: tmp_path / "state" / "footprint.json")
    ovs.reset_for_tests()
    yield held
    ovs.reset_for_tests()


def sleeper(seen: Optional[List[Dict[str, Any]]] = None):
    """A spawner that starts a harmless sleeping child in place of the organism."""
    procs: List[Any] = []

    def spawn(argv, **kw):
        if seen is not None:
            seen.append({"argv": list(argv), **kw})
        procs.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                      stdin=subprocess.DEVNULL))
        return procs[-1]
    spawn.procs = procs                                                    # type: ignore[attr-defined]
    return spawn


@pytest.fixture
def started():
    spawn = sleeper()
    yield spawn
    for proc in spawn.procs:                                               # type: ignore[attr-defined]
        if proc.poll() is None:
            proc.kill()
        proc.wait()


# -- the policy ----------------------------------------------------------------------------------------

def test_the_shipped_policy_holds_and_starts_o_v_with_jarvis(world):
    import yaml
    path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    world["policy"] = yaml.safe_load(path.read_text())["ov_sibling"]
    found = ovs.policy()
    assert found is not None and found["start"] is True and found["resume_below"] <= found["yield_at"]


@pytest.mark.parametrize("change", [{"memory_mb": 0}, {"grant_ttl_s": 0}, {"standby": {"teardown_fallback_s": 0, "ipc_slack_s": 5}},
                                    {"standby": {"teardown_fallback_s": 5, "ipc_slack_s": 0}}, {"yield_at": "LOUD"},
                                    {"yield_at": "ELEVATED", "resume_below": "CRITICAL"}])
def test_a_policy_that_does_not_hold_starts_nothing(world, started, change, caplog):
    world["policy"].update(change)
    with caplog.at_level("WARNING", logger=ovs.logger.name):
        assert ovs.policy() is None
    status = asyncio.run(ovs.OvSibling(spawner=started).bring_up())
    assert status.state == ovs.NOT_STARTED and started.procs == [] and "O+V is not started" in caplog.text


def test_a_missing_key_does_not_hold_and_equal_tiers_do(world):
    world["policy"]["resume_below"] = "CRITICAL"
    assert ovs.policy()["resume_below"] == PressureTier.CRITICAL
    del world["policy"]["start"]
    assert ovs.policy() is None


# -- bring-up ------------------------------------------------------------------------------------------

def test_switched_off_asks_nobody(world, started):
    world["policy"]["start"] = False
    status = asyncio.run(ovs.OvSibling(spawner=started).bring_up())
    assert (status.state, status.detail) == (ovs.NOT_STARTED, "switched off (ov_sibling.start)")
    assert world["broker"].asked == [] and started.procs == [] and "probed" not in world


@pytest.mark.parametrize("socket, incumbent, said", [("live", None, "an O+V is already live"),
                                                     ("absent", 4242, "an O+V is already booting (PID 4242)")])
def test_an_o_v_that_is_already_there_is_adopted_and_nothing_is_started(world, started, socket, incumbent, said):
    world["socket"], world["incumbent"] = socket, incumbent
    sibling = ovs.OvSibling(spawner=started)
    status = asyncio.run(sibling.bring_up())
    assert status == ovs.Status(ovs.ADOPTED, said) and started.procs == [] and world["broker"].asked == []
    assert world["probed"][0].is_absolute() and world["probed"][1] == {"deep": True}
    assert asyncio.run(sibling.stop()).state == ovs.ADOPTED                # never the kernel's to stop


def test_without_a_memory_authority_nothing_is_started(world, started):
    world["broker"] = None
    status = asyncio.run(ovs.OvSibling(spawner=started).bring_up())
    assert status.state == ovs.NOT_STARTED and "no memory authority" in status.detail and started.procs == []


def test_a_refused_grant_starts_nothing_and_waits_on_the_authoritys_word(world, started):
    world["broker"] = Broker(grants=False)
    sibling = ovs.OvSibling(spawner=started)
    status = asyncio.run(sibling.bring_up())
    assert status.state == ovs.DEFERRED and "refused 800 MB" in status.detail and started.procs == []
    assert "Priority BACKGROUND not allowed in phase BOOT_OPTIONAL" in status.detail   # the authority's reason, said
    assert world["broker"].asked == [("ov_sibling", 800 * 1024 * 1024, "BACKGROUND", "BACKGROUND", 30.0)]
    assert world["broker"].observers == [sibling.on_pressure] and world["broker"].admission == [sibling.on_admission]


def test_admitted_it_is_started_once_and_its_grant_committed(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        first = await sibling.bring_up()
        second = await sibling.bring_up()                                  # already running: nothing more
        return first, second
    first, second = asyncio.run(go())
    [proc] = started.procs
    assert first == second == ovs.Status(ovs.STARTING, f"started PID {proc.pid}, sentinel armed, landings held, 800 MB granted (the policy's first-run estimate)", proc.pid)
    [grant] = world["broker"].given
    assert grant.events == [("commit", 800 * 1024 * 1024)] and len(world["broker"].asked) == 1
    assert world["broker"].observers == [sibling.on_pressure]              # registered once
    asyncio.run(sibling.stop())


def test_a_failed_ignition_returns_the_grant(world):
    sibling = ovs.OvSibling(spawner=lambda argv, **kw: None)
    status = asyncio.run(sibling.bring_up())
    assert status.state == ovs.NOT_STARTED and "ignition failed" in status.detail
    assert world["broker"].given[0].events == [("rollback", "ignition failed")]


def test_a_bring_up_that_breaks_never_raises_and_returns_the_grant(world, monkeypatch):
    def broken(argv, **kw):
        raise RuntimeError("no such interpreter")
    monkeypatch.setattr(thin_client, "spawn_daemon", lambda *, spawner: spawner(["x"]))
    status = asyncio.run(ovs.OvSibling(spawner=broken).bring_up())
    assert status.state == ovs.NOT_STARTED and "RuntimeError: no such interpreter" in status.detail
    assert world["broker"].given[0].events == [("rollback", "bring-up failed")]


# -- the kernel's own, tethered, landings held -----------------------------------------------------------

def test_the_daemon_is_started_through_the_seam_as_owned_tethered_with_promotion_off(world, monkeypatch):
    from backend.core import owned_process, spawn_seam, tethered_run
    seen: List[Dict[str, Any]] = []

    def fake_spawn(argv, **kw):
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        seen.append({"argv": list(argv), "owned": spawn_seam._OWNED.get(), "proc": proc, **kw})
        return proc
    monkeypatch.setattr(spawn_seam, "spawn", fake_spawn)
    monkeypatch.setenv(ovs.PROMOTION_ENV, "true")                          # even when the operator's shell arms it
    sibling = ovs.OvSibling()
    status = asyncio.run(sibling.bring_up())
    [call] = seen
    assert status.state == ovs.STARTING
    assert call["argv"] == tethered_run.command(thin_client.daemon_argv()) and call["owned"] == "ov sibling"
    assert call["env"][ovs.PROMOTION_ENV] == "false" and call["env"][owned_process.PARENT_ENV].isdigit()
    assert call["start_new_session"] is True and call["stdin"] == subprocess.DEVNULL
    call["proc"].wait()                                                    # its ending may already be noticed


# -- yielding to the conversation --------------------------------------------------------------------------

def test_pressure_at_the_yield_tier_stops_it_and_easing_brings_it_back(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        first = started.procs[0]
        await sibling.on_pressure(PressureTier.CONSTRAINED)                # below the yield tier: left alone
        alive = first.poll() is None
        await sibling.on_pressure(PressureTier.CRITICAL)
        yielded = sibling.status
        gone = first.wait(timeout=10) is not None
        await sibling.on_pressure(PressureTier.CONSTRAINED)                # not yet below resume_below
        still = sibling.status.state
        await sibling.on_pressure(PressureTier.ELEVATED)
        return alive, yielded, gone, still, sibling.status
    alive, yielded, gone, still, back = asyncio.run(go())
    assert alive and gone and yielded.state == ovs.YIELDED and "CRITICAL" in yielded.detail and still == ovs.YIELDED
    assert back.state == ovs.STARTING and len(started.procs) == 2 and back.pid == started.procs[1].pid
    assert world["broker"].given[0].events == [("commit", 800 * 1024 * 1024), "release"]
    asyncio.run(sibling.stop())


def test_pressure_never_stops_an_adopted_o_v_and_easing_retries_a_refused_one(world, started):
    world["socket"] = "live"
    adopted = ovs.OvSibling(spawner=started)

    async def go_adopted():
        await adopted.bring_up()
        await adopted.on_pressure(PressureTier.EMERGENCY)
        return adopted.status.state
    assert asyncio.run(go_adopted()) == ovs.ADOPTED

    world["socket"], world["broker"] = "absent", Broker(grants=False)
    refused = ovs.OvSibling(spawner=started)

    async def go_refused():
        await refused.bring_up()
        world["broker"].grants = True
        await refused.on_pressure(PressureTier.OPTIMAL)
        return refused.status.state
    assert asyncio.run(go_refused()) == ovs.STARTING and len(started.procs) == 1
    asyncio.run(refused.stop())


def test_pressure_handling_never_raises(world, started, monkeypatch):
    sibling = ovs.OvSibling(spawner=started)
    monkeypatch.setattr(ovs, "policy", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    asyncio.run(sibling.on_pressure(PressureTier.CRITICAL))
    monkeypatch.setattr(ovs, "policy", lambda: None)
    asyncio.run(sibling.on_pressure(PressureTier.CRITICAL))


# -- stopping with the kernel --------------------------------------------------------------------------------

def test_stop_ends_what_the_kernel_started_and_returns_its_grant(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        return await sibling.stop(), await sibling.stop()
    stopped, again = asyncio.run(go())
    assert stopped == ovs.Status(ovs.NOT_STARTED, "stopped with the kernel") == again
    assert started.procs[0].wait(timeout=10) is not None and world["broker"].given[0].events[-1] == "release"


def test_there_is_one_sibling_per_kernel_and_the_kernel_asks_for_it_off_the_boot():
    assert ovs.get() is ovs.get()
    src = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text(encoding="utf-8")
    assert 'create_safe_task(_ov_sibling.get().bring_up(), name="ov_sibling_bring_up")' in src
    # Asked for when the KERNEL's boot completes, never inside Trinity's start (which returns
    # early when Trinity is off or has nothing left to start, and then nothing after it runs).
    settled = src[src.index("        def _boot_settled(event: SupervisorEvent) -> None:"):
                  src.index("        _event_bus.subscribe(_boot_settled)")]
    assert "if event.event_type != SupervisorEventType.STARTUP_COMPLETE:" in settled
    assert "_ov_sibling.get().bring_up()" in settled
    trinity = src[src.index("    async def start_components("):src.index("[Trinity] Parallel startup complete")]
    assert "_ov_sibling" not in trinity


def test_the_kernel_side_imports_no_governance_module():
    probe = ("import sys; from backend.core import ov_sibling; from backend.core.ouroboros.cli import thin_client; "
             "print([m for m in sys.modules if '.governance' in m or 'battle_test.harness' in m])")
    out = subprocess.run([sys.executable, "-B", "-c", probe], capture_output=True, text=True, timeout=120,
                         cwd=str(Path(__file__).resolve().parents[2]))
    assert out.stdout.strip() == "[]", out.stdout + out.stderr[-500:]


# -- what mutation testing showed was not pinned ---------------------------------------------------------

def test_a_new_sibling_has_been_asked_nothing_and_each_change_is_kept(world, started):
    sibling = ovs.OvSibling(spawner=started)
    assert sibling.status == ovs.Status(ovs.NOT_STARTED, "not asked yet") and sibling.history == []
    asyncio.run(sibling.bring_up())
    asyncio.run(sibling.stop())
    assert [s.state for s in sibling.history] == [ovs.STARTING, ovs.NOT_STARTED]


def test_a_policy_that_does_not_hold_is_said_as_that(world, started):
    world["policy"]["memory_mb"] = 0
    status = asyncio.run(ovs.OvSibling(spawner=started).bring_up())
    assert status == ovs.Status(ovs.NOT_STARTED, "ov_sibling is not in the policy")


def test_the_authority_is_watched_once_however_often_it_is_asked(world, started):
    world["broker"] = Broker(grants=False)
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        await sibling.bring_up()
        await sibling.bring_up()
    asyncio.run(go())
    assert world["broker"].observers == [sibling.on_pressure] and len(world["broker"].asked) == 3


def test_an_o_v_that_ended_by_itself_gives_its_grant_back_when_the_kernel_stops(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        started.procs[0].kill()
        started.procs[0].wait()
        return await sibling.stop()
    status = asyncio.run(go())
    assert status == ovs.Status(ovs.NOT_STARTED, "the O+V this kernel started ended on its own")
    assert world["broker"].given[0].events == [("commit", 800 * 1024 * 1024), "release"]


def test_an_o_v_that_ended_by_itself_is_started_again_on_the_next_ask_with_a_fresh_grant(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        started.procs[0].kill()
        started.procs[0].wait()
        await sibling.on_pressure(PressureTier.CRITICAL)                   # nothing of the kernel's to stop
        after_pressure = sibling.status
        return after_pressure, await sibling.bring_up()
    after_pressure, again = asyncio.run(go())
    assert after_pressure.state == ovs.NOT_STARTED and "ended on its own" in after_pressure.detail
    assert again.state == ovs.STARTING and len(started.procs) == 2 and len(world["broker"].given) == 2
    assert world["broker"].given[0].events[-1] == "release"
    asyncio.run(sibling.stop())


def test_the_one_sibling_is_a_sibling_and_a_reset_makes_another():
    first = ovs.get()
    assert isinstance(first, ovs.OvSibling) and ovs.get() is first
    ovs.reset_for_tests()
    assert isinstance(ovs.get(), ovs.OvSibling) and ovs.get() is not first


def test_asked_again_after_it_ended_by_itself_the_old_grant_is_returned_first(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        started.procs[0].kill()
        started.procs[0].wait()
        return await sibling.bring_up()
    again = asyncio.run(go())
    assert again.state == ovs.STARTING and len(started.procs) == 2
    assert world["broker"].given[0].events == [("commit", 800 * 1024 * 1024), "release"]
    assert [s.state for s in sibling.history] == [ovs.STARTING, ovs.NOT_STARTED, ovs.STARTING]
    asyncio.run(sibling.stop())


# -- the window the operator watches it in -----------------------------------------------------------------

@pytest.fixture
def cockpit(monkeypatch):
    from backend.core import ov_cockpit
    seen: Dict[str, Any] = {"asked": [], "opened": [], "count": 0,
                            "outcome": ov_cockpit.Outcome(True, "opened in iterm2", "iterm2")}

    async def attached(socket, *, timeout_s):
        seen["asked"].append((Path(socket), timeout_s))
        return seen["count"]

    async def open_cockpit(**kw):
        seen["opened"].append(kw)
        return seen["outcome"]
    monkeypatch.setattr(ov_cockpit, "attached", attached)
    monkeypatch.setattr(ov_cockpit, "open_cockpit", open_cockpit)
    return seen


def brought_up(world, *, wait: bool = True):
    async def go():
        sibling = ovs.OvSibling(spawner=sleeper())
        status = await sibling.bring_up()
        task = sibling._cockpit
        if wait and task is not None:
            await task
        return sibling, status, task
    sibling, status, task = asyncio.run(go())
    if sibling._proc is not None:
        sibling._proc.kill()
        sibling._proc.wait()
    return sibling, status, task


def test_once_its_own_organism_serves_the_window_is_asked_for_with_the_organisms_count(world, cockpit, caplog):
    from backend.core import ov_cockpit
    world["serves"], cockpit["count"] = True, 0
    with caplog.at_level("INFO", logger=ovs.logger.name):
        sibling, status, _task = brought_up(world)
    assert status.state == ovs.STARTING
    assert world["awaited"] == [(ovs.OvSibling._socket(), None)]         # its own child, watched and running
    assert cockpit["asked"] == [(ovs.OvSibling._socket(), ov_cockpit.policy()["open_timeout_s"])]
    assert cockpit["opened"] == [{"adopted": False, "attached": 0}]
    said = [r for r in caplog.records if "cockpit:" in r.getMessage()]
    assert [(r.levelname, r.getMessage()) for r in said] == [("INFO", "[OvSibling] cockpit: opened in iterm2")]


def test_an_organism_that_never_serves_gets_no_window_and_the_count_is_not_asked(world, cockpit, caplog):
    world["serves"] = False
    with caplog.at_level("INFO", logger=ovs.logger.name):
        brought_up(world)
    assert cockpit["asked"] == [] and cockpit["opened"] == []
    assert "cockpit: no window, the O+V did not come to serve" in caplog.text


def test_a_refusal_is_information_and_a_terminal_that_failed_is_a_warning(world, cockpit, caplog):
    from backend.core import ov_cockpit
    world["serves"] = True
    cockpit["outcome"] = ov_cockpit.Outcome(False, "a cockpit is already attached (1)")
    with caplog.at_level("INFO", logger=ovs.logger.name):
        brought_up(world)
    cockpit["outcome"] = ov_cockpit.Outcome(False, "iterm2 could not be asked to open it: exit 1", "iterm2")
    with caplog.at_level("INFO", logger=ovs.logger.name):
        brought_up(world)
    said = [(r.levelname, r.getMessage()) for r in caplog.records if "cockpit:" in r.getMessage()]
    assert said == [("INFO", "[OvSibling] cockpit: a cockpit is already attached (1)"),
                    ("WARNING", "[OvSibling] cockpit: iterm2 could not be asked to open it: exit 1")]


def test_an_adopted_or_refused_organism_is_never_given_a_window(world, cockpit):
    world["socket"] = "live"
    sibling, status, task = brought_up(world)
    assert status.state == ovs.ADOPTED and task is None and world.get("awaited") is None
    world["socket"], world["broker"] = "absent", Broker(grants=False)
    sibling, status, task = brought_up(world)
    assert status.state == ovs.DEFERRED and task is None and cockpit["opened"] == []


def test_no_cockpit_policy_or_a_failure_showing_it_never_touches_the_bring_up(world, cockpit, monkeypatch):
    from backend.core import ov_cockpit
    world["serves"] = True
    monkeypatch.setattr(ov_cockpit, "policy", lambda: None)
    sibling, status, _task = brought_up(world)
    assert status.state == ovs.STARTING and world.get("awaited") is None and cockpit["opened"] == []
    monkeypatch.setattr(ov_cockpit, "policy", lambda: {"open_timeout_s": 1.0})

    async def broken(**kw):
        raise RuntimeError("terminal exploded")
    monkeypatch.setattr(ov_cockpit, "open_cockpit", broken)
    sibling, status, task = brought_up(world)
    assert status.state == ovs.STARTING and task.done() and task.exception() is None


def test_stopping_the_organism_ends_the_wait_for_its_window(world, cockpit, monkeypatch):
    waiting = asyncio.Event()

    async def still_booting(path, **kw):
        waiting.set()
        await asyncio.sleep(3600)
    monkeypatch.setattr(thin_client, "await_socket", still_booting)

    async def go():
        sibling = ovs.OvSibling(spawner=sleeper())
        await sibling.bring_up()
        task = sibling._cockpit
        await asyncio.wait_for(waiting.wait(), 10)
        await sibling.stop()
        await asyncio.sleep(0.05)
        return sibling, task, task.done()
    sibling, task, ended_by_stop = asyncio.run(go())
    assert ended_by_stop and task.cancelled() and sibling._cockpit is None and cockpit["opened"] == []


# == Wave 1B: its posture is the policy's; it does not yo-yo; its footprint is measured ========================

SENTINEL = ("JARVIS_SENTINEL_MODE_ENABLED", "JARVIS_GOAL_DISCOVERY_ENABLED")
SOAK = "OUROBOROS_PRODUCTION_SOAK"


def spawned_env(world, monkeypatch, *, kernel_env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Bring it up through the REAL tethered spawner and return what the daemon was given."""
    from backend.core import spawn_seam
    seen: List[Dict[str, Any]] = []

    def fake_spawn(argv, **kw):
        seen.append(dict(kw["env"]))
        return subprocess.Popen([sys.executable, "-c", "pass"])
    monkeypatch.setattr(spawn_seam, "spawn", fake_spawn)
    for name in (*SENTINEL, SOAK):
        monkeypatch.delenv(name, raising=False)
    for name, value in (kernel_env or {}).items():
        monkeypatch.setenv(name, value)
    sibling = ovs.OvSibling()
    status = asyncio.run(sibling.bring_up())
    sibling._proc.wait()
    return {"env": seen[0], "status": status, "posture": sibling._posture}


IDLE, ISOLATION, QUARANTINE, CAP = ("OUROBOROS_BATTLE_IDLE_TIMEOUT", "JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED",
                                    "JARVIS_BOOT_RECOVERY_QUARANTINE_ENABLED", "OUROBOROS_BATTLE_COST_CAP")


def test_the_policy_arms_it_whatever_the_kernels_shell_holds(world, monkeypatch):
    got = spawned_env(world, monkeypatch)                                  # the kernel's shell says nothing
    env = got["env"]
    assert [env[n] for n in SENTINEL] == ["true", "true"] and env[ovs.PROMOTION_ENV] == "false"
    assert (env[IDLE], env[QUARANTINE], env[ISOLATION]) == ("0", "true", "false")
    assert (env["JARVIS_ORACLE_LIFECYCLE"], env["JARVIS_ORACLE_IDLE_EVICT_S"]) == ("on_demand", "600")
    assert got["posture"]["sentinel"] is True and "sentinel armed" in got["status"].detail


def test_it_takes_its_own_keys_never_the_soak_bundle(world, monkeypatch):
    """The kernel's shell is a soak shell: none of the bundle reaches the sibling."""
    got = spawned_env(world, monkeypatch, kernel_env={SOAK: "1", ISOLATION: "1", IDLE: "86400", CAP: "0.71"})
    env = got["env"]
    assert env[SOAK] == "0"                                                # the preset is switched off outright
    assert env[ISOLATION] == "false" and env[IDLE] == "0"                  # declared keys win over the shell
    assert env[CAP] == "0.71"                                              # not declared: the session's own cap stays
    from backend.core import autonomy_posture
    soak = autonomy_posture.named("autonomy_presets.production_soak")
    assert str(soak["session_cost_cap_usd"]) not in env.values() and f"{soak['session_cost_cap_usd']:g}" not in env.values()


def test_a_dormant_policy_says_so_outright_even_under_an_armed_kernel(world, monkeypatch):
    world["policy"]["autonomy"] = {"sentinel": False}
    got = spawned_env(world, monkeypatch, kernel_env={SENTINEL[0]: "true", SENTINEL[1]: "true", SOAK: "1"})
    assert [got["env"][n] for n in SENTINEL] == ["false", "false"] and got["env"][SOAK] == "0"
    assert got["env"][ovs.PROMOTION_ENV] == "false" and got["env"].get(IDLE) != "0"    # not declared: left as it was
    assert got["posture"] == {"sentinel": False} and "sentinel dormant" in got["status"].detail


def test_an_operators_exported_refusal_still_wins_and_is_said(world, monkeypatch):
    got = spawned_env(world, monkeypatch, kernel_env={SENTINEL[0]: "false"})
    assert got["env"][SENTINEL[0]] == "false"
    assert got["posture"]["sentinel"] is False and "sentinel dormant" in got["status"].detail


def test_a_spawner_that_was_given_is_handed_the_same_posture(world):
    seen: List[Dict[str, Any]] = []
    sibling = ovs.OvSibling(spawner=sleeper(seen))
    asyncio.run(sibling.bring_up())
    assert [seen[0]["env"][n] for n in SENTINEL] == ["true", "true"] and seen[0]["env"][ovs.OWNER_ENV] == ovs.OWNER
    asyncio.run(sibling.stop())


def test_ovs_own_disarming_sets_every_switch_off_and_touches_nothing_else():
    from backend.core.ouroboros.cli import ov
    env = {"JARVIS_SENTINEL_MODE_ENABLED": "true", ovs.PROMOTION_ENV: "true", "KEEP": "1"}
    assert ov.disarm_sentinel(env) is False and ov.sentinel_is_armed(env) is False
    assert [env[n] for n in SENTINEL] == ["false", "false"]
    assert ov.disarm_production_soak(env) is False and env[SOAK] == "0"
    assert ov.arm_production_soak(dict(env)) is False                      # a refusal, once made, is not overridden
    assert env[ovs.PROMOTION_ENV] == "true" and env["KEEP"] == "1"
    assert ov.arm_sentinel(env) is False                                   # a refusal, once made, is not overridden


@pytest.mark.parametrize("change, why", [
    ({"autonomy": {"sentinel": "yes"}}, "sentinel is true or false"),
    ({"autonomy": {"idle_stop_s": 0}}, "autonomy.sentinel is declared"),
    ({"autonomy": {"sentinel": True, "production_soak": True}}, "'production_soak' is not a setting"),
    ({"autonomy": {"sentinel": True, "oracle_lifecycle": "lazy"}}, "oracle_lifecycle is one of eager, on_demand"),
    ({"autonomy": {"sentinel": True, "idle_stop_s": -1}}, "idle_stop_s is zero or more"),
    ({"resume": {"cooldown_s": -1, "backoff": 2, "max_cooldown_s": 5, "calm_after_s": 5}}, "resume:"),
    ({"resume": {"cooldown_s": 5, "backoff": 0.5, "max_cooldown_s": 5, "calm_after_s": 5}}, "resume:"),
    ({"resume": {"cooldown_s": 5, "backoff": 2, "max_cooldown_s": 4, "calm_after_s": 5}}, "resume:"),
    ({"resume": {"cooldown_s": 5, "backoff": 2, "max_cooldown_s": 5, "calm_after_s": 0}}, "resume:"),
    ({"resume": {"cooldown_s": 5}}, "backoff"),
    ({"footprint": {"headroom": 0.9}}, "headroom is at least 1"),
    ({"footprint": {}}, "headroom"),
])
def test_a_posture_cooldown_or_headroom_that_does_not_hold_starts_nothing(world, caplog, change, why):
    world["policy"].update(change)
    with caplog.at_level("WARNING", logger=ovs.logger.name):
        assert ovs.policy() is None
    assert why in caplog.text


def test_the_shipped_policy_arms_it_holds_its_landings_and_has_a_real_cooldown(world):
    import yaml
    path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    world["policy"] = yaml.safe_load(path.read_text())["ov_sibling"]
    found = ovs.policy()
    assert found["autonomy"] == {"sentinel": True, "idle_stop_s": 0.0, "boot_recovery_quarantine": True,
                                 "quarantine_max_per_window": 10, "quarantine_window_s": 86400.0,
                                 "oracle_isolation": False, "oracle_lifecycle": "on_demand",
                                 "oracle_idle_evict_s": 900.0, "oracle_evict_at_pressure": "warn",
                                 "oracle_refuse_at_pressure": "critical",
                                 # autonomy stage 1 (operator, 2026-12-07)
                                 "proactive_mode": True, "resting_floor": "approval_required",
                                 "first_contact_rung": "approval_required", "opportunity_miner": True,
                                 "runtime_health": True, "signed_goals": True, "idle_cascade": True}
    assert found["resume"]["cooldown_s"] > 0 and found["resume"]["backoff"] > 1 and found["headroom"] > 1
    env: Dict[str, str] = {}
    ovs.OvSibling.postured(env, found["autonomy"])
    assert env[ovs.PROMOTION_ENV] == "false"


# -- it does not yo-yo ---------------------------------------------------------------------------------------

class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


RESUME = {"cooldown_s": 100, "backoff": 2.0, "max_cooldown_s": 350, "calm_after_s": 1000}


@pytest.mark.parametrize("yields_ago, left", [
    ([], 0.0), ([10], 90.0), ([100], 0.0), ([250], 0.0),
    ([50, 10], 190.0),                         # second yield: 200 s from the last one
    ([300, 200, 10], 340.0),                   # third: 400, capped at 350
    ([1001, 10], 90.0),                        # the old one is past the calm stretch: forgotten
    ([1000, 10], 190.0),                       # exactly at its edge: still counted
    ([1001], 0.0),
])
def test_the_cooldown_grows_with_each_yield_is_capped_and_is_forgotten_after_calm(yields_ago, left):
    clock = Clock()
    sibling = ovs.OvSibling(clock=clock)
    sibling._yields = [clock.now - ago for ago in yields_ago]
    assert sibling._cooldown_left({"resume": RESUME}) == left
    assert all(clock.now - at <= 1000 for at in sibling._yields)


def test_easing_inside_the_cooldown_does_not_bring_it_back_and_after_it_does(world, started, caplog):
    world["policy"]["resume"] = dict(RESUME)
    clock = Clock()
    sibling = ovs.OvSibling(spawner=started, clock=clock)

    async def go():
        await sibling.bring_up()
        await sibling.on_pressure(PressureTier.CRITICAL)
        yielded = sibling.status
        clock.now += 40
        await sibling.on_pressure(PressureTier.ELEVATED)                   # eased, 60 s of cooldown left
        waiting, held_state, spawned = sibling._resume, sibling.status.state, len(started.procs)
        await sibling.on_pressure(PressureTier.ELEVATED)                   # said again: still one wait
        same_wait = sibling._resume is waiting
        waiting.cancel()
        clock.now += 61
        await sibling.on_pressure(PressureTier.ELEVATED)                   # the cooldown is over
        return yielded, held_state, spawned, same_wait, sibling.status
    with caplog.at_level("INFO", logger=ovs.logger.name):
        yielded, held_state, spawned, same_wait, back = asyncio.run(go())
    assert "not before 100 s" in yielded.detail and held_state == ovs.YIELDED and spawned == 1 and same_wait
    assert back.state == ovs.STARTING and len(started.procs) == 2
    assert caplog.text.count("pressure eased; back in 60 s") == 1
    asyncio.run(sibling.stop())


def test_when_the_cooldown_ends_it_comes_back_only_if_pressure_is_still_low(world, started):
    world["policy"]["resume"] = {"cooldown_s": 0.3, "backoff": 1.0, "max_cooldown_s": 0.3, "calm_after_s": 1000}

    async def go(rises_again: bool):
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        before = len(started.procs)
        await sibling.on_pressure(PressureTier.CRITICAL)
        await sibling.on_pressure(PressureTier.ELEVATED)
        waiting = sibling._resume
        if rises_again:
            await sibling.on_pressure(PressureTier.CONSTRAINED)            # not below resume_below any more
        await asyncio.wait_for(waiting, 10)
        state, spawned = sibling.status.state, len(started.procs) - before
        await sibling.stop()
        return state, spawned
    assert asyncio.run(go(False)) == (ovs.STARTING, 1)                    # one more start, after the cooldown
    assert asyncio.run(go(True)) == (ovs.YIELDED, 0)                       # pressure rose again: it stays down


def test_stopping_with_the_kernel_ends_the_wait_for_a_cooldown(world, started):
    world["policy"]["resume"] = {"cooldown_s": 600, "backoff": 1.0, "max_cooldown_s": 600, "calm_after_s": 1000}

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.on_pressure(PressureTier.CRITICAL)
        await sibling.on_pressure(PressureTier.ELEVATED)
        waiting = sibling._resume
        await asyncio.sleep(0.05)                                          # it is inside its cooldown wait by now
        await sibling.stop()
        await asyncio.sleep(0.05)
        return waiting.done(), waiting.cancelled(), sibling._resume, len(started.procs)
    assert asyncio.run(go()) == (True, True, None, 1)


def test_a_refused_start_with_no_yield_behind_it_is_retried_at_once_when_pressure_eases(world, started):
    world["policy"]["resume"] = dict(RESUME)
    world["broker"] = Broker(grants=False)
    sibling = ovs.OvSibling(spawner=started, clock=Clock())

    async def go():
        await sibling.bring_up()
        world["broker"].grants = True
        await sibling.on_pressure(PressureTier.ELEVATED)
        return sibling.status.state, sibling._resume
    assert asyncio.run(go()) == (ovs.STARTING, None)
    asyncio.run(sibling.stop())


# -- its footprint is measured ---------------------------------------------------------------------------------

FAMILY = ("import subprocess, sys, time; "
          "child = subprocess.Popen([sys.executable, '-c', 'x = bytearray(60_000_000); import time; time.sleep(60)']); "
          "print('up', flush=True); time.sleep(60)")


def test_the_tree_is_the_process_and_everything_it_started(tmp_path):
    import psutil
    parent = subprocess.Popen([sys.executable, "-c", FAMILY], stdout=subprocess.PIPE, text=True)
    try:
        assert parent.stdout.readline().strip() == "up"
        for _ in range(200):
            kids = psutil.Process(parent.pid).children(recursive=True)
            if kids and kids[0].memory_info().rss > 50_000_000:
                break
            __import__("time").sleep(0.05)
        alone = psutil.Process(parent.pid).memory_info().rss
        whole = ovs.tree_rss(parent.pid)
        assert whole is not None and whole >= alone + 50_000_000
    finally:
        for proc in psutil.Process(parent.pid).children(recursive=True):
            proc.kill()
        parent.kill()
        parent.wait()
    assert ovs.tree_rss(parent.pid) is None and ovs.tree_rss(-1) is None


def test_a_runs_peak_is_kept_private_and_read_back_and_anything_else_is_no_peak(tmp_path):
    import stat
    path = tmp_path / "a" / "b" / "footprint.json"
    assert ovs.last_peak(path) is None
    ovs.keep_peak(1_234_567, path)
    assert ovs.last_peak(path) == 1_234_567 and stat.S_IMODE(path.stat().st_mode) == 0o600
    ovs.keep_peak(99, path)
    assert ovs.last_peak(path) == 99 and [p.name for p in path.parent.iterdir()] == ["footprint.json"]
    for bad in ("not json", '{"peak_bytes": "big"}', '{"peak_bytes": true}', '{"peak_bytes": 0}', '{"peak_bytes": -5}',
                "[1]", "{}"):
        path.write_text(bad)
        assert ovs.last_peak(path) is None
    ovs.keep_peak(5, tmp_path / "a" / "b" / "footprint.json" / "under-a-file")          # cannot be written: no raise


def test_the_default_footprint_is_in_the_data_folder(monkeypatch):
    from backend.core.state_dirs import get as state_dirs
    monkeypatch.undo()
    assert ovs.footprint_path() == state_dirs().data_dir / "ov_sibling" / "footprint.json"


def test_a_measured_run_decides_what_the_next_start_asks_for(world, started):
    ovs.keep_peak(1000 * 1024 * 1024)
    sibling = ovs.OvSibling(spawner=started)
    status = asyncio.run(sibling.bring_up())
    assert world["broker"].asked[0][1] == int(1000 * 1024 * 1024 * 1.25)
    assert "1250 MB granted (its last run's peak with headroom)" in status.detail
    assert world["broker"].given[0].events == [("commit", int(1000 * 1024 * 1024 * 1.25))]
    asyncio.run(sibling.stop())


def test_a_refusal_names_what_was_asked_and_on_what_basis(world, started):
    ovs.keep_peak(2000 * 1024 * 1024)
    world["broker"] = Broker(grants=False)
    status = asyncio.run(ovs.OvSibling(spawner=started).bring_up())
    assert status.detail.startswith("the memory authority refused 2500 MB (its last run's peak with headroom)")


class LeasedGrant(Grant):
    def __init__(self, granted: int) -> None:
        super().__init__()
        self.granted_bytes, self.lease_id = granted, "lease-1"


class AmendingBroker(Broker):
    def __init__(self, granted: int) -> None:
        super().__init__()
        self.granted, self.amended = granted, []                           # type: ignore[var-annotated]

    async def request(self, component, wanted, priority, phase, *, ttl_seconds):
        self.given.append(LeasedGrant(self.granted))
        return self.given[-1]

    async def amend_lease_bytes(self, lease_id: str, new_bytes: int) -> None:
        self.amended.append((lease_id, new_bytes))
        self.given[-1].granted_bytes = new_bytes


def test_a_new_peak_is_kept_and_a_tree_above_its_grant_is_told_to_the_authority(world, started, monkeypatch, caplog):
    world["broker"] = AmendingBroker(granted=500)
    readings = iter([400, 900, 700, 950])
    monkeypatch.setattr(ovs, "tree_rss", lambda pid: next(readings))

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        out = [await sibling.measure(), ovs.last_peak(), list(world["broker"].amended)]
        out += [await sibling.measure(), ovs.last_peak(), list(world["broker"].amended)]
        out += [await sibling.measure(), ovs.last_peak(), list(world["broker"].amended)]
        out += [await sibling.measure(), ovs.last_peak(), list(world["broker"].amended)]
        monkeypatch.setattr(ovs, "tree_rss", lambda pid: None)
        out.append(await sibling.measure())
        await sibling.stop()
        out.append(await sibling.measure())
        return out
    with caplog.at_level("INFO", logger=ovs.logger.name):
        out = asyncio.run(go())
    assert out[0:3] == [400, 400, []]                                      # under its grant: kept, nothing to tell
    assert out[3:6] == [900, 900, [("lease-1", 900)]]                      # outgrew it: told
    assert out[6:9] == [700, 900, [("lease-1", 900)]]                      # smaller than the peak: nothing changes
    assert out[9:12] == [950, 950, [("lease-1", 900), ("lease-1", 950)]]
    assert out[12] is None and out[13] is None                             # unreadable; not running
    assert caplog.text.count("more than the") == 2


def test_it_is_measured_when_the_authority_speaks_when_it_serves_and_before_it_goes(world, started, monkeypatch):
    calls: List[str] = []

    async def go():
        sibling = ovs.OvSibling(spawner=started)

        async def measure():
            calls.append(sibling.status.state)
            return 1
        monkeypatch.setattr(sibling, "measure", measure)
        world["serves"] = True
        await sibling.bring_up()
        await sibling._cockpit
        await sibling.on_pressure(PressureTier.ELEVATED)                   # nothing to do: say what it holds
        await sibling.on_pressure(PressureTier.CRITICAL)                   # measured, then stopped
        await sibling.bring_up()
        await sibling._cockpit
        await sibling.stop()
    asyncio.run(go())
    assert calls == [ovs.STARTING, ovs.STARTING, ovs.STARTING, ovs.STARTING, ovs.STARTING]


def test_a_broken_measurement_never_reaches_the_caller(world, started, monkeypatch):
    def broken(pid):
        raise RuntimeError("psutil")
    monkeypatch.setattr(ovs, "tree_rss", broken)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        held = await sibling.measure()
        await sibling.on_pressure(PressureTier.ELEVATED)
        state = sibling.status.state
        await sibling.stop()
        return held, state
    assert asyncio.run(go()) == (None, ovs.STARTING)


# -- what mutation testing showed was unpinned ---------------------------------------------------------------

DEEP = ("import subprocess, sys, time; "
        "mid = subprocess.Popen([sys.executable, '-c', \"import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', 'x = bytearray(60_000_000); import time; time.sleep(60)']); "
        "time.sleep(60)\"]); print('up', flush=True); time.sleep(60)")


def test_the_tree_reaches_what_its_children_started_too():
    import psutil
    parent = subprocess.Popen([sys.executable, "-c", DEEP], stdout=subprocess.PIPE, text=True)
    try:
        assert parent.stdout.readline().strip() == "up"
        for _ in range(300):
            family = psutil.Process(parent.pid).children(recursive=True)
            if len(family) == 2 and max(p.memory_info().rss for p in family) > 50_000_000:
                break
            __import__("time").sleep(0.05)
        near = sum(p.memory_info().rss for p in [psutil.Process(parent.pid), *psutil.Process(parent.pid).children()])
        assert ovs.tree_rss(parent.pid) >= near + 50_000_000               # the grandchild holds the memory
    finally:
        for proc in psutil.Process(parent.pid).children(recursive=True):
            proc.kill()
        parent.kill()
        parent.wait()


def test_headroom_of_exactly_one_holds_and_a_new_sibling_has_measured_nothing(world):
    world["policy"]["footprint"] = {"headroom": 1, "quantile": 1, "samples": 1}
    assert ovs.policy()["headroom"] == 1.0
    fresh = ovs.OvSibling()
    assert (fresh._last_tier, fresh._peak, fresh._posture, fresh._yields, fresh._resume) == (None, 0, {}, [], None)


def test_a_peak_that_cannot_be_put_in_place_leaves_no_temporary_file(tmp_path, monkeypatch):
    path = tmp_path / "footprint.json"
    ovs.keep_peak(7, path)

    def refused(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(ovs.os, "replace", refused)
    ovs.keep_peak(9, path)                                                 # never raises
    assert ovs.last_peak(path) == 7 and [p.name for p in tmp_path.iterdir()] == ["footprint.json"]


def test_a_tree_exactly_at_its_grant_is_not_told_to_the_authority(world, started, monkeypatch):
    world["broker"] = AmendingBroker(granted=500)
    monkeypatch.setattr(ovs, "tree_rss", lambda pid: 500)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        held = await sibling.measure()
        await sibling.stop()
        return held
    assert asyncio.run(go()) == 500 and world["broker"].amended == []


# -- the power authority: the Mac must be spared (core.power_leases) ----------------------------------------------

def test_when_the_mac_must_be_spared_it_is_stopped_and_comes_back_when_that_ends(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        first = started.procs[0]
        await sibling.on_power("Low Power Mode is on")
        yielded = sibling.status
        gone = first.wait(timeout=10) is not None
        await sibling.on_power("Low Power Mode is on")                     # said again: nothing more
        await sibling.on_power("")
        return yielded, gone, sibling.status
    yielded, gone, back = asyncio.run(go())
    assert gone and yielded.state == ovs.YIELDED
    assert yielded.detail == "the Mac must be spared (Low Power Mode is on): stopped, back when that ends"
    assert back.state == ovs.STARTING and len(started.procs) == 2
    asyncio.run(sibling.stop())


def test_while_the_mac_must_be_spared_neither_a_start_nor_easing_memory_brings_it_up(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.on_power("the battery is at 15%")
        refused = await sibling.bring_up()
        await sibling.on_pressure(PressureTier.CRITICAL)
        await sibling.on_pressure(PressureTier.ELEVATED)                    # memory eased: power has not
        still = sibling.status.state
        await sibling.on_power("")
        return refused, still, sibling.status.state
    refused, still, back = asyncio.run(go())
    assert refused.state == ovs.NOT_STARTED
    assert refused.detail == "not while the Mac must be spared (the battery is at 15%); started when that ends"
    assert still == ovs.NOT_STARTED and back == ovs.STARTING and len(started.procs) == 1
    asyncio.run(sibling.stop())


def test_power_easing_while_memory_is_still_high_leaves_it_down(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        await sibling.on_pressure(PressureTier.CRITICAL)                   # down for memory
        await sibling.on_power("the Mac is running hot (thermal state serious)")
        await sibling.on_power("")                                          # power eased, memory has not
        return sibling.status.state, len(started.procs)
    assert asyncio.run(go()) == (ovs.YIELDED, 1)
    asyncio.run(sibling.stop())


def test_a_cooldown_resume_waits_for_power_too(world, started):
    world["policy"]["resume"] = {"cooldown_s": 0.2, "backoff": 1.0, "max_cooldown_s": 0.2, "calm_after_s": 1000}

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.on_pressure(PressureTier.CRITICAL)
        await sibling.on_pressure(PressureTier.ELEVATED)
        waiting = sibling._resume
        await sibling.on_power("Low Power Mode is on")                     # spared before the cooldown ends
        await asyncio.wait_for(waiting, 10)
        state, spawned = sibling.status.state, len(started.procs)
        await sibling.stop()
        return state, spawned
    assert asyncio.run(go()) == (ovs.YIELDED, 1)


def test_power_handling_never_raises(world, started, monkeypatch):
    sibling = ovs.OvSibling(spawner=started)

    def broken():
        raise RuntimeError("policy")
    monkeypatch.setattr(ovs, "policy", broken)
    asyncio.run(sibling.on_power("Low Power Mode is on"))
    assert sibling._spared == "Low Power Mode is on"


def test_memory_easing_while_the_mac_must_be_spared_leaves_a_yielded_o_v_as_it_is(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        await sibling.on_power("Low Power Mode is on")
        before = sibling.status
        await sibling.on_pressure(PressureTier.ELEVATED)                    # memory is fine: power is not
        return before, sibling.status, len(started.procs)
    before, after, spawned = asyncio.run(go())
    assert after == before and after.state == ovs.YIELDED and spawned == 1
    asyncio.run(sibling.stop())


def test_a_power_yield_counts_toward_the_cooldown(world, started):
    world["policy"]["resume"] = {"cooldown_s": 600, "backoff": 1.0, "max_cooldown_s": 600, "calm_after_s": 1000}

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.on_power("the battery is at 18%")
        await sibling.on_power("")                                          # eased at once: the cooldown still holds
        state, waiting, spawned = sibling.status.state, sibling._resume, len(started.procs)
        await sibling.stop()
        return state, waiting is not None, spawned
    assert asyncio.run(go()) == (ovs.YIELDED, True, 1)


# -- once the kernel is shutting down, nothing starts O+V ---------------------------------------------------------
# 2026-12-27 12:57 run: 20 ms after the kernel's "Shutdown complete" a new O+V was started (a word from the
# power authority arrived after the stop), and it lived until its tether ended it, 25 s after the kernel.

def test_once_the_kernel_stopped_it_nothing_starts_it_again(world, started):
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        await sibling.stop()
        await sibling.on_power("Low Power Mode is on", "low_power_mode")
        await sibling.on_power("")
        await sibling.on_admission("a grant was returned")
        await sibling.on_pressure(PressureTier.ELEVATED)
        return await sibling.bring_up()
    after = asyncio.run(go())
    assert len(started.procs) == 1, "an O+V was started after the kernel stopped it"
    assert after.state == ovs.NOT_STARTED and after.detail == "not started: the kernel is shutting down (stopped)"


def test_a_shutdown_that_begins_vetoes_every_later_start(world, started):
    """The barrier is raised when the shutdown BEGINS (the kernel's gate), before O+V's own stop is reached."""
    sibling = ovs.OvSibling(spawner=started)
    ovs.refuse_starts("SIGHUP")
    refused = asyncio.run(sibling.bring_up())
    born_later = asyncio.run(ovs.OvSibling(spawner=started).bring_up())
    assert started.procs == [] and world["broker"].asked == []
    assert refused.detail == born_later.detail == "not started: the kernel is shutting down (SIGHUP)"


def test_a_start_under_way_when_the_shutdown_begins_is_undone(world, started):
    """The memory authority is being asked when the shutdown begins: the grant goes back, nothing is spawned."""
    gates: Dict[str, asyncio.Event] = {}

    class SlowBroker(Broker):
        async def request(self, *a, **k):
            grant = await super().request(*a, **k)
            gates["reached"].set()
            await gates["release"].wait()
            return grant

    async def go():
        gates["reached"], gates["release"] = asyncio.Event(), asyncio.Event()
        reached, release = gates["reached"], gates["release"]
        world["broker"] = SlowBroker()
        sibling = ovs.OvSibling(spawner=started)
        task = asyncio.ensure_future(sibling.bring_up())
        await reached.wait()
        ovs.refuse_starts("SIGTERM")
        release.set()
        return await task
    status = asyncio.run(go())
    assert started.procs == [], "an O+V was spawned after the shutdown began"
    assert status.state == ovs.NOT_STARTED and "shutting down (SIGTERM)" in status.detail
    assert world["broker"].given[0].events == [("rollback", "the kernel is shutting down")]


def test_the_process_wide_shutdown_token_vetoes_a_start_too(world, started):
    from backend.core.app_lifecycle import LIFECYCLE
    LIFECYCLE.request_shutdown("lifespan shutdown")
    try:
        status = asyncio.run(ovs.OvSibling(spawner=started).bring_up())
    finally:
        LIFECYCLE.reset()
    assert started.procs == [] and status.detail == "not started: the kernel is shutting down (lifespan shutdown)"


# -- a charger that goes in and out does not restart it -------------------------------------------------------------
# 2026-12-27 12:57 run: restarted "for the power" at 13:05:15, 13:06:15 and 13:09:13 as the charger went in and out
# (Low Power Mode is on for battery only), each a full stop and a fresh 2.4-3.0 GB start.

def _observing(world, debounce_s):
    world["policy"]["power"] = {"low_power_mode": "observe", "low_battery": "stop", "hot": "stop"}
    world["policy"]["power_change_debounce_s"] = debounce_s


def test_a_power_change_that_does_not_last_restarts_nothing(world, started):
    _observing(world, 0.3)
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        for _ in range(3):                                                  # out, in, out, in ...
            await sibling.on_power("Low Power Mode is on", "low_power_mode")
            await asyncio.sleep(0.05)
            await sibling.on_power("")
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.6)                                            # well past the debounce
        return sibling.status
    status = asyncio.run(go())
    assert len(started.procs) == 1 and started.procs[0].poll() is None, "a charger flip restarted O+V"
    assert status.state == ovs.STARTING
    asyncio.run(sibling.stop())


def test_a_power_change_that_lasts_is_acted_on_once_it_has_held(world, started):
    _observing(world, 0.2)
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        await sibling.on_power("Low Power Mode is on", "low_power_mode")
        at_once = len(started.procs)
        await asyncio.sleep(0.2)
        for _ in range(100):
            if len(started.procs) == 2:
                break
            await asyncio.sleep(0.05)
        return at_once
    at_once = asyncio.run(go())
    assert at_once == 1 and len(started.procs) == 2, "the change that held was not acted on"
    assert "sentinel dormant while the Mac is spared" in sibling.status.detail
    asyncio.run(sibling.stop())


def test_sparing_the_mac_by_stopping_is_never_delayed(world, started):
    _observing(world, 30)
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        await sibling.on_power("the battery is at 9%", "low_battery")
        return sibling.status, started.procs[0].wait(timeout=10) is not None
    status, gone = asyncio.run(go())
    assert gone and status.state == ovs.YIELDED
    asyncio.run(sibling.stop())


def test_switched_off_it_stays_off_whatever_the_power_does(world, started):
    _observing(world, 0)
    world["policy"]["start"] = False
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        first = await sibling.bring_up()
        for word, kind in (("Low Power Mode is on", "low_power_mode"), ("", ""), ("the battery is at 9%", "low_battery"),
                           ("", "")):
            await sibling.on_power(word, kind)
        return first
    first = asyncio.run(go())
    assert started.procs == [] and world["broker"].asked == []
    assert first.detail == "switched off (ov_sibling.start)"


def test_a_pending_power_change_dies_with_the_kernel(world, started):
    _observing(world, 0.2)
    sibling = ovs.OvSibling(spawner=started)

    async def go():
        await sibling.bring_up()
        await sibling.on_power("Low Power Mode is on", "low_power_mode")
        await sibling.stop()
        await asyncio.sleep(0.5)
    asyncio.run(go())
    assert len(started.procs) == 1, "a debounced restart ran after the kernel stopped O+V"


def test_the_debounce_is_declared_and_not_negative(world):
    world["policy"]["power_change_debounce_s"] = -1
    assert ovs.policy() is None
    del world["policy"]["power_change_debounce_s"]
    assert ovs.policy() is None

