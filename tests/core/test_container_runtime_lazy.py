"""Docker starts when a lane asks for it, never because JARVIS booted
(2026-10-19 09:24: boot started Docker Desktop at 88-90 % host RAM, its WSL
integration fell over, and nothing on the boot path ran a container)."""
from __future__ import annotations

import asyncio
import types
from pathlib import Path

import pytest

from backend.core import container_runtime as cr


@pytest.fixture(autouse=True)
def _no_provider():
    cr.register_provider(None)
    yield
    cr.register_provider(None)


def test_boot_does_not_start_docker_unless_configured(monkeypatch):
    monkeypatch.delenv("JARVIS_DOCKER_AUTO_START", raising=False)
    monkeypatch.delenv("DOCKER_AUTO_START", raising=False)
    assert cr.boot_auto_start() is False
    monkeypatch.setenv("JARVIS_DOCKER_AUTO_START", "true")
    assert cr.boot_auto_start() is True
    monkeypatch.setenv("DOCKER_AUTO_START", "false")          # the legacy opt-out still wins
    assert cr.boot_auto_start() is False


def test_a_running_daemon_is_used_without_the_provider(monkeypatch):
    started = []

    async def provider(who):
        started.append(who)
        return True

    async def up(timeout_s=None):
        return True
    monkeypatch.setattr(cr, "daemon_responsive", up)
    cr.register_provider(provider)
    assert asyncio.run(cr.require("runtime sandbox")) is True
    assert started == []


def test_a_stopped_daemon_is_started_for_the_lane_that_asked(monkeypatch):
    started = []

    async def provider(who):
        started.append(who)
        return True

    async def down(timeout_s=None):
        return False
    monkeypatch.setattr(cr, "daemon_responsive", down)
    cr.register_provider(provider)
    assert asyncio.run(cr.require("J-Prime container")) is True
    assert started == ["J-Prime container"]


def test_without_a_provider_nothing_is_started(monkeypatch):
    async def down(timeout_s=None):
        return False
    monkeypatch.setattr(cr, "daemon_responsive", down)
    assert asyncio.run(cr.require("runtime sandbox")) is False


def test_a_failing_provider_is_an_unavailable_runtime_not_a_crash(monkeypatch):
    async def down(timeout_s=None):
        return False

    async def broken(who):
        raise RuntimeError("Docker Desktop.exe missing")
    monkeypatch.setattr(cr, "daemon_responsive", down)
    cr.register_provider(broken)
    assert asyncio.run(cr.require("OpenHands sandbox")) is False


def test_no_docker_binary_is_not_responsive(monkeypatch):
    monkeypatch.setattr(cr, "docker_binary", lambda: None)
    assert asyncio.run(cr.daemon_responsive()) is False


# ------------------------------------------------------- the kernel's manager
def _manager(us, monkeypatch, *, healthy_after_start=True, installed=True):
    monkeypatch.delenv("JARVIS_DOCKER_AUTO_START", raising=False)
    mgr = us.DockerDaemonManager(types.SimpleNamespace(docker_enabled=True))
    calls = {"start": 0}
    state = {"healthy": False}

    async def health():
        up = state["healthy"]
        mgr.health.status = us.DaemonStatus.RUNNING if up else us.DaemonStatus.INSTALLED_NOT_RUNNING
        mgr.health.daemon_responsive = mgr.health.api_accessible = up
        return mgr.health

    async def install():
        return installed

    async def start():
        calls["start"] += 1
        await asyncio.sleep(0.05)
        state["healthy"] = healthy_after_start
        return healthy_after_start

    monkeypatch.setattr(mgr, "_check_daemon_health", health)
    monkeypatch.setattr(mgr, "_check_installation", install)
    monkeypatch.setattr(mgr, "_start_daemon", start)
    return mgr, calls


def test_the_kernel_manager_only_probes_at_boot(monkeypatch):
    import unified_supervisor as us
    mgr, calls = _manager(us, monkeypatch)
    assert mgr.auto_start is False
    assert asyncio.run(mgr.initialize()) is True
    assert calls["start"] == 0


def test_concurrent_requests_share_one_start(monkeypatch):
    import unified_supervisor as us
    mgr, calls = _manager(us, monkeypatch)

    async def main():
        return await asyncio.gather(*(mgr.ensure_running(f"lane-{i}") for i in range(4)))

    assert asyncio.run(main()) == [True] * 4
    assert calls["start"] == 1


def test_a_lazy_start_is_not_reported_as_boot_progress(monkeypatch):
    import unified_supervisor as us
    mgr, _ = _manager(us, monkeypatch)
    seen = []

    async def progress(*args):
        seen.append(args)
    mgr.set_progress_callback(progress)
    assert asyncio.run(mgr.ensure_running("runtime sandbox")) is True
    assert seen == [] and mgr._docker_progress_callback is progress


def test_disabled_or_missing_docker_is_never_started(monkeypatch):
    import unified_supervisor as us
    mgr, calls = _manager(us, monkeypatch, installed=False)
    assert asyncio.run(mgr.ensure_running("runtime sandbox")) is False
    assert calls["start"] == 0
    mgr.enabled = False
    assert asyncio.run(mgr.ensure_running("runtime sandbox")) is False


def test_the_kernel_registers_its_manager_as_the_provider():
    src = Path("unified_supervisor.py").read_text(encoding="utf-8")
    assert "_container_runtime.register_provider(docker_manager.ensure_running)" in src


def test_every_lane_that_runs_containers_asks_first():
    lanes = {
        "backend/core/ouroboros/governance/container_sandbox.py": ['require("runtime sandbox")',
                                                                   'require("runtime sandbox pytest")'],
        "backend/core/supervisor/jarvis_prime_orchestrator.py": ['require("J-Prime container")'],
    }
    for path, calls in lanes.items():
        src = Path(path).read_text(encoding="utf-8")
        for call in calls:
            assert call in src, (path, call)
    hybrid = Path("backend/supervisor/cross_repo_startup_orchestrator.py").read_text(encoding="utf-8")
    start = hybrid.index("async def _check_docker_available(")
    assert "daemon_responsive()" in hybrid[start:start + 900]   # a probe, never a start


def test_an_injected_runner_never_touches_the_runtime(monkeypatch, tmp_path):
    """The sandbox's test seam (docker_run=...) stays hermetic."""
    from backend.core.ouroboros.governance import container_sandbox as cs
    monkeypatch.setattr(cs, "runtime_sandbox_enabled", lambda: True)

    async def boom(requester):
        raise AssertionError("require() must not run with an injected runner")
    monkeypatch.setattr(cr, "require", boom)

    async def runner(argv, timeout, **kw):
        return 0, "ok", ""
    result = asyncio.run(cs.run_in_container("print(1)", worktree=tmp_path, docker_run=runner))
    assert result.returncode == 0
