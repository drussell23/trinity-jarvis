"""O+V's loop stalls are captured with EVERY thread's stack, and the blocker found is off the loop.

bt-2026-12-03-185656 (``debug.log``): 111 ``[ControlPlaneStarvation]`` events,
the worst 21.2 s. What the session's own evidence shows:

* ``ControlPlaneSnapshot`` is taken ON the loop, after the stall: in every one
  of them the main thread is in ``_capture_thread_frames``, and all but the
  first threads are cut (``truncated_threads=19``).
* ``StallAttribution`` samples the main thread WHILE blocked, and named one
  culprit plainly: 16 samples in a row (11:05:56 to 11:06:43, 71.8 s, the
  longest 13.4 s) in ``web_intelligence_sensor._check_package ->
  group_advisories -> external_telemetry_guard.sanitize_text ->
  egress_redactor.redact_text`` -- advisory text scrubbed on the loop.
* 41 of its 102 samples (98 s, the 21.2 s one among them) found the main
  thread idle in its selector. One thread's stack cannot say what kept it
  from coming back.

So: the kernel's all-thread sampler (``backend/hud/stall_sampler.StallSampler``)
watches O+V's loop too -- the same witness, given this loop's tick and its own
file -- and the advisory scrub runs off the loop.
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from backend.core import stall_ledger
from backend.core.ouroboros.governance import control_plane_watchdog as cpw
from backend.core.ouroboros.governance import stall_attribution as sa
from backend.core.ouroboros.governance.intake.sensors import web_intelligence_sensor as W
from backend.hud import stall_sampler as hs
from tests.governance import test_web_intelligence_sensor as twi

repo = twi.repo


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv("JARVIS_STALL_SAMPLER_TRIGGER_S", "0.25")
    monkeypatch.setenv("JARVIS_STALL_SAMPLER_MIN_GAP_S", "1")
    monkeypatch.delenv("JARVIS_STALL_SAMPLER_ENABLED", raising=False)


def until(said: Callable[[], bool], within: float = 15.0) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if said():
            return True
        time.sleep(0.02)
    return said()


def stacks(text: str) -> Dict[str, str]:
    """A dump's threads: ``0x…`` -> that thread's frames (as faulthandler writes them)."""
    found: Dict[str, List[str]] = {}
    at = None
    for line in text.splitlines():
        if line.startswith(("Thread 0x", "Current thread 0x")):
            at = line.split("0x", 1)[1].split()[0]
            found[at] = []
        elif line.startswith("=====") or not line.strip():
            at = None
        elif at is not None:
            found[at].append(line)
    return {ident: "\n".join(frames) for ident, frames in found.items()}


class Stuck:
    """A thread standing in a function with a name of its own, until let go."""

    def __init__(self) -> None:
        self.entered, self.let_go = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._the_blocking_call_on_the_loop, name="a-loop", daemon=True)

    def _the_blocking_call_on_the_loop(self) -> None:
        self.entered.set()
        self.let_go.wait(30)

    def __enter__(self) -> "Stuck":
        self.thread.start()
        assert self.entered.wait(10)
        return self

    def __exit__(self, *_exc) -> None:
        self.let_go.set()
        self.thread.join(10)


def dumps(path: Path) -> int:
    return path.read_text().count("===== STALL DUMP") if path.exists() else 0


# --------------------------------------------------------------------------- the witness, given another loop
def test_a_stalled_loops_dump_names_its_thread_and_what_it_is_stuck_in(tmp_path):
    out = tmp_path / "logs" / "stalls.log"
    with Stuck() as stuck:
        gone_since = time.monotonic() - 3.0
        sampler = hs.StallSampler(heartbeat=lambda: gone_since, loop_thread=lambda: stuck.thread.ident,
                                  dump_path=lambda: out, keep_in_ledger=False, thread_name="test-stall-sampler")
        assert sampler.start() is True
        try:
            assert until(lambda: out.exists() and "_the_blocking_call_on_the_loop" in out.read_text())
            time.sleep(0.4)                              # several more looks at the same stall
        finally:
            sampler.stop()
    text = out.read_text()
    ident = f"{stuck.thread.ident:016x}"
    assert f"loop thread: Thread 0x{ident}\n" in text    # which of the threads below is the loop's
    by_thread = stacks(text)
    assert "_the_blocking_call_on_the_loop" in by_thread[ident]
    assert [i for i, frames in by_thread.items() if "_the_blocking_call_on_the_loop" in frames] == [ident]
    assert len(by_thread) >= 3                           # every thread: the loop's, this one, the sampler's
    assert dumps(out) == 1                               # one stall, one dump


@pytest.mark.parametrize("loop_thread", [lambda: None, lambda: 1 // 0])
def test_a_loop_whose_thread_is_not_known_is_dumped_all_the_same(tmp_path, loop_thread):
    out = tmp_path / "stalls.log"
    gone_since = time.monotonic() - 3.0
    sampler = hs.StallSampler(heartbeat=lambda: gone_since, loop_thread=loop_thread, dump_path=lambda: out,
                              keep_in_ledger=False)
    assert sampler.start() is True
    assert until(lambda: dumps(out) == 1 and "most recent call first" in out.read_text())
    sampler.stop()
    assert "loop thread:" not in out.read_text() and len(stacks(out.read_text())) >= 2


def test_a_loop_that_keeps_ticking_is_never_dumped(tmp_path):
    out = tmp_path / "stalls.log"
    sampler = hs.StallSampler(heartbeat=time.monotonic, loop_thread=lambda: None, dump_path=lambda: out,
                              keep_in_ledger=False)
    assert sampler.start() is True
    time.sleep(0.6)
    sampler.stop()
    assert dumps(out) == 0


def test_a_loop_that_has_not_ticked_yet_is_not_a_stall(tmp_path):
    out = tmp_path / "stalls.log"
    for silent in (lambda: 0.0, lambda: 1 / 0):          # no tick yet; a tick that cannot be read
        sampler = hs.StallSampler(heartbeat=silent, dump_path=lambda: out, keep_in_ledger=False)
        assert sampler.start() is True
        time.sleep(0.4)
        sampler.stop()
    assert dumps(out) == 0


def test_only_the_kernels_stalls_are_kept_for_its_body_sense(tmp_path, monkeypatch):
    kept: List[float] = []
    monkeypatch.setattr(stall_ledger, "keep_now", lambda **said: kept.append(said["lag_s"]))
    gone_since = time.monotonic() - 3.0
    for keep, out in ((False, tmp_path / "ov.log"), (True, tmp_path / "kernel.log")):
        made = dict(heartbeat=lambda: gone_since, loop_thread=lambda: threading.main_thread().ident,
                    dump_path=lambda out=out: out)
        sampler = hs.StallSampler(keep_in_ledger=False, **made) if not keep else hs.StallSampler(**made)
        assert sampler.start() is True
        assert until(lambda: dumps(out) == 1)
        sampler.stop()
        assert bool(kept) is keep
    assert len(kept) == 1 and kept[0] >= 3.0


def test_the_kernels_own_sampler_still_reads_the_sentinel_and_its_own_file(tmp_path, monkeypatch):
    from backend.hud import loop_sentinel as ls

    class Sentinel:
        _last_tick = time.monotonic() - 3.0
        _loop_thread = threading.main_thread().ident

    out = tmp_path / "loop-stalls.log"
    monkeypatch.setenv(hs.ENV_DUMP_PATH, str(out))
    monkeypatch.setattr(ls, "_SENTINEL", Sentinel())
    monkeypatch.setattr(stall_ledger, "keep_now", lambda **_said: None)
    sampler = hs.StallSampler()
    assert sampler.start() is True
    assert "loop-stall-sampler" in [t.name for t in threading.enumerate()]
    assert until(lambda: dumps(out) == 1)
    sampler.stop()
    assert f"loop thread: Thread 0x{threading.main_thread().ident:016x}\n" in out.read_text()
    assert "test_the_kernels_own_sampler_still_reads_the_sentinel_and_its_own_file" in out.read_text()


# --------------------------------------------------------------------------- wired into O+V
def test_ov_dumps_go_to_its_own_file(monkeypatch, tmp_path):
    monkeypatch.delenv(sa.ENV_DUMP_PATH, raising=False)
    monkeypatch.delenv(hs.ENV_DUMP_PATH, raising=False)
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "logs"))
    assert sa.stall_dump_path() == tmp_path / "logs" / "ov-loop-stalls.log"
    assert sa.stall_dump_path() != hs._dump_path() and hs._dump_path().parent == sa.stall_dump_path().parent
    monkeypatch.setenv(sa.ENV_DUMP_PATH, str(tmp_path / "elsewhere.log"))
    assert sa.stall_dump_path() == tmp_path / "elsewhere.log"


def test_ovs_sampler_watches_the_tick_the_watchdog_gives_the_attributor(monkeypatch, tmp_path):
    out = tmp_path / "ov-loop-stalls.log"
    monkeypatch.setenv(sa.ENV_DUMP_PATH, str(out))
    kept: List[float] = []
    monkeypatch.setattr(stall_ledger, "keep_now", lambda **said: kept.append(said["lag_s"]))
    attributor = sa.StallAttributor()
    sampler = sa.all_thread_sampler(attributor)
    assert sampler.start() is True
    assert "ov-loop-stall-sampler" in [t.name for t in threading.enumerate()]
    try:
        ticking_until = time.monotonic() + 0.6
        while time.monotonic() < ticking_until:          # the loop turns: nothing to capture
            attributor.note_tick()
            time.sleep(0.01)
        assert dumps(out) == 0
        assert until(lambda: dumps(out) == 1)            # ...and then it does not
    finally:
        sampler.stop()
    text = out.read_text()
    main = f"{threading.main_thread().ident:016x}"
    assert f"loop thread: Thread 0x{main}\n" in text
    assert "test_ovs_sampler_watches_the_tick_the_watchdog_gives_the_attributor" in stacks(text)[main]
    assert kept == []                                    # the kernel's ledger is the kernel's


def test_the_process_has_one_such_sampler_on_its_own_attributor(monkeypatch):
    monkeypatch.setattr(sa, "_all_threads", None)
    monkeypatch.setattr(sa, "_default", None)
    first = sa.all_thread_sampler()
    assert first is sa.all_thread_sampler()
    attributor = sa.get_default_attributor()
    assert attributor is sa.get_default_attributor()
    before = first._heartbeat()
    time.sleep(0.01)
    attributor.note_tick()
    assert first._heartbeat() == attributor.last_tick() > before
    assert first._loop_thread() == attributor.loop_thread() == threading.main_thread().ident


class _Armed:
    def __init__(self, fault: bool = False) -> None:
        self.started, self.fault = 0, fault

    def start(self) -> bool:
        self.started += 1
        if self.fault:
            raise RuntimeError("no thread to be had")
        return True


@pytest.mark.parametrize("fault", [False, True])
def test_the_watchdog_arms_it_and_never_dies_of_it(monkeypatch, fault):
    armed = _Armed(fault)
    monkeypatch.setattr(sa, "all_thread_sampler", lambda: armed)

    async def run():
        watchdog = cpw.ControlPlaneWatchdog(interval_s=0.01, threshold_ms=5000.0)
        started = watchdog.start()
        await asyncio.sleep(0.03)
        await watchdog.stop()
        return started

    assert asyncio.run(run()) is True
    assert armed.started == 1


# --------------------------------------------------------------------------- the blocker it found
def _pypi():
    return {"aiohttp/3.13.2": twi._release([twi._row("GHSA-a", ["3.13.4"])]),
            "aiohttp/3.13.4": twi._release([twi._row("GHSA-b", ["3.13.9"])]),
            "aiohttp/3.13.9": twi._release()}


def test_advisory_text_is_scrubbed_off_the_loop(repo, monkeypatch):
    on_loop: List[bool] = []
    real = W.sanitize_text

    async def run():
        loop_thread = threading.get_ident()
        monkeypatch.setattr(W, "sanitize_text", lambda text, most: (
            on_loop.append(threading.get_ident() == loop_thread), real(text, most))[1])
        return await twi._sensor(repo, _pypi(), monkeypatch=monkeypatch).scan_once()

    found = asyncio.run(run())
    # (3.13.4 clears what is installed and has a flaw of its own: the best there is, and not clean.)
    assert [(f.package, f.target_version, f.target_is_clean, [a.ids for a in f.advisories]) for f in found] == [
        ("aiohttp", "3.13.4", False, [("GHSA-a",)])]
    # The installed release's advisories, and each candidate's: every scrub off the loop.
    assert len(on_loop) >= 2 and not any(on_loop)


def test_an_advisory_that_cannot_be_scrubbed_is_never_read_as_no_advisory(repo, monkeypatch):
    def unreadable(_text, _most):
        raise ValueError("this text cannot be scrubbed")

    monkeypatch.setattr(W, "sanitize_text", unreadable)
    sensor = twi._sensor(repo, _pypi(), monkeypatch=monkeypatch)
    with pytest.raises(ValueError, match="cannot be scrubbed"):
        asyncio.run(sensor.scan_once())
