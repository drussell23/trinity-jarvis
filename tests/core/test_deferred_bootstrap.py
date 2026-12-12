"""A subsystem that can wait is started when the host can afford it
(``backend/core/deferred_bootstrap``): the awareness engines, once memory is
abundant and no voice session is under way."""
from __future__ import annotations

import asyncio
import types
from pathlib import Path
from typing import Any, List, Optional

import pytest

from backend.core import deferred_bootstrap as db

SUPERVISOR = Path(__file__).resolve().parents[2] / "unified_supervisor.py"


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_DEFERRED_BOOT_POLL_S", "0.01")
    monkeypatch.setenv("JARVIS_DEFERRED_BOOT_POLL_MAX_S", "0.02")
    monkeypatch.setenv("JARVIS_DEFERRED_BOOT_SETTLE_S", "0.05")
    monkeypatch.setenv("JARVIS_DEFERRED_BOOT_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("JARVIS_DEFERRED_BOOT_DEEP_SLEEP_S", "0.3")


async def until(cond: Any, seconds: float = 3.0) -> None:
    for _ in range(int(seconds / 0.005)):
        if cond():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition not reached")


class World:
    def __init__(self) -> None:
        self.memory: Optional[str] = "memory thrashing (page-ins 3100/s)"
        self.voice: Optional[str] = None
        self.built = 0
        self.fail = 0

    def mem(self) -> Optional[str]:
        return self.memory

    def talk(self) -> Optional[str]:
        return self.voice

    async def build(self) -> str:
        if self.fail:
            self.fail -= 1
            raise RuntimeError("engine could not start")
        self.built += 1
        return "attached"


def test_it_waits_while_resources_are_constrained_and_starts_once_they_settle() -> None:
    async def go() -> None:
        w = World()
        b = db.DeferredBootstrap("awareness", w.build, conditions=(w.mem, w.talk))
        b.start()
        assert b.start() is b._task                                   # idempotent
        await until(lambda: b.polls >= 4)
        assert w.built == 0 and b.state == db.STATE_WAITING and "thrashing" in b.reason
        # The numbers in a reason change every reading: it is one reason.
        w.memory = "memory thrashing (page-ins 2900/s)"
        await until(lambda: b.deferrals.get("memory thrashing", 0) >= 5)
        assert list(b.deferrals) == ["memory thrashing"]
        # Memory recovers but the operator starts talking: still deferred, for the other reason.
        w.memory, w.voice = None, "voice session active (hearing the user)"
        await until(lambda: "voice session active" in b.deferrals)
        assert w.built == 0
        # Everything clear -- but one clear reading is not "idle": it must hold for the settle period.
        w.voice = None
        await until(lambda: b.state == db.STATE_SETTLING)
        assert w.built == 0
        await until(lambda: b.state == db.STATE_STARTED)
        assert w.built == 1 and b.result == "attached" and b.attempts == 1
        st = b.status()
        assert st["state"] == "started" and st["started_after_s"] > 0 and st["error"] == ""
        await asyncio.sleep(0.1)
        assert w.built == 1                                           # once
    asyncio.run(go())


def test_a_condition_that_returns_before_the_settle_period_ends_starts_the_wait_over() -> None:
    async def go() -> None:
        w = World()
        w.memory = None
        b = db.DeferredBootstrap("awareness", w.build, conditions=(w.mem, w.talk))
        b.start()
        await until(lambda: b.state == db.STATE_SETTLING)
        w.voice = "voice session active (a spoken command is running)"       # interrupted mid-settle
        await until(lambda: b.state == db.STATE_WAITING)
        await asyncio.sleep(0.12)                                             # longer than the settle period
        assert w.built == 0
        await b.stop()
        assert b.state == db.STATE_STOPPED
    asyncio.run(go())


def test_a_failed_start_is_tried_again() -> None:
    async def go() -> None:
        w = World()
        w.memory, w.fail = None, 2
        b = db.DeferredBootstrap("awareness", w.build, conditions=(w.mem,))
        b.start()
        await until(lambda: b.state == db.STATE_STARTED)
        assert b.attempts == 3 and w.built == 1 and b.deep_sleeps == 0
    asyncio.run(go())


def test_repeated_failure_is_deep_sleep_not_a_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    """Five (here three) failed starts used to end the bootstrapper for the
    life of the kernel. On a host whose memory can be spoken for for hours
    that is only "not now": it sleeps, holding and reading nothing, and
    begins again with fresh attempts when nudged or when the long interval
    has passed -- as many times as it takes."""
    async def go() -> None:
        monkeypatch.setenv("JARVIS_DEFERRED_BOOT_DEEP_SLEEP_S", "30")       # only a nudge ends this one
        w = World()
        w.memory, w.fail = None, 3
        b = db.DeferredBootstrap("awareness", w.build, conditions=(w.mem,))
        b.start()
        await until(lambda: b.state == db.STATE_DEEP_SLEEP)
        assert b.attempts == 3 and w.built == 0 and "engine could not start" in b.reason
        polls = b.polls
        await asyncio.sleep(0.15)
        assert b.polls == polls and b.state == db.STATE_DEEP_SLEEP          # asleep: it reads nothing
        b.nudge()                                                            # memory was released
        await until(lambda: b.state == db.STATE_STARTED)
        assert w.built == 1 and b.attempts == 1 and b.deep_sleeps == 1      # a fresh set of attempts

        # No nudge at all: the long interval comes round, again and again.
        monkeypatch.setenv("JARVIS_DEFERRED_BOOT_DEEP_SLEEP_S", "0.05")
        monkeypatch.setenv("JARVIS_DEFERRED_BOOT_POLL_MAX_S", "0.02")
        never = World()
        never.memory, never.fail = None, 7                                   # two full rounds fail, the third starts
        g = db.DeferredBootstrap("awareness", never.build, conditions=(never.mem,))
        g.start()
        await until(lambda: g.state == db.STATE_STARTED, seconds=6)
        assert g.deep_sleeps == 2 and never.built == 1
        assert g.status()["deep_sleeps"] == 2
    asyncio.run(go())


def test_a_nudge_ends_a_long_wait_and_is_safe_from_any_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    async def go() -> None:
        monkeypatch.setenv("JARVIS_DEFERRED_BOOT_POLL_S", "30")              # it would sit here half a minute
        monkeypatch.setenv("JARVIS_DEFERRED_BOOT_POLL_MAX_S", "30")
        monkeypatch.setenv("JARVIS_DEFERRED_BOOT_SETTLE_S", "0")
        w = World()
        b = db.DeferredBootstrap("awareness", w.build, conditions=(w.mem,))
        b.nudge()                                                            # before it runs: nothing to wake
        b.start()
        await until(lambda: b.polls >= 1 and b.state == db.STATE_WAITING)
        w.memory = None
        import threading
        t = threading.Thread(target=b.nudge)                                 # e.g. a detector's own thread
        t.start()
        t.join()
        await until(lambda: b.state == db.STATE_STARTED)
        assert w.built == 1 and b.nudges >= 1
    asyncio.run(go())


def test_memory_release_is_the_thrash_detectors_own_notification(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import memory_quantizer as mq

    class Detector:
        def __init__(self) -> None:
            self.callbacks: List[Any] = []

        def register_thrash_callback(self, cb: Any) -> None:
            self.callbacks.append(cb)

        def unregister_thrash_callback(self, cb: Any) -> None:
            self.callbacks.remove(cb)

    nudged: List[int] = []
    monkeypatch.setattr(mq, "get_memory_quantizer_instance", lambda: None)
    assert db.memory_release(lambda: nudged.append(1)) is None               # no detector yet: asked again later
    d = Detector()
    monkeypatch.setattr(mq, "get_memory_quantizer_instance", lambda: d)
    undo = db.memory_release(lambda: nudged.append(1))
    (cb,) = d.callbacks
    cb("thrashing")
    cb("emergency")
    assert nudged == []                                                      # pressure rising is not a reason to look
    cb("healthy")
    assert nudged == [1]
    undo()
    assert d.callbacks == []

    async def go() -> None:
        # The bootstrapper subscribes as soon as there is a detector, and unsubscribes when it stops.
        late: List[Any] = [None]
        monkeypatch.setattr(mq, "get_memory_quantizer_instance", lambda: late[0])
        w = World()
        b = db.DeferredBootstrap("awareness", w.build, conditions=(w.mem,), wake_sources=(db.memory_release,))
        b.start()
        await until(lambda: b.polls >= 2)
        assert b.status()["wake_sources"] == "0/1 subscribed"
        late[0] = d
        await until(lambda: len(d.callbacks) == 1)
        assert b.status()["wake_sources"] == "1/1 subscribed"
        await b.stop()
        assert d.callbacks == []
    asyncio.run(go())


def test_a_condition_that_cannot_answer_does_not_hold() -> None:
    async def go() -> None:
        def broken() -> Optional[str]:
            raise OSError("vm_stat unavailable")
        w = World()
        b = db.DeferredBootstrap("awareness", w.build, conditions=(broken,))
        b.start()
        await until(lambda: b.polls >= 3)
        assert w.built == 0 and "broken failed (OSError)" in b.reason
        await b.stop()
    asyncio.run(go())


def test_memory_is_abundant_only_when_both_authorities_say_so(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import memory_quantizer as mq
    from backend.core.ouroboros.governance import memory_pressure_gate as mpg

    level = {"v": mpg.PressureLevel.OK}
    monkeypatch.setattr(mpg, "get_default_gate", lambda: types.SimpleNamespace(pressure=lambda: level["v"]))
    q = types.SimpleNamespace(thrash_state="healthy", pagein_rate_ema=12.0)
    monkeypatch.setattr(mq, "get_memory_quantizer_instance", lambda: q)
    assert db.memory_abundant() is None
    for lv in (mpg.PressureLevel.WARN, mpg.PressureLevel.HIGH, mpg.PressureLevel.CRITICAL):
        level["v"] = lv
        assert db.memory_abundant() == f"memory pressure {lv.value}"
    level["v"] = mpg.PressureLevel.OK
    for state in ("thrashing", "emergency"):
        q.thrash_state, q.pagein_rate_ema = state, 3204.0
        assert db.memory_abundant() == f"memory {state} (page-ins 3204/s)"
    monkeypatch.setattr(mq, "get_memory_quantizer_instance", lambda: None)   # no detector yet: the gate alone
    assert db.memory_abundant() is None

    def cannot_look() -> Any:
        raise RuntimeError("no probe")
    monkeypatch.setattr(mpg, "get_default_gate", cannot_look)
    assert db.memory_abundant() == "memory pressure unknown (RuntimeError)"     # unknown is not abundant


def test_a_voice_session_is_what_the_voice_loop_says_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.audio import mac_audio_daemon as mad
    from backend.audio import mac_voice_loop as mvl

    monkeypatch.setattr(mad, "_VOICE_LOOP", None)
    assert mad.voice_session_active() == "" and db.voice_idle() is None          # no daemon: no session

    async def speak(key: str, text: str) -> bool:
        return True

    async def go() -> None:
        loop = mvl.VoiceLoop(speak=speak, processor=object())
        monkeypatch.setattr(mad, "_VOICE_LOOP", loop)
        assert loop.session_active() == "" and db.voice_idle() is None
        await loop.handle("speech_start", {"utterance_id": "u1"})
        assert db.voice_idle() == "voice session active (hearing the user)"
        loop._hearing.clear()
        loop._running.add("audiod-1")
        assert db.voice_idle() == "voice session active (a spoken command is running)"
        loop._running.clear()
        loop._open_followup()
        assert db.voice_idle() == "voice session active (a reply may follow)"
        loop._followup_until = 0.0
        await loop.handle("speech_start", {"utterance_id": "u2"})
        await loop.handle("link_down", {})
        assert db.voice_idle() is None                                           # the daemon went away
    asyncio.run(go())

    monkeypatch.setattr(mad, "_VOICE_LOOP", types.SimpleNamespace(session_active=lambda: 1 / 0))
    assert db.voice_idle() == "voice session active (unknown: ZeroDivisionError)"   # unknown is not idle


class Engine:
    def __init__(self, log: List[str], name: str, fail: bool = False) -> None:
        self.log, self.name, self.fail = log, name, fail

    async def start(self) -> None:
        if self.fail:
            raise RuntimeError(f"{self.name} failed")
        self.log.append(f"start {self.name}")

    async def stop(self) -> None:
        self.log.append(f"stop {self.name}")


def consciousness(running: bool = True) -> Any:
    from backend.core.ouroboros.consciousness.consciousness_service import TrinityConsciousness

    c = TrinityConsciousness.__new__(TrinityConsciousness)
    c._cai = c._sai = c._uae = None
    c._running = running
    return c


def test_awareness_engines_attach_to_a_running_consciousness_as_start_would_have() -> None:
    async def go() -> None:
        log: List[str] = []
        c = consciousness()
        await c.attach_awareness(contextual_awareness=Engine(log, "cai"), situational_awareness=Engine(log, "sai"),
                                 unified_awareness=Engine(log, "uae"))
        assert sorted(log[:2]) == ["start cai", "start sai"] and log[2] == "start uae"     # UAE fuses the other two
        assert c._cai is not None and c._uae is not None
        with pytest.raises(RuntimeError):
            await c.attach_awareness(contextual_awareness=Engine(log, "again"))            # never replaced

        # One that fails to start: none is kept, those started are stopped, and it may be tried again.
        log.clear()
        d = consciousness()
        with pytest.raises(RuntimeError):
            await d.attach_awareness(contextual_awareness=Engine(log, "cai"), situational_awareness=Engine(log, "sai"),
                                     unified_awareness=Engine(log, "uae", fail=True))
        assert d._cai is None and d._sai is None and d._uae is None and "stop cai" in log and "stop sai" in log
        await d.attach_awareness(contextual_awareness=Engine(log, "cai2"))
        assert d._cai is not None

        # Not running yet: kept for start() to start with everything else.
        log.clear()
        e = consciousness(running=False)
        await e.attach_awareness(contextual_awareness=Engine(log, "cai"))
        assert log == [] and e._cai is not None
    asyncio.run(go())


def test_the_kernel_defers_the_awareness_engines_and_names_their_directory_correctly() -> None:
    text = SUPERVISOR.read_text(errors="replace")
    assert "_c_persist_dir," not in text and text.count("persistence_dir=_c_persistence,") == 3
    zone = text[text.index("# ---- Zone 6.11b: awareness engines, when affordable ----"):]
    zone = zone[:zone.index("# ---- Zone 6.12")]
    assert "conditions=(memory_abundant, voice_idle)" in zone and "self._awareness_bootstrap.start()" in zone
    assert "wake_sources=(memory_release,)" in zone
    assert "attach_awareness(" in zone
    # Built with none at boot; the watcher is stopped before the consciousness is.
    assert "contextual_awareness=_c_cai," in text and "_c_cai = None" in text
    assert text.index("self._awareness_bootstrap.stop()") < text.index("self._consciousness.stop()")
