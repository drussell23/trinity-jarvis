"""The supervisor's ownership of jarvis-audiod: whether, how, health, stop.

No daemon binary is needed: the spawner and the socket probe are injected,
and a real child process (``sleep``) stands in where an exit code matters.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, List, Optional

import pytest

from backend.audio import mac_audio_daemon as mad
from backend.core.host_topology import AudioEvidence, EngineEvidence, HostRole, TopologyReading


class FakeTopology:
    def __init__(self, role: HostRole, inputs: int = 1, outputs: int = 1) -> None:
        self.reading = TopologyReading(role, "darwin" if "mac" in role.value else "linux", role is HostRole.WSL_ENGINE,
                                       AudioEvidence(True, inputs, outputs, source="test"), EngineEvidence(False))

    async def resolve(self, **_: Any) -> TopologyReading:
        return self.reading


class FakeLink:
    def __init__(self) -> None:
        self.connected = False
        self.shutdowns = 0
        self.stats = type("S", (), {"__dict__": {}})()

    async def start(self) -> None: ...
    async def close(self) -> None: ...

    async def shutdown_daemon(self, reason: str = "") -> bool:
        self.shutdowns += 1
        return True


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_HEALTH_INTERVAL_S", "0.05")
    monkeypatch.setenv("JARVIS_AUDIOD_SUPERVISE_BACKOFF_BASE_S", "0.01")
    monkeypatch.setenv("JARVIS_AUDIOD_SUPERVISE_BACKOFF_CAP_S", "0.02")
    monkeypatch.setenv("JARVIS_OV_AUDIO_BOOT_BUDGET_S", "1")
    monkeypatch.setenv("JARVIS_OV_AUDIO_BACKOFF_BASE_S", "0.05")
    monkeypatch.setenv("JARVIS_AUDIOD_STOP_GRACE_S", "0.5")
    monkeypatch.setenv("JARVIS_AUDIOD_MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("JARVIS_AUDIOD_MODE", "on")
    mad.reset_audio_daemon()


def _sup(role: HostRole = HostRole.MAC_STANDALONE, **kw: Any) -> mad.AudioDaemonSupervisor:
    return mad.AudioDaemonSupervisor(topology=FakeTopology(role, **{k: kw.pop(k) for k in ("inputs", "outputs") if k in kw}),
                                     link=FakeLink(), binary=Path(sys.executable), **kw)


@pytest.mark.parametrize("role,inputs,run", [
    (HostRole.MAC_STANDALONE, 1, True),
    (HostRole.MAC_BODY_WITH_REMOTE_ENGINE, 1, True),
    (HostRole.WSL_ENGINE, 1, False),       # never on the Engine: no devices, and Daniel is Mac-only
    (HostRole.LINUX_HOST, 1, False),
    (HostRole.MAC_STANDALONE, 0, False),   # a Mac with no microphone
])
def test_decision_follows_the_topology(role: HostRole, inputs: int, run: bool) -> None:
    d = asyncio.run(_sup(role, inputs=inputs).decide())
    assert d.run is run, d.reason


def test_mode_off_and_typos_never_open_the_microphone(monkeypatch: pytest.MonkeyPatch) -> None:
    for v in ("off", "0", "false", "onn", "automatic"):
        monkeypatch.setenv("JARVIS_AUDIOD_MODE", v)
        assert mad.daemon_mode() == "off" and asyncio.run(_sup().decide()).run is False


def _install_models() -> None:
    lock = mad.models_lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("{}")


@pytest.mark.parametrize("value", [None, "", "  ", "auto", "AUTO"])
def test_unset_is_auto_a_plain_supervisor_boot_brings_the_daemon_up(monkeypatch: pytest.MonkeyPatch,
                                                                     value: Any) -> None:
    """``python unified_supervisor.py`` with nothing set: the daemon is the
    Mac's voice surface, so it starts wherever what it needs is in evidence
    (it used to need JARVIS_AUDIOD_MODE=on from a launcher script)."""
    if value is None:
        monkeypatch.delenv("JARVIS_AUDIOD_MODE")
    else:
        monkeypatch.setenv("JARVIS_AUDIOD_MODE", value)
    assert mad.daemon_mode() == "auto"
    _install_models()
    d = asyncio.run(_sup().decide())
    assert d.run and "owns the microphone" in d.reason


@pytest.mark.parametrize("role,inputs", [(HostRole.WSL_ENGINE, 1), (HostRole.LINUX_HOST, 1),
                                         (HostRole.MAC_STANDALONE, 0)])
def test_auto_follows_the_topology_like_on(monkeypatch: pytest.MonkeyPatch, role: HostRole, inputs: int) -> None:
    monkeypatch.delenv("JARVIS_AUDIOD_MODE")
    _install_models()
    assert asyncio.run(_sup(role, inputs=inputs).decide()).run is False


def test_auto_never_takes_the_microphone_for_a_daemon_that_cannot_serve_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("JARVIS_AUDIOD_MODE")
    # No model weights: unasked, the Python audio path keeps the microphone...
    s = _sup()
    d = asyncio.run(s.decide())
    assert not d.run and not s.owns_microphone and "setup_audio_models" in d.reason
    # ...where an operator who insists gets the daemon (parked, naming the setup command).
    monkeypatch.setenv("JARVIS_AUDIOD_MODE", "on")
    assert asyncio.run(_sup().decide()).run
    # No binary: the same, said so.
    monkeypatch.delenv("JARVIS_AUDIOD_MODE")
    _install_models()
    monkeypatch.setenv("JARVIS_AUDIOD_BINARY", str(tmp_path / "missing"))
    unbuilt = mad.AudioDaemonSupervisor(topology=FakeTopology(HostRole.MAC_STANDALONE), link=FakeLink())
    d = asyncio.run(unbuilt.decide())
    assert not d.run and not unbuilt.owns_microphone and "not built" in d.reason


def test_an_unbuilt_daemon_is_said_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_BINARY", str(tmp_path / "missing"))
    s = mad.AudioDaemonSupervisor(topology=FakeTopology(HostRole.MAC_STANDALONE), link=FakeLink())
    d = asyncio.run(s.decide())
    assert not d.run and "not built" in d.reason


def _sleeper(seconds: float = 30, code: Optional[int] = None) -> subprocess.Popen:
    if code is None:
        return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])
    return subprocess.Popen([sys.executable, "-c", f"import sys; sys.exit({code})"])


def test_crash_is_restarted_with_backoff_and_adoption_spawns_nothing() -> None:
    async def go() -> None:
        alive = {"v": False}
        spawned: List[subprocess.Popen] = []

        async def probe() -> bool:
            return alive["v"]

        def spawn() -> subprocess.Popen:
            p = _sleeper(0.2)            # "crashes" 0.2 s after starting
            spawned.append(p)
            alive["v"] = True
            asyncio.get_running_loop().call_later(0.2, lambda: alive.__setitem__("v", False))
            return p

        s = _sup(spawn=spawn, probe=probe)
        await s.start()
        await asyncio.sleep(1.0)
        assert len(spawned) >= 2                                   # restarted after the crash
        await s.stop()
        for p in spawned:
            p.wait(timeout=5)

        adopted = _sup(spawn=lambda: pytest.fail("must not spawn"), probe=lambda: _true())
        await adopted.start()
        await asyncio.sleep(0.2)
        assert adopted.owns_microphone
        await adopted.stop()
    asyncio.run(go())


async def _true() -> bool:
    return True


def test_missing_models_park_until_the_store_changes(tmp_path: Path) -> None:
    async def go() -> None:
        spawned: List[subprocess.Popen] = []

        async def probe() -> bool:
            return False

        def spawn() -> subprocess.Popen:
            p = _sleeper(code=78)
            spawned.append(p)
            return p

        s = _sup(spawn=spawn, probe=probe)
        await s.start()
        await asyncio.sleep(1.5)                                  # boot budget + health ticks
        assert s.last_exit == 78 and "setup_audio_models" in s.parked
        n = len(spawned)
        await asyncio.sleep(0.3)
        assert len(spawned) == n                                   # parked: no restart storm
        lock = mad.models_lock_path()
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("{}")
        await asyncio.sleep(1.5)
        assert len(spawned) > n                                    # the store changed: tried again
        await s.stop()
    asyncio.run(go())


def test_crash_loop_breaker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_CRASH_LOOP_LIMIT", "3")

    async def go() -> None:
        spawned: List[Any] = []

        async def probe() -> bool:
            return False

        def spawn() -> subprocess.Popen:
            p = _sleeper(code=1)
            spawned.append(p)
            return p

        s = _sup(spawn=spawn, probe=probe)
        await s.start()
        await asyncio.sleep(5)
        assert "crash loop" in s.parked
        assert len(spawned) <= 3
        await s.stop()
    asyncio.run(go())


def test_stop_asks_then_signals_the_process_it_spawned() -> None:
    async def go() -> None:
        holder: List[subprocess.Popen] = []

        async def probe() -> bool:
            return bool(holder) and holder[0].poll() is None

        def spawn() -> subprocess.Popen:
            holder.append(_sleeper(60))
            return holder[0]

        s = _sup(spawn=spawn, probe=probe)
        s.link.connected = True
        await s.start()
        await asyncio.sleep(1.2)
        t0 = time.monotonic()
        await s.stop()
        proc = holder[0]
        assert proc.poll() is not None                            # SIGTERM after the grace period
        assert s.link.shutdowns == 1                              # asked over the channel first
        assert time.monotonic() - t0 < 5
        assert not s.owns_microphone
    asyncio.run(go())


def test_the_python_audio_bus_stands_down_while_the_daemon_owns_the_mic() -> None:
    from backend.audio import audio_pipeline_bootstrap as boot

    sup = mad.get_audio_daemon()
    sup.decision = mad.Decision(True, "test")
    # Returns before the AudioBus module is even imported.
    assert asyncio.run(boot.start_audio_bus(timeout=0.1)) is None
    assert mad.owns_microphone()
    mad.reset_audio_daemon()
    assert not mad.owns_microphone()
