"""core.frontend_rebuild: hot reload only when asked, told of changes by kqueue, never polling (kernel audit K3)."""
import asyncio
import dataclasses
import logging
import os
import stat
from pathlib import Path

import pytest

from backend.core import file_watch
from backend.core import frontend_rebuild as fr

GOOD = {"sources": ["src", "public", "package.json"], "max_watched_files": 50, "settle_s": 0.01,
        "build_timeout_s": 5, "dev_server_port": 3000}
S = fr.parse(GOOD)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def frontend(tmp_path):
    root = tmp_path / "frontend"
    (root / "src" / "parts").mkdir(parents=True)
    (root / "src" / "node_modules").mkdir()
    (root / "src" / "a.js").write_text("a")
    (root / "src" / "parts" / "b.css").write_text("b")
    (root / "src" / "node_modules" / "dep.js").write_text("x")
    (root / "package.json").write_text("{}")
    return root


@pytest.fixture
def npm(tmp_path, monkeypatch):
    """A stand-in npm (a shell script that only exits or sleeps), reached through shutil.which."""
    def make(body):
        script = tmp_path / "npm"
        script.write_text("#!/bin/sh\n" + body + "\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(fr.shutil, "which", lambda name: str(script) if name == "npm" else None)
        return script
    return make


# ------------------------------------------------------------------ the policy

def test_the_bounds_are_validated():
    assert S == fr.Settings(("src", "public", "package.json"), 50, 0.01, 5.0, 3000)
    for key in GOOD:
        assert fr.parse({k: v for k, v in GOOD.items() if k != key}) is None
    for key, bad in [("sources", []), ("sources", "src"), ("sources", [""]), ("sources", [3]),
                     ("max_watched_files", 0), ("max_watched_files", 2.5), ("max_watched_files", True),
                     ("settle_s", 0), ("settle_s", -1), ("settle_s", "1"), ("build_timeout_s", 0),
                     ("dev_server_port", 0), ("dev_server_port", 65536), ("dev_server_port", 3000.0)]:
        assert fr.parse({**GOOD, key: bad}) is None, (key, bad)
    assert fr.parse({**GOOD, "dev_server_port": 65535}).dev_server_port == 65535
    assert fr.parse(None) is None


def test_the_shipped_policy_holds():
    assert fr.settings() is not None


def test_an_unreadable_policy_gives_no_bounds(monkeypatch):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: (_ for _ in ()).throw(OSError("x")))
    assert fr.settings() is None


def test_hot_reload_is_off_unless_asked_for(monkeypatch):
    import unified_supervisor as us
    field = {f.name: f for f in dataclasses.fields(us.SystemKernelConfig)}["hot_reload_enabled"]
    monkeypatch.delenv("JARVIS_HOT_RELOAD", raising=False)
    assert field.default_factory() is False
    monkeypatch.setenv("JARVIS_HOT_RELOAD", "true")
    assert field.default_factory() is True


# ------------------------------------------------------------------ what is watched

def test_sources_are_the_named_files_and_everything_under_the_named_directories(frontend):
    got = [p.relative_to(frontend).as_posix() for p in fr.sources(frontend, S)]
    assert got == ["package.json", "src/a.js", "src/parts/b.css"]           # node_modules skipped; public absent


# ------------------------------------------------------------------ the dev server, the build

def test_a_listening_dev_server_is_seen_and_a_closed_port_is_not():
    async def go():
        server = await asyncio.start_server(lambda r, w: w.close(), "localhost", 0)
        port = server.sockets[0].getsockname()[1]
        up = await fr.dev_server_running(port)
        server.close()
        await server.wait_closed()
        return up, await fr.dev_server_running(port)
    assert run(go()) == (True, False)


def test_a_dev_server_that_never_answers_is_not_up(monkeypatch):
    async def hang(*args, **kwargs):
        await asyncio.Event().wait()
    monkeypatch.setattr(fr.asyncio, "open_connection", hang)
    assert run(fr.dev_server_running(3000)) is False


def test_a_hung_build_is_killed(frontend, npm, tmp_path):
    """The stand-in writes its own pid, then sleeps; after the timeout it must be gone
    (signal 0 only asks whether that process exists)."""
    pid_file = tmp_path / "pid"
    npm(f"echo $$ > {pid_file}; exec sleep 30")
    assert run(fr.build(frontend, 2)) == (False, "timed out after 2s")
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


def test_a_build_that_succeeds_fails_or_hangs(frontend, npm):
    npm("exit 0")
    assert run(fr.build(frontend, 5)) == (True, "built")
    npm("echo 'broken thing' >&2; exit 3")
    assert run(fr.build(frontend, 5)) == (False, "exit 3: broken thing")
    npm("exec sleep 30")
    assert run(fr.build(frontend, 0.3)) == (False, "timed out after 0s")


def test_a_failure_message_keeps_the_end_of_a_long_error(frontend, npm):
    npm("printf 'x%.0s' $(seq 1 1000) >&2; printf 'END' >&2; exit 1")
    ok, said = run(fr.build(frontend, 5))
    assert not ok and said.endswith("END") and len(said) <= len("exit 1: ") + 300


def test_no_npm_is_said(frontend, monkeypatch):
    monkeypatch.setattr(fr.shutil, "which", lambda name: None)
    assert run(fr.build(frontend, 5)) == (False, "npm is not on PATH")


def test_a_rebuild_defers_to_a_running_dev_server_and_says_a_failure(frontend, npm, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=fr.logger.name)
    async def up(port):
        return True
    monkeypatch.setattr(fr, "dev_server_running", up)
    npm("exit 9")
    assert run(fr.rebuild(frontend, S)) == "the dev server on port 3000 has it (hot module replacement)"
    async def down(port):
        return False
    monkeypatch.setattr(fr, "dev_server_running", down)
    assert run(fr.rebuild(frontend, S)) == "rebuild failed: exit 9: "
    assert caplog.records[-1].levelno == logging.WARNING
    npm("exit 0")
    assert run(fr.rebuild(frontend, S)) == "rebuilt: built" and caplog.records[-1].levelno == logging.INFO


# ------------------------------------------------------------------ when it cannot run

@pytest.mark.parametrize("case", ["no_policy", "no_kqueue", "no_frontend", "too_many"])
def test_it_says_why_it_cannot_run_and_never_polls(frontend, monkeypatch, case, caplog):
    monkeypatch.setattr(fr, "settings", lambda: None if case == "no_policy" else
                        dataclasses.replace(S, max_watched_files=2 if case == "too_many" else 50))
    monkeypatch.setattr(file_watch, "available", lambda: case != "no_kqueue")
    target = frontend.parent / "absent" if case == "no_frontend" else frontend
    got = run(fr.watch(target))
    expected = {"no_policy": "unavailable: the policy's hot_reload section does not hold",
                "no_kqueue": "unavailable: this system cannot be told of file changes (no kqueue); it is never polled",
                "no_frontend": f"unavailable: there is no frontend at {target}",
                "too_many": "unavailable: 3 source files, over max_watched_files (2)"}[case]
    assert got == expected
    assert caplog.records[-1].getMessage() == "[FrontendRebuild] hot reload " + expected


# ------------------------------------------------------------------ the real thing

def _live(frontend, monkeypatch, settings, on_rebuild):
    """Run the hot-reload task on real kqueue. Returns (task factory, waits):
    *waits* gets the number of watched files each time the task waits for a change."""
    monkeypatch.setattr(fr, "settings", lambda: settings)
    waits = asyncio.Queue()
    real = file_watch.wait_readable
    async def wait_readable(watch):
        waits.put_nowait(len(watch.paths))
        await real(watch)
    monkeypatch.setattr(file_watch, "wait_readable", wait_readable)
    monkeypatch.setattr(fr, "rebuild", on_rebuild)
    return waits


@pytest.mark.skipif(not file_watch.available(), reason="needs kqueue")
def test_an_edit_rebuilds_and_a_new_file_is_watched_too(frontend, monkeypatch):
    seen = []
    async def go():
        changed = asyncio.Event()
        async def rebuild(root, s):
            seen.append((root / "src" / "a.js").read_text())
            changed.set()
            return "rebuilt: built"
        waits = _live(frontend, monkeypatch, S, rebuild)
        task = asyncio.ensure_future(fr.watch(frontend))
        assert await asyncio.wait_for(waits.get(), 10) == 3
        assert seen == []                                              # armed, nothing changed: nothing done
        (frontend / "src" / "a.js").write_text("edited")              # in place: same file
        await asyncio.wait_for(changed.wait(), 10)
        changed.clear()
        (frontend / "src" / "parts" / "c.js").write_text("new")
        await asyncio.wait_for(changed.wait(), 10)
        while await asyncio.wait_for(waits.get(), 10) != 4:           # re-pointed over the new set
            pass
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(go())
    assert seen[0] == "edited" and len(seen) >= 2


@pytest.mark.skipif(not file_watch.available(), reason="needs kqueue")
def test_a_file_added_during_a_build_is_built_by_the_next_one(frontend, monkeypatch):
    builds = []
    async def go():
        second = asyncio.Event()
        async def rebuild(root, s):
            builds.append(sorted(p.name for p in (root / "src").iterdir()))
            if len(builds) == 1:
                (root / "src" / "late.js").write_text("while building")
            else:
                second.set()
            return "rebuilt: built"
        waits = _live(frontend, monkeypatch, S, rebuild)
        task = asyncio.ensure_future(fr.watch(frontend))
        await asyncio.wait_for(waits.get(), 10)
        (frontend / "src" / "a.js").write_text("edited")
        await asyncio.wait_for(second.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(go())
    assert "late.js" not in builds[0] and "late.js" in builds[1]


@pytest.mark.skipif(not file_watch.available(), reason="needs kqueue")
def test_sources_growing_past_the_bound_end_hot_reload_and_say_so(frontend, monkeypatch):
    async def go():
        async def rebuild(root, s):
            return "rebuilt: built"
        waits = _live(frontend, monkeypatch, dataclasses.replace(S, max_watched_files=3), rebuild)
        task = asyncio.ensure_future(fr.watch(frontend))
        await asyncio.wait_for(waits.get(), 10)
        (frontend / "src" / "d.js").write_text("one too many")
        return await asyncio.wait_for(task, 10)
    assert run(go()) == "unavailable: the sources grew over max_watched_files (3)"


def test_exactly_the_bound_of_source_files_is_watched(frontend, monkeypatch):
    class Armed(Exception):
        pass
    async def serve(root, s, files):
        raise Armed(len(files))
    monkeypatch.setattr(fr, "settings", lambda: dataclasses.replace(S, max_watched_files=3))
    monkeypatch.setattr(fr, "_serve", serve)
    with pytest.raises(Armed, match="3"):
        run(fr.watch(frontend))


# ------------------------------------------------------------------ the order of one change, with a fake watch

class FakeWatch:
    def __init__(self, files, drains, log):
        self.paths, self._drains, self.log = tuple(files), list(drains), log
    def drain(self):
        self.log.append("drain")
        return self._drains.pop(0) if self._drains else True
    def set_paths(self, paths):
        self.log.append("set_paths")
        self.paths = tuple(paths)


def _fake(monkeypatch, files, drains, log, stop_after_builds):
    watch = FakeWatch(files, drains, log)
    async def wait_readable(w):
        log.append("woken")
    async def close_off_loop(w):
        log.append("closed")
    async def sleep(seconds):
        log.append(("settle", seconds))
    async def rebuild(root, s):
        log.append("rebuild")
        if log.count("rebuild") >= stop_after_builds:
            raise asyncio.CancelledError
        return "rebuilt: built"
    monkeypatch.setattr(file_watch, "FileWatch", lambda paths: watch)
    monkeypatch.setattr(file_watch, "wait_readable", wait_readable)
    monkeypatch.setattr(file_watch, "close_off_loop", close_off_loop)
    monkeypatch.setattr(fr.asyncio, "sleep", sleep)
    monkeypatch.setattr(fr, "rebuild", rebuild)
    monkeypatch.setattr(fr, "sources", lambda root, s: list(files))


def test_a_change_settles_then_takes_what_the_settle_saw_then_builds(frontend, monkeypatch):
    log = []
    files = fr.sources(frontend, S)
    _fake(monkeypatch, files, [True], log, stop_after_builds=1)
    with pytest.raises(asyncio.CancelledError):
        run(fr._serve(frontend, S, files))
    assert log == ["woken", "drain", ("settle", S.settle_s), "drain", "rebuild", "closed"]


def test_a_wake_with_no_events_builds_nothing(frontend, monkeypatch):
    log = []
    files = fr.sources(frontend, S)
    _fake(monkeypatch, files, [False, True], log, stop_after_builds=1)
    with pytest.raises(asyncio.CancelledError):
        run(fr._serve(frontend, S, files))
    assert log[:4] == ["woken", "drain", "woken", "drain"] and log.count("rebuild") == 1


def test_being_unavailable_is_said_at_warning(caplog):
    caplog.set_level(logging.INFO, logger=fr.logger.name)
    assert fr._unavailable("why") == "unavailable: why"
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.WARNING, "[FrontendRebuild] hot reload unavailable: why")]
