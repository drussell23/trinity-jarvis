"""backend.core.spawn_seam -- the one place a child process is created.

2026-11-25 22:20:45: Playwright's driver, started at boot, held the loop 1.17 s
forking the kernel ON THE LOOP THREAD (``create_subprocess_exec`` creates the
child with Popen inside the loop's own ``_make_subprocess_transport``). The seam
is the loop: every asyncio child, whoever asks, is created off the loop thread,
measured and recorded. Real children only, and harmless ones (``/usr/bin/true``,
``/bin/echo``, ``/bin/sleep``).
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX children")

from backend.core import owned_process as op  # noqa: E402
from backend.core import spawn_seam as ss  # noqa: E402

TRUE, ECHO, SLEEP = "/usr/bin/true", "/bin/echo", "/bin/sleep"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    op.reset_child_ledger(op.ChildLedger(tmp_path / "children" / "ledger.json"))
    (tmp_path / "children").mkdir()
    ss._SAID.clear()
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {} if name == "spawn" else {})
    yield
    op.reset_child_ledger(None)
    with ss._SPAWNERS_LOCK:
        for name in [n for n in ss._SPAWNERS if n != ss.THREAD]:
            del ss._SPAWNERS[name]
    ss._SAID.clear()


def run_on_kernel_loop(coro_fn):
    loop = ss.KernelEventLoop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro_fn())
    finally:
        asyncio.set_event_loop(None)
        loop.close()


def bound_s() -> float:
    """How long a test waits on something that should happen at once: the
    reap budget (``bounded_subprocess``), never a number of its own."""
    from backend.core.bounded_subprocess import _reap_budget_s, _reap_grace_s
    return _reap_grace_s() + _reap_budget_s()


class Recording:
    """A spawner that records where it ran, around the real thread spawner.
    Gated (``gated=True``): it says it has begun (``entered``) and holds,
    GIL released as a fork that does not hold it, until ``release`` --
    ``released`` says whether the test let it go or the bound ran out."""

    def __init__(self, name: str = "recording", *, gated: bool = False, fail: BaseException = None) -> None:
        self.name, self.gated, self.fail = name, gated, fail
        self.entered, self.release = threading.Event(), threading.Event()
        self.released: List[bool] = []
        self.threads: List[threading.Thread] = []
        self.made: List[subprocess.Popen] = []

    def spawn(self, args, *, shell, stdin, stdout, stderr, bufsize, kwargs):
        self.threads.append(threading.current_thread())
        self.entered.set()
        if self.gated:
            self.released.append(self.release.wait(bound_s()))
        if self.fail is not None:
            raise self.fail
        proc = ss.ThreadSpawner().spawn(args, shell=shell, stdin=stdin, stdout=stdout, stderr=stderr,
                                        bufsize=bufsize, kwargs=kwargs)
        self.made.append(proc)
        return proc

    def end_all(self) -> None:
        for p in self.made:
            if p.returncode is None:
                try:
                    p.kill()
                except ProcessLookupError:
                    pass


def told() -> "tuple[List[ss.SpawnRecord], asyncio.Event, Any]":
    """An observer and the event set (on the loop) once a record is told."""
    seen: List[ss.SpawnRecord] = []
    done = asyncio.Event()

    def observe(rec: ss.SpawnRecord) -> None:
        seen.append(rec)
        done.set()
    return seen, done, observe


class FakeLoop:
    """A loop that only collects what is posted to it (run by the test)."""

    def __init__(self, refuse: bool = False) -> None:
        self.posted: List[Any] = []
        self.refuse = refuse

    def is_closed(self) -> bool:
        return False

    def call_soon_threadsafe(self, cb) -> None:
        if self.refuse:
            raise RuntimeError("Event loop is closed")
        self.posted.append(cb)


def prefer(monkeypatch, name: str, **extra: Any) -> None:
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda n: {"prefer": name, **extra} if n == "spawn" else {})


# ------------------------------------------------------------ what blocks posix_spawn
@pytest.mark.parametrize("kwargs, reasons", [
    ({}, ("close_fds",)),                                   # Popen's default close_fds=True counts
    ({"close_fds": False}, ()),
    ({"close_fds": False, "cwd": "/tmp"}, ("cwd",)),
    ({"close_fds": False, "cwd": None}, ()),
    ({"close_fds": False, "preexec_fn": print}, ("preexec_fn",)),
    ({"close_fds": False, "pass_fds": (3,)}, ("pass_fds",)),
    ({"close_fds": False, "pass_fds": ()}, ()),
    ({"close_fds": False, "umask": 0o22}, ("umask",)),
    ({"close_fds": False, "umask": -1}, ()),
    ({"close_fds": False, "user": "nobody", "group": "nobody", "extra_groups": []},
     ("user", "group", "extra_groups")),
    ({"close_fds": False, "start_new_session": True, "env": {"A": "1"}}, ()),   # posix_spawn has setsid, env
    ({"close_fds": False, "startupinfo": None}, ()),
    ({"close_fds": False, "startupinfo": object()}, ("startupinfo",)),
])
def test_what_keeps_a_pure_posix_spawn_from_making_the_child(kwargs: Mapping[str, Any], reasons) -> None:
    assert ss.posix_spawn_blockers(kwargs) == reasons


# --------------------------------------------------------------------- the policy
def test_the_policy_defaults_to_the_thread_spawner_and_the_sweep() -> None:
    p = ss.policy()
    assert p.prefer == ss.THREAD and p.sweep_at_boot is True


def test_the_shipped_policy_is_the_operators_decision() -> None:
    import yaml
    path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    section = yaml.safe_load(path.read_text())["spawn"]
    assert section == {"prefer": "native_posix_spawn", "sweep_at_boot": True,   # operator, 2026-11-28
                       "policy_hooks": ["backend.core.gcp_spawn_policy:refuses"]}  # operator, 2026-12-06


def test_an_unknown_spawner_is_the_thread_one_and_said_once(monkeypatch, caplog) -> None:
    prefer(monkeypatch, "zygote")
    with caplog.at_level(logging.WARNING, logger="JARVIS.SpawnSeam"):
        assert ss.policy().prefer == ss.THREAD and ss.policy().prefer == ss.THREAD
    assert len([r for r in caplog.records if "not a registered spawner" in r.getMessage()]) == 1


def test_a_registered_spawner_is_chosen_by_name(monkeypatch) -> None:
    rec = Recording("native")
    ss.register_spawner(rec)
    prefer(monkeypatch, "NATIVE ")
    proc = ss.spawn([TRUE])
    assert proc.wait() == 0 and rec.made == [proc]


def test_a_broken_sweep_value_keeps_the_sweep_on_and_says_so(monkeypatch, caplog) -> None:
    prefer(monkeypatch, "thread", sweep_at_boot="maybe")
    with caplog.at_level(logging.WARNING, logger="JARVIS.SpawnSeam"):
        assert ss.policy().sweep_at_boot is True
    assert any("sweep_at_boot" in r.getMessage() for r in caplog.records)


def test_an_unreadable_policy_is_the_thread_spawner_and_the_sweep(monkeypatch, caplog) -> None:
    from backend.core import policy_file

    def broken(name: str) -> Dict[str, Any]:
        raise OSError("no policy file")
    monkeypatch.setattr(policy_file, "section", broken)
    with caplog.at_level(logging.WARNING, logger="JARVIS.SpawnSeam"):
        p = ss.policy()
    assert p == ss.SpawnPolicy() and any("could not be read" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------- the loop is the seam
def test_install_makes_every_new_loop_the_kernels(monkeypatch) -> None:
    before = asyncio.get_event_loop_policy()
    try:
        assert ss.install() and ss.install()                                 # idempotent
        assert isinstance(asyncio.get_event_loop_policy(), ss.KernelLoopPolicy)
        loop = asyncio.new_event_loop()
        try:
            assert isinstance(loop, ss.KernelEventLoop)
        finally:
            loop.close()
    finally:
        asyncio.set_event_loop_policy(before)


def test_an_asyncio_child_is_made_off_the_loop_thread_and_works(monkeypatch) -> None:
    rec = Recording()
    ss.register_spawner(rec)
    prefer(monkeypatch, rec.name)

    async def go():
        proc = await asyncio.create_subprocess_exec(ECHO, "hello", stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate()
        return proc.returncode, out
    code, out = run_on_kernel_loop(go)
    assert code == 0 and out == b"hello\n"
    assert rec.threads and rec.threads[0] is not threading.main_thread()
    import io
    assert not isinstance(rec.made[0].stdout, io.TextIOBase)        # bytes, as CPython's transport makes it


def test_a_slow_spawn_never_holds_the_loop(monkeypatch) -> None:
    # The spawner holds until the LOOP lets it go: were the child made on the
    # loop thread, the loop could not run the release, and the spawner's
    # bound would run out instead.
    rec = Recording(gated=True)
    ss.register_spawner(rec)
    prefer(monkeypatch, rec.name)

    async def go():
        call = asyncio.ensure_future(asyncio.create_subprocess_exec(TRUE))
        while not rec.entered.is_set():
            await asyncio.sleep(0)                                  # the loop keeps running meanwhile
        for _ in range(10):
            await asyncio.sleep(0)
        rec.release.set()
        proc = await call
        return await proc.wait()
    assert run_on_kernel_loop(go) == 0
    assert rec.released == [True], "the loop could not run while the child was made"


def test_a_shell_child_and_stdin_work_through_the_seam() -> None:
    async def go():
        proc = await asyncio.create_subprocess_shell("read x; echo got:$x", stdin=asyncio.subprocess.PIPE,
                                                     stdout=asyncio.subprocess.PIPE)
        out, _ = await proc.communicate(b"42\n")
        return proc.returncode, out
    assert run_on_kernel_loop(go) == (0, b"got:42\n")


def test_playwrights_call_shape_works_and_its_blockers_are_named(monkeypatch, tmp_path) -> None:
    # The driver is started with pipes on all three streams, an env, and a cwd.
    real = ss.spawn

    async def go():
        seen, done, observe = told()

        def observed(*a, **kw):
            kw.setdefault("on_done", observe)
            return real(*a, **kw)
        monkeypatch.setattr(ss, "spawn", observed)
        proc = await asyncio.create_subprocess_exec(
            ECHO, "driver", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env={"PATH": "/usr/bin:/bin"}, cwd=str(tmp_path))
        out, _ = await proc.communicate()
        await asyncio.wait_for(done.wait(), bound_s())
        return out, seen
    out, seen = run_on_kernel_loop(go)
    assert out == b"driver\n"
    [rec] = seen
    assert set(rec.posix_spawn_blockers) == {"cwd", "close_fds"} and rec.program == "echo"
    assert not rec.on_loop_thread and rec.loop_answer_ms is not None and rec.pid


def test_a_child_that_cannot_be_made_raises_as_before() -> None:
    async def go():
        with pytest.raises(FileNotFoundError):
            await asyncio.create_subprocess_exec("/no/such/program-for-the-seam")
        proc = await asyncio.create_subprocess_exec(TRUE)
        return await proc.wait()
    assert run_on_kernel_loop(go) == 0


def test_fifty_children_that_exit_at_once_are_all_adopted_and_reaped() -> None:
    # A child that is gone before the loop adopts it must still be waited for
    # exactly once: the spawner never waits or polls; the watcher does.
    async def go():
        async def one():
            proc = await asyncio.create_subprocess_exec(TRUE)
            return await asyncio.wait_for(proc.wait(), timeout=30)
        return await asyncio.gather(*[one() for _ in range(50)])
    codes = run_on_kernel_loop(go)
    assert codes == [0] * 50
    import psutil
    zombies = [c for c in psutil.Process().children() if c.status() == psutil.STATUS_ZOMBIE]
    assert zombies == []


def cancel_while_made(rec: Recording, *args: str, **kw: Any):
    """Cancel a caller while *rec* (gated) is making its child, then let the
    spawn finish; the cancellation must end within the bound."""
    async def go():
        call = asyncio.ensure_future(asyncio.create_subprocess_exec(*args, **kw))
        await asyncio.get_running_loop().run_in_executor(None, rec.entered.wait, bound_s())
        call.cancel()
        rec.release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(call), bound_s())
    try:
        run_on_kernel_loop(go)
    finally:
        rec.end_all()


def test_a_caller_cancelled_while_the_child_is_made_leaves_no_orphan(monkeypatch) -> None:
    rec = Recording(gated=True)
    ss.register_spawner(rec)
    prefer(monkeypatch, rec.name)
    cancel_while_made(rec, SLEEP, "60", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                      stderr=asyncio.subprocess.PIPE)
    [proc] = rec.made
    assert proc.returncode is not None                     # killed and reaped, not left running
    assert proc.stdin.closed and proc.stdout.closed and proc.stderr.closed
    import psutil
    assert not psutil.pid_exists(proc.pid) or psutil.Process(proc.pid).status() != psutil.STATUS_ZOMBIE


def test_a_caller_cancelled_while_a_spawn_fails_is_cancelled(monkeypatch) -> None:
    rec = Recording(gated=True, fail=FileNotFoundError("no such program"))
    ss.register_spawner(rec)
    prefer(monkeypatch, rec.name)
    cancel_while_made(rec, SLEEP, "60")
    assert rec.made == []


# ----------------------------------------------------------------- the telemetry
def test_each_spawn_is_measured_and_told(monkeypatch, caplog) -> None:
    seen: List[ss.SpawnRecord] = []
    with caplog.at_level(logging.DEBUG, logger="JARVIS.SpawnSeam"):
        proc = ss.spawn([TRUE], on_done=seen.append)
        proc.wait()
    [rec] = seen
    assert rec.spawner == ss.THREAD and rec.program == "true" and rec.pid == proc.pid
    assert rec.wall_ms > 0 and rec.loop_answer_ms is None and rec.rss_mb and rec.rss_mb > 0
    assert rec.posix_spawn_blockers == ("close_fds",) and not rec.owned
    assert any(r.levelno == logging.DEBUG and "spawner=thread program=true" in r.getMessage()
               for r in caplog.records)


def test_a_spawn_the_loop_could_not_answer_in_time_is_a_warning(monkeypatch, caplog) -> None:
    bound = 0.05
    monkeypatch.setattr(ss, "stall_bound_s", lambda: bound)
    rec_spawner = Recording(gated=True)
    ss.register_spawner(rec_spawner)
    prefer(monkeypatch, rec_spawner.name)

    async def go():
        loop = asyncio.get_running_loop()
        seen, done, observe = told()
        worker = loop.run_in_executor(None, lambda: ss.spawn([TRUE], loop=loop, on_done=observe))
        rec_spawner.entered.wait(bound_s())                # the probe is posted; the loop is not free
        held = time.perf_counter()
        while time.perf_counter() - held < 4 * bound:      # the loop itself is held (a GIL holder, say)
            pass
        rec_spawner.release.set()
        proc = await worker
        await asyncio.wait_for(done.wait(), bound_s())
        return proc, seen
    with caplog.at_level(logging.WARNING, logger="JARVIS.SpawnSeam"):
        proc, seen = run_on_kernel_loop(go)
        proc.wait()
    [rec] = seen
    assert rec.loop_answer_ms is not None and rec.loop_answer_ms >= 4 * bound * 1000
    assert any("kept the loop waiting past the stall bound" in r.getMessage() for r in caplog.records)


def test_a_spawn_on_the_loop_thread_is_named_as_such(caplog) -> None:
    seen: List[ss.SpawnRecord] = []

    async def go():
        return ss.spawn([TRUE], on_done=seen.append)
    run_on_kernel_loop(go).wait()
    [rec] = seen
    assert rec.on_loop_thread and "(THE LOOP THREAD)" in rec.describe()


def test_a_failed_spawn_is_told_with_its_error() -> None:
    seen: List[ss.SpawnRecord] = []
    with pytest.raises(FileNotFoundError):
        ss.spawn(["/no/such/program-for-the-seam"], on_done=seen.append)
    [rec] = seen
    assert rec.pid is None and rec.error.startswith("FileNotFoundError")


def test_an_observer_that_fails_never_fails_the_spawn(caplog) -> None:
    def boom(rec):
        raise RuntimeError("observer broke")
    with caplog.at_level(logging.DEBUG, logger="JARVIS.SpawnSeam"):
        proc = ss.spawn([TRUE], on_done=boom)
    assert proc.wait() == 0
    [said] = [r for r in caplog.records if "spawn observer failed" in r.getMessage()]
    assert said.exc_info and said.exc_info[0] is RuntimeError


def test_text_mode_is_the_callers_choice_on_a_direct_spawn() -> None:
    proc = ss.spawn([ECHO, "hi"], stdout=subprocess.PIPE, text=True)
    out, _ = proc.communicate()
    assert out == "hi\n"


# ------------------------------------------------------------------ the ledger
def test_every_child_is_written_down_and_owned_ones_say_so(tmp_path) -> None:
    plain = ss.spawn([SLEEP, "30"])
    with ss.owned("narration say"):
        mine = ss.spawn([SLEEP, "30"], start_new_session=True)
    try:
        records = {r.pid: r for r in op.child_ledger()._load()}
        assert records[plain.pid].owned is False and records[mine.pid].owned is True
        assert records[mine.pid].purpose == "narration say" and records[mine.pid].pgid == mine.pid
        assert records[mine.pid].supervisor_pid == os.getpid()
    finally:
        for p in (plain, mine):
            p.kill()
            p.wait()


def test_the_owned_scope_ends_with_its_block() -> None:
    with ss.owned("x"):
        assert ss._OWNED.get() == "x"
        with ss.owned(""):
            assert ss._OWNED.get() == "owned"
        assert ss._OWNED.get() == "x"
    assert ss._OWNED.get() is None


def test_the_bounded_runner_spawns_through_the_seam_as_owned(monkeypatch) -> None:
    from backend.core import bounded_subprocess as bs
    seen: List[Dict[str, Any]] = []
    real = ss.spawn

    def observed(*a, **kw):
        seen.append({"owned": ss._OWNED.get(), "start_new_session": kw.get("start_new_session")})
        return real(*a, **kw)
    monkeypatch.setattr(ss, "spawn", observed)
    done = bs.run_bounded([ECHO, "x"], timeout=10, breaker=False)
    assert done is not None and done.stdout == b"x\n"
    assert seen == [{"owned": "bounded echo", "start_new_session": True}]


def test_a_spawn_seam_import_loads_what_a_spawn_needs() -> None:
    # Imports run on the spawning thread hold the GIL (the loop waits): what a
    # spawn touches is loaded with the seam itself.
    import ast
    src = (Path(__file__).resolve().parents[2] / "backend/core/spawn_seam.py").read_text()
    spawn_fn = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == "spawn")
    inner = [n for n in ast.walk(spawn_fn) if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert inner == []


# ------------------------------------------------- each part, at its boundary
def test_the_policy_cannot_be_changed_once_read() -> None:
    import dataclasses
    with pytest.raises(dataclasses.FrozenInstanceError):
        ss.SpawnPolicy().prefer = "zygote"  # type: ignore[misc]
    assert ss.SpawnPolicy().sweep_at_boot is True and ss.SpawnPolicy().prefer == ss.THREAD


def test_a_record_starts_unmeasured_and_not_owned() -> None:
    rec = ss.SpawnRecord(spawner="thread", program="true", thread="w", on_loop_thread=False)
    assert rec.wall_ms == 0.0 and rec.loop_answer_ms is None and rec.owned is False and rec.pid is None
    assert not rec.stalled(0.0)


@pytest.mark.parametrize("fields, bound, stalled", [
    ({"loop_answer_ms": 1000.0}, 1.0, False),                       # exactly the bound is not past it
    ({"loop_answer_ms": 1000.5}, 1.0, True),
    ({"on_loop_thread": True, "wall_ms": 2000.0}, 1.0, True),       # no probe: the spawn held the loop itself
    ({"on_loop_thread": False, "wall_ms": 2000.0}, 1.0, False),     # off the loop, unasked: never a stall
])
def test_a_stall_is_past_the_bound(fields, bound, stalled) -> None:
    base = {"spawner": "thread", "program": "true", "thread": "w", "on_loop_thread": False}
    assert ss.SpawnRecord(**{**base, **fields}).stalled(bound) is stalled


def test_a_record_says_everything_it_measured() -> None:
    full = ss.SpawnRecord(spawner="thread", program="say", thread="w", on_loop_thread=False, wall_ms=2.0,
                          loop_answer_ms=3.0, rss_mb=900.0, pid=7, posix_spawn_blockers=("cwd", "close_fds"),
                          owned=True, purpose="narration", error="")
    assert ss.SpawnRecord(spawner="t", program="p", thread="w", on_loop_thread=False,
                          called_from="backend/core/x.py in f").describe().endswith(" from=backend/core/x.py in f")
    assert full.describe() == ("spawner=thread program=say pid=7 thread=w spawn_ms=2.0 loop_answer_ms=3.0 "
                               "rss_mb=900 posix_spawn_blockers=cwd,close_fds owned=True purpose=narration from=-")
    bare = ss.SpawnRecord(spawner="thread", program="x", thread="w", on_loop_thread=False, error="OSError: no")
    assert bare.describe() == ("spawner=thread program=x pid=- thread=w spawn_ms=0.0 loop_answer_ms=- rss_mb=- "
                               "posix_spawn_blockers=none owned=False purpose=- from=- error=OSError: no")


@pytest.mark.parametrize("args, shell, program", [
    ("/bin/sleep 1", False, "sleep"),
    ("/bin/sleep 1", True, "sh -c sleep"),
    (b"/bin/echo x", False, "echo"),
    ([b"/bin/sleep", b"1"], False, "sleep"),
    (["/usr/bin/true"], False, "true"),
    ([], False, "?"),
    (5, False, "?"),
])
def test_the_program_is_named_from_any_argument_shape(args, shell, program) -> None:
    assert ss._program(args, shell) == program


def test_a_probe_answered_before_the_seal_is_counted() -> None:
    loop = FakeLoop()
    probe = ss._LoopProbe(loop)  # type: ignore[arg-type]
    probe.post()
    loop.posted.pop()()                                             # answered while the spawn still runs
    settled: List[int] = []
    probe.seal(lambda: settled.append(1))
    assert settled == [1] and probe.worst_ms() is not None


def test_the_record_waits_for_the_last_probe() -> None:
    loop = FakeLoop()
    probe = ss._LoopProbe(loop)  # type: ignore[arg-type]
    probe.post()
    probe.post()
    settled: List[int] = []
    probe.seal(lambda: settled.append(1))
    first, second = loop.posted
    first()
    assert settled == []
    second()
    assert settled == [1]


def test_a_probe_the_closed_loop_refused_is_not_waited_for() -> None:
    probe = ss._LoopProbe(FakeLoop(refuse=True))  # type: ignore[arg-type]
    probe.post()
    settled: List[int] = []
    probe.seal(lambda: settled.append(1))
    assert settled == [1] and probe.worst_ms() is None


def test_the_loop_is_asked_before_and_after_the_fork_and_never_waited_for(monkeypatch) -> None:
    loop = FakeLoop()
    posted_at_fork: List[int] = []

    class Counting(Recording):
        def spawn(self, *a, **kw):
            posted_at_fork.append(len(loop.posted))
            return super().spawn(*a, **kw)
    ss.register_spawner(Counting("counting"))
    prefer(monkeypatch, "counting")
    seen: List[ss.SpawnRecord] = []
    proc = ss.spawn([TRUE], loop=loop, on_done=seen.append)       # type: ignore[arg-type]
    try:
        assert posted_at_fork == [1] and len(loop.posted) == 2
        assert seen == []                                          # returned without waiting for the loop
        for cb in loop.posted:
            cb()
        [rec] = seen
        assert rec.loop_answer_ms is not None and rec.pid == proc.pid
    finally:
        proc.wait()


class Clock:
    """``time`` for the seam alone: perf_counter advances only when told."""

    def __init__(self) -> None:
        self.now = 100.0

    def perf_counter(self) -> float:
        return self.now


def test_a_failed_spawn_is_measured_too(monkeypatch) -> None:
    clock = Clock()
    monkeypatch.setattr(ss, "time", clock)

    class Slow:
        name = "slow"

        def spawn(self, *a, **kw):
            clock.now += 0.25
            raise PermissionError("denied")
    ss.register_spawner(Slow())  # type: ignore[arg-type]
    prefer(monkeypatch, "slow")
    seen: List[ss.SpawnRecord] = []
    with pytest.raises(PermissionError):
        ss.spawn([TRUE], on_done=seen.append)
    assert seen[0].wall_ms == pytest.approx(250.0) and seen[0].error == "PermissionError: denied"


def test_without_a_stall_bound_a_spawn_is_still_told(monkeypatch, caplog) -> None:
    def none():
        raise RuntimeError("no loop sentinel")
    monkeypatch.setattr(ss, "stall_bound_s", none)
    seen: List[ss.SpawnRecord] = []
    with caplog.at_level(logging.DEBUG, logger="JARVIS.SpawnSeam"):
        proc = ss.spawn([TRUE], on_done=seen.append)
    assert proc.wait() == 0 and len(seen) == 1
    assert any(r.levelno == logging.DEBUG and "program=true" in r.getMessage() for r in caplog.records)


def test_outside_a_loop_the_spawn_is_not_on_the_loop_thread() -> None:
    assert ss._on_loop_thread() is False


def test_without_a_loop_sentinel_the_seam_still_loads() -> None:
    root = Path(__file__).resolve().parents[2]
    code = ("import sys; sys.modules['backend.hud.loop_sentinel'] = None\n"
            "from backend.core import spawn_seam as s\n"
            "assert s._loop_sentinel is None\n"
            "try:\n    s.stall_bound_s()\nexcept RuntimeError:\n    pass\nelse:\n    raise SystemExit('no bound')\n")
    done = subprocess.run([sys.executable, "-c", code], cwd=str(root), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


def test_a_loop_without_child_watching_refuses_as_cpython_does(monkeypatch) -> None:
    class Inactive:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def is_active(self):
            return False
    monkeypatch.setattr(asyncio, "get_child_watcher", lambda: Inactive())
    made: List[Any] = []
    monkeypatch.setattr(ss, "spawn", lambda *a, **kw: made.append(a))

    async def go():
        with pytest.raises(RuntimeError, match="not activated"):
            await asyncio.create_subprocess_exec(TRUE)
    run_on_kernel_loop(go)
    assert made == []


def test_a_caller_cancelled_once_the_child_is_adopted_ends_it_before_going_on(monkeypatch) -> None:
    # CPython's own branch, kept: the waiter is cancelled after the child
    # exists and its transport is connected -- the child is killed and waited
    # for before the cancellation goes on. (CPython's branch can wait only
    # once the transport is connected: a pipe that fails to connect leaves
    # its pending calls unflushed and the wait hangs -- on the stock loop
    # too, measured; unchanged by the seam.)
    rec = Recording()
    ss.register_spawner(rec)
    prefer(monkeypatch, rec.name)
    real = ss._AdoptedTransport._connect_pipes
    exited: List[bool] = []
    calls: List["asyncio.Future"] = []

    async def connected_then_cancelled(self, waiter):
        await real(self, waiter)
        calls[0].cancel()                                           # before the caller resumes
    monkeypatch.setattr(ss._AdoptedTransport, "_connect_pipes", connected_then_cancelled)

    class Watching(asyncio.SubprocessProtocol):
        def process_exited(self) -> None:
            exited.append(True)

    async def go():
        loop = asyncio.get_running_loop()
        calls.append(asyncio.ensure_future(loop.subprocess_exec(Watching, SLEEP, "60", stdin=None, stdout=None,
                                                                stderr=None)))
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(calls[0], bound_s())
        return list(exited)                                         # before anything else could run
    try:
        assert run_on_kernel_loop(go) == [True]                     # ended and reaped, not left running
    finally:
        rec.end_all()


def test_install_where_the_seam_does_not_apply_changes_nothing(monkeypatch) -> None:
    before = asyncio.get_event_loop_policy()
    monkeypatch.setattr(ss.sys, "platform", "win32")
    try:
        assert ss.install() is False and asyncio.get_event_loop_policy() is before
    finally:
        asyncio.set_event_loop_policy(before)


def test_install_twice_keeps_the_first_policy_and_says_so_once(caplog) -> None:
    before = asyncio.get_event_loop_policy()
    try:
        with caplog.at_level(logging.INFO, logger="JARVIS.SpawnSeam"):
            assert ss.install() is True
            first = asyncio.get_event_loop_policy()
            assert ss.install() is True and asyncio.get_event_loop_policy() is first
        assert len([r for r in caplog.records if "installed: every child is created off the loop"
                    in r.getMessage()]) == 1
    finally:
        asyncio.set_event_loop_policy(before)


def test_an_install_that_fails_says_so_and_leaves_the_loop_as_it_was(monkeypatch, caplog) -> None:
    before = asyncio.get_event_loop_policy()

    def refused(policy):
        raise RuntimeError("policy locked")
    monkeypatch.setattr(asyncio, "set_event_loop_policy", refused)
    with caplog.at_level(logging.WARNING, logger="JARVIS.SpawnSeam"):
        assert ss.install() is False
    assert asyncio.get_event_loop_policy() is before
    assert any("not installed (policy locked)" in r.getMessage() for r in caplog.records)


def test_what_the_seam_offers_is_all_there() -> None:
    assert {"spawn", "owned", "install", "policy", "register_spawner", "KernelEventLoop"} <= set(ss.__all__)
    assert all(hasattr(ss, name) for name in ss.__all__)


def test_the_stall_bound_is_the_loop_sentinels_own() -> None:
    from backend.hud import loop_sentinel
    assert ss.stall_bound_s() == float(loop_sentinel.stall_threshold_s()) > 0


def test_an_interrupt_while_the_child_is_adopted_is_never_swallowed(monkeypatch) -> None:
    # As CPython: Ctrl-C / SystemExit go straight on, never turned into a
    # half-made transport handed back as if it worked.
    rec = Recording()
    ss.register_spawner(rec)
    prefer(monkeypatch, rec.name)

    async def interrupted(self, waiter):
        waiter.set_exception(KeyboardInterrupt())
    monkeypatch.setattr(ss._AdoptedTransport, "_connect_pipes", interrupted)

    async def go():
        return await asyncio.get_running_loop().subprocess_exec(asyncio.SubprocessProtocol, SLEEP, "60",
                                                                stdin=None, stdout=None, stderr=None)
    try:
        with pytest.raises(KeyboardInterrupt):
            run_on_kernel_loop(go)
    finally:
        rec.end_all()
        for p in rec.made:
            p.wait()
