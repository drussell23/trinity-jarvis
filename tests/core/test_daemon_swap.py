"""Moving onto a rebuilt jarvis-audiod: JARVIS's own daemon is never "adopted", and a build that fails its handshake is rolled back.

2026-11-30 (live): the daemon was rebuilt at 19:05 (618 s, beside a voice
session with 281 event-loop stalls) and was never moved onto. Not even
"waits for the session" was logged. A 0.5 s socket probe that missed under
load sent the supervisor through its bring-up, whose own probe then found
the daemon answering ("already_live"), and the supervisor marked its OWN
running daemon as adopted. An adopted daemon is never moved onto a new build.

Every process here is a ``sleep`` (or ``true``) stand-in; the link, the probe,
the build cache and the voice session are fakes.
"""
from __future__ import annotations

import asyncio
import logging
import subprocess
import time
import types
from pathlib import Path
from typing import Any, List

import pytest

from backend.audio import mac_audio_daemon as mad
from backend.core import native_build as nb
from backend.core import policy_file
from tests.core.test_background_build import _Topology, _past


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for name, value in {"JARVIS_AUDIOD_HEALTH_INTERVAL_S": "0.02", "JARVIS_AUDIOD_SUPERVISE_BACKOFF_BASE_S": "0.01",
                        "JARVIS_AUDIOD_SUPERVISE_BACKOFF_CAP_S": "0.02", "JARVIS_AUDIOD_STOP_GRACE_S": "0.3"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mad, "voice_session_active", lambda: "")
    real = policy_file.section
    holder = {"audio_daemon_swap": {"handshake_s": 0.4}}
    monkeypatch.setattr(policy_file, "section", lambda name: holder[name] if name in holder else real(name))
    return holder


class Link:
    """The authenticated link: it attaches to a daemon that can pass its
    handshake (``daemons[-1].shakes``)."""

    def __init__(self) -> None:
        self.stats = types.SimpleNamespace(connects=0)
        self.connected = True
        self.shut: List[str] = []

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def shutdown_daemon(self, why: str) -> None:
        self.shut.append(why)


class Plane:
    """The daemons started, each a real child process: ``sleep`` serves,
    ``true`` exits at once. *shakes*: whether the link authenticates to it."""

    def __init__(self, link: Link) -> None:
        self.link = link
        self.procs: List[subprocess.Popen] = []
        self.next_exits = False
        self.next_shakes = True
        self.miss_probes = 0

    def spawn(self) -> subprocess.Popen:
        proc = subprocess.Popen(["true"] if self.next_exits else ["sleep", "30"])
        self.procs.append(proc)
        if self.next_shakes and not self.next_exits:
            self.link.stats.connects += 1
        return proc

    async def probe(self) -> bool:
        if self.miss_probes:
            self.miss_probes -= 1
            return False
        return any(p.poll() is None for p in self.procs)

    def end(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()


def supervisor(tmp_path: Path, plane: Plane, *, restore=None, built_from=None, build=None):
    binary = tmp_path / "jarvis-audiod"
    if not binary.exists():
        binary.write_text("#!/bin/sh\n")
        _past(binary)

    async def built() -> nb.BuildResult:
        return nb.BuildResult(True, True, "built")
    sources = {"now": "old-sources"}
    sup = mad.AudioDaemonSupervisor(topology=_Topology(), spawn=plane.spawn, probe=plane.probe, link=plane.link,
                                    binary=binary, offline=True, build=build or built,
                                    built_from=built_from or (lambda: sources["now"]), restore=restore)
    return sup, binary, sources


async def landed(sup, binary: Path) -> None:
    """A newer build has landed while the daemon runs."""
    await sup._building.wait()
    binary.write_text("#!/bin/sh\n# rebuilt\n")
    _past(binary, -60)


# ------------------------------------------------------------------ never "adopting" its own daemon

def test_a_missed_probe_while_its_own_daemon_runs_does_not_make_it_adopted(tmp_path, caplog):
    """The live sequence: spawned, a probe misses under load, the bring-up's
    probe answers -- the daemon is still this supervisor's own, and a newer
    build is moved onto."""
    link = Link()
    plane = Plane(link)
    sup, binary, sources = supervisor(tmp_path, plane)

    async def go():
        caplog.set_level(logging.INFO, logger="JARVIS.MacAudioDaemon")
        try:
            assert (await sup.start()).run
            while not plane.procs:
                await asyncio.sleep(0.01)
            first = plane.procs[0]
            plane.miss_probes = 1                                   # a probe misses under load
            deadline = time.monotonic() + 3
            while "did not answer the probe while it runs" not in caplog.text and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert "did not answer the probe while it runs" in caplog.text
            assert not sup.adopted and sup.proc is first and len(plane.procs) == 1
            sources["now"] = "new-sources"
            await landed(sup, binary)
            deadline = time.monotonic() + 3
            while len(plane.procs) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert len(plane.procs) == 2 and first.poll() is not None    # moved onto the new build
            assert "moved onto the newer jarvis-audiod" in caplog.text
            assert caplog.text.count("did not answer the probe while it runs") == 1
        finally:
            await sup.stop()
            plane.end()
    asyncio.run(go())


@pytest.mark.parametrize("own", ["none", "exited"])
def test_a_daemon_this_supervisor_does_not_run_is_adopted(tmp_path, own):
    link = Link()
    plane = Plane(link)
    plane.procs.append(subprocess.Popen(["sleep", "30"]))           # someone else's, answering
    sup, _binary, _ = supervisor(tmp_path, plane)
    if own == "exited":
        sup.proc = subprocess.Popen(["true"])
        sup.proc.wait()

    async def go():
        assert await sup._bring_up()
        return sup.adopted
    try:
        assert asyncio.run(go()) is True
    finally:
        plane.end()


def test_its_own_running_daemon_is_not_adopted_even_when_already_live(tmp_path):
    link = Link()
    plane = Plane(link)
    sup, _binary, _ = supervisor(tmp_path, plane)
    sup.proc = subprocess.Popen(["sleep", "30"])
    plane.procs.append(sup.proc)
    try:
        assert asyncio.run(sup._bring_up())
        assert sup.adopted is False and len(plane.procs) == 1
    finally:
        plane.end()


# ------------------------------------------------------------------ the handshake, and the rollback

def move(tmp_path, plane, **kw):
    sup, binary, sources = supervisor(tmp_path, plane, **kw)

    async def go():
        sup._do_spawn()                                             # the running daemon, from the old sources
        sources["now"] = "new-sources"
        await landed(sup, binary)
        return await sup._move_to_new_build()
    return sup, go


def test_a_new_build_that_passes_its_handshake_stays(tmp_path):
    link = Link()
    plane = Plane(link)
    restored: List[str] = []
    sup, go = move(tmp_path, plane, restore=lambda s: restored.append(s) or "restored")
    try:
        assert asyncio.run(go()) is True
        assert len(plane.procs) == 2 and plane.procs[0].poll() is not None and plane.procs[1].poll() is None
        assert sup.proc is plane.procs[1] and restored == [] and link.shut == ["a newer build"]
        assert sup._running_sources == "new-sources"
    finally:
        plane.end()


@pytest.mark.parametrize("fault,why", [("exits", "it exited 0"), ("silent", "the link never authenticated to it")])
def test_a_new_build_that_fails_its_handshake_is_rolled_back(tmp_path, caplog, fault, why):
    link = Link()
    plane = Plane(link)
    restored: List[str] = []

    def restore(sources: str) -> str:
        restored.append(sources)
        plane.next_exits, plane.next_shakes = False, True            # the earlier build serves again
        return "built 2.0 h ago from the same sources and toolchain"
    sup, go = move(tmp_path, plane, restore=restore)
    plane.next_exits, plane.next_shakes = (fault == "exits"), False
    caplog.set_level(logging.INFO, logger="JARVIS.MacAudioDaemon")
    try:
        assert asyncio.run(go()) is True
        assert restored == ["old-sources"]                          # what the running daemon was built from
        assert len(plane.procs) == 3 and plane.procs[1].poll() is not None and plane.procs[2].poll() is None
        assert sup.proc is plane.procs[2]
        assert f"did not pass its handshake within 0 s ({why}); rolling back" in caplog.text
        assert "rolled back to the earlier jarvis-audiod (built 2.0 h ago" in caplog.text
        assert "the earlier jarvis-audiod is back" in caplog.text
        assert link.shut == ["a newer build", "it did not pass its handshake"]
    finally:
        plane.end()


def test_with_nothing_in_the_cache_the_failure_is_said_and_left_to_the_restarts(tmp_path, caplog):
    link = Link()
    plane = Plane(link)
    sup, go = move(tmp_path, plane, restore=lambda s: "")
    plane.next_exits = True
    caplog.set_level(logging.INFO, logger="JARVIS.MacAudioDaemon")
    try:
        assert asyncio.run(go()) is True
        assert "no earlier jarvis-audiod to roll back to" in caplog.text and sup.proc is None
        assert len(plane.procs) == 2
    finally:
        plane.end()


def test_an_earlier_build_that_fails_too_is_said(tmp_path, caplog):
    link = Link()
    plane = Plane(link)
    sup, go = move(tmp_path, plane, restore=lambda s: "restored")
    plane.next_exits = True
    caplog.set_level(logging.INFO, logger="JARVIS.MacAudioDaemon")
    try:
        assert asyncio.run(go()) is True
        assert "the earlier jarvis-audiod did not pass its handshake either (it exited 0)" in caplog.text
    finally:
        plane.end()


def test_without_the_sources_it_was_built_from_nothing_is_restored(tmp_path, caplog):
    link = Link()
    plane = Plane(link)
    asked: List[str] = []
    sup, go = move(tmp_path, plane, restore=lambda s: asked.append(s) or "x", built_from=lambda: "")
    plane.next_exits = True
    try:
        assert asyncio.run(go()) is True
        assert asked == [] and sup.proc is None
    finally:
        plane.end()


def test_a_daemon_that_never_comes_up_on_its_socket_fails_its_handshake(tmp_path, caplog):
    link = Link()
    plane = Plane(link)
    sup, go = move(tmp_path, plane, restore=lambda s: "")

    async def never() -> bool:
        return False
    sup._bring_up = lambda: never()                                   # type: ignore[assignment]
    caplog.set_level(logging.INFO, logger="JARVIS.MacAudioDaemon")
    try:
        assert asyncio.run(go()) is True
        assert "(it did not come up on its socket); rolling back" in caplog.text
    finally:
        plane.end()


@pytest.mark.parametrize("section", [None, {}, {"handshake_s": 0}, {"handshake_s": "x"}])
def test_without_a_handshake_time_a_newer_build_stays_unused(tmp_path, caplog, fast, section):
    fast["audio_daemon_swap"] = section
    link = Link()
    plane = Plane(link)
    sup, go = move(tmp_path, plane)
    caplog.set_level(logging.INFO, logger="JARVIS.MacAudioDaemon")
    try:
        assert asyncio.run(go()) is False
        assert len(plane.procs) == 1 and plane.procs[0].poll() is None and link.shut == []
        assert "has landed, and stays unused" in caplog.text
        assert asyncio.run(sup._move_to_new_build()) is False
        assert caplog.text.count("stays unused") == 1                 # said once
    finally:
        plane.end()


def test_the_shipped_policy_holds(fast):
    fast.pop("audio_daemon_swap")
    assert mad.swap_handshake_s() > 0


# ------------------------------------------------------------------ the sources, and the cache

def test_the_sources_a_daemon_was_built_from_are_read_once_at_spawn(tmp_path):
    plane = Plane(Link())
    sup, _binary, sources = supervisor(tmp_path, plane)
    try:
        sup._do_spawn()
        sources["now"] = "later"
        assert sup._running_sources == "old-sources"
    finally:
        plane.end()


def test_the_sources_come_from_the_native_build_stamp_unless_given(tmp_path, monkeypatch):
    stamped: List[Any] = []
    monkeypatch.setattr(nb, "stamped", lambda artifact: stamped.append(artifact.name) or "abc")
    builder = mad.AudioDaemonSupervisor(topology=_Topology(), link=Link())
    assert builder._sources_built_from() == "abc" and stamped == ["jarvis-audiod"]
    given = mad.AudioDaemonSupervisor(topology=_Topology(), link=Link(), binary=tmp_path / "x")
    assert given._sources_built_from() == ""                           # it does not build what it runs
    injected = mad.AudioDaemonSupervisor(topology=_Topology(), link=Link(), build=lambda: None)
    assert injected._sources_built_from() == ""
    broken = mad.AudioDaemonSupervisor(topology=_Topology(), link=Link(), built_from=lambda: 1 / 0)
    assert broken._sources_built_from() == ""


def test_the_earlier_build_is_restored_from_the_verified_cache(monkeypatch):
    asked: List[Any] = []
    monkeypatch.setattr(nb, "restore_from_cache", lambda artifact, sources: asked.append((artifact.name, sources))
                        or "built 1.0 h ago")
    sup = mad.AudioDaemonSupervisor(topology=_Topology(), link=Link())
    assert sup._restored("old-sources") == "built 1.0 h ago" and asked == [("jarvis-audiod", "old-sources")]
    assert sup._restored("") == "" and len(asked) == 1

    def boom(sources):
        raise OSError("disk")
    assert mad.AudioDaemonSupervisor(topology=_Topology(), link=Link(), restore=boom)._restored("x") == ""


def test_probe_misses_while_the_link_is_up_restart_and_spawn_nothing_and_are_said_once_per_streak(tmp_path, caplog):
    link = Link()
    plane = Plane(link)
    sup, _binary, _ = supervisor(tmp_path, plane)

    async def go():
        caplog.set_level(logging.INFO, logger="JARVIS.MacAudioDaemon")
        try:
            assert (await sup.start()).run
            while not plane.procs:
                await asyncio.sleep(0.01)
            plane.miss_probes = 4                                   # a streak of misses under load
            while plane.miss_probes:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.1)                                # answered again for a while
            assert caplog.text.count("did not answer the probe while it runs") == 1
            plane.miss_probes = 2                                   # a second streak
            while plane.miss_probes:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.1)
            assert caplog.text.count("did not answer the probe while it runs") == 2
            assert len(sup.restarts) == 1 and not sup.adopted       # only the first start; no restart
            assert len(plane.procs) == 1                            # nothing spawned beside it
        finally:
            await sup.stop()
            plane.end()
    asyncio.run(go())


def test_with_the_link_down_too_a_missed_probe_is_a_dead_daemon(tmp_path, caplog):
    """No evidence it serves: the restart path runs as before (and finds it
    answering again: it stays this supervisor's own, not adopted)."""
    link = Link()
    link.connected = False
    plane = Plane(link)
    sup, _binary, _ = supervisor(tmp_path, plane)

    async def go():
        caplog.set_level(logging.INFO, logger="JARVIS.MacAudioDaemon")
        try:
            assert (await sup.start()).run
            while not plane.procs:
                await asyncio.sleep(0.01)
            starts = len(sup.restarts)
            plane.miss_probes = 1
            deadline = time.monotonic() + 3
            while len(sup.restarts) == starts and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert len(sup.restarts) == starts + 1                  # it went through the restart path
            assert not sup.adopted and len(plane.procs) == 1         # still its own; nothing spawned
            assert "did not answer the probe while it runs" not in caplog.text
        finally:
            await sup.stop()
            plane.end()
    asyncio.run(go())


def test_a_new_daemon_that_exits_is_judged_at_once_not_after_the_whole_handshake_time(tmp_path, fast):
    fast["audio_daemon_swap"] = {"handshake_s": 5.0}
    link = Link()
    plane = Plane(link)
    sup, go = move(tmp_path, plane, restore=lambda s: "")
    plane.next_exits = True
    started = time.monotonic()
    try:
        assert asyncio.run(go()) is True
        assert time.monotonic() - started < 3.0
    finally:
        plane.end()


def test_a_second_build_waiting_for_the_same_session_is_said_again(tmp_path, caplog):
    link = Link()
    plane = Plane(link)
    sup, binary, sources = supervisor(tmp_path, plane)
    busy = {"now": "a reply is being spoken"}

    async def go():
        import backend.audio.mac_audio_daemon as m
        m.voice_session_active = lambda: busy["now"]                # type: ignore[assignment]
        caplog.set_level(logging.INFO, logger="JARVIS.MacAudioDaemon")
        sup._do_spawn()
        await landed(sup, binary)
        assert await sup._move_to_new_build() is False              # held for the session: said
        busy["now"] = ""
        assert await sup._move_to_new_build() is True               # moved
        binary.write_text("#!/bin/sh\n# rebuilt again\n")
        _past(binary, -120)
        busy["now"] = "a reply is being spoken"
        assert await sup._move_to_new_build() is False              # the next one, held again: said again
    try:
        asyncio.run(go())
        assert caplog.text.count("it starts when the voice session ends (a reply is being spoken)") == 2
    finally:
        plane.end()
