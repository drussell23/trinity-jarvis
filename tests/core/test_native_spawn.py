"""backend.core.native_spawn -- children made by the OS's posix_spawn (PR 6c, L18/L19).

2026-11-27: 243 spawns through the seam's ``thread`` spawner kept the loop
waiting past its stall bound (241 ``screencapture``: median 356 ms, worst
4.3 s); the only thing that kept a pure ``os.posix_spawn`` from making any of
them was ``close_fds``. The native spawner closes them with Darwin's
``POSIX_SPAWN_CLOEXEC_DEFAULT`` and makes the child without forking the
kernel, the GIL released. Real children only, and harmless ones.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="Darwin's posix_spawn")

from backend.core import native_spawn as ns  # noqa: E402
from backend.core import owned_process as op  # noqa: E402
from backend.core import spawn_seam as ss  # noqa: E402

TRUE, ECHO, SLEEP, SH = "/usr/bin/true", "/bin/echo", "/bin/sleep", "/bin/sh"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    op.reset_child_ledger(op.ChildLedger(tmp_path / "children" / "ledger.json"))
    (tmp_path / "children").mkdir()
    ss._SAID.clear()
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"prefer": ns.NAME} if name == "spawn" else {})
    yield
    op.reset_child_ledger(None)
    ss._SAID.clear()


def native(args, **kw) -> "subprocess.Popen":
    assert ns.available()
    return ns.NativePopen(args, **kw)


def run_on_kernel_loop(coro_fn):
    loop = ss.KernelEventLoop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro_fn())
    finally:
        asyncio.set_event_loop(None)
        loop.close()


# -- the child is the one Popen would have made --------------------------------------------------

def test_this_mac_can_spawn_natively_and_the_seam_has_the_spawner():
    assert ns.available() is True
    assert ns.NAME in ss._SPAWNERS and ss.policy().prefer == ns.NAME


def test_pipes_exit_status_and_text_are_popens():
    proc = native([ECHO, "hello"], stdout=subprocess.PIPE, text=True)
    assert proc.communicate() == ("hello\n", None) and proc.returncode == 0
    proc = native([SH, "-c", "cat; exit 3"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert proc.communicate(b"piped") == (b"piped", None) and proc.returncode == 3


def test_stderr_into_stdout_and_devnull():
    proc = native([SH, "-c", "echo out; echo err >&2"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert sorted(proc.communicate()[0].split()) == [b"err", b"out"]
    proc = native([SH, "-c", "echo gone"], stdout=subprocess.DEVNULL)
    assert proc.wait() == 0 and proc.stdout is None


def test_shell_env_and_path_are_the_childs(tmp_path):
    proc = native("echo $X", shell=True, stdout=subprocess.PIPE, env={"X": "from-env", "PATH": "/usr/bin:/bin"})
    assert proc.communicate()[0] == b"from-env\n"
    tool = tmp_path / "bin" / "harmless-tool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho found\n")
    tool.chmod(0o755)
    proc = native(["harmless-tool"], stdout=subprocess.PIPE, env={"PATH": f"/no/such:{tool.parent}"})
    assert proc.communicate()[0] == b"found\n"        # the CHILD's PATH, searched in order, as Popen does


def test_the_working_directory_is_set(tmp_path):
    proc = native(["/bin/pwd"], stdout=subprocess.PIPE, cwd=tmp_path)
    assert os.path.realpath(proc.communicate()[0].decode().strip()) == os.path.realpath(tmp_path)


def test_descriptors_the_child_was_not_given_are_closed():
    leaked = os.open(os.devnull, os.O_RDONLY)
    os.set_inheritable(leaked, True)                 # as a native framework might have opened it
    try:
        probe = f'[ -e /dev/fd/{leaked} ] && echo open || echo closed'
        assert native([SH, "-c", probe], stdout=subprocess.PIPE).communicate()[0] == b"closed\n"
        assert native([SH, "-c", probe], stdout=subprocess.PIPE,
                      pass_fds=(leaked,)).communicate()[0] == b"open\n"
        assert native([SH, "-c", probe], stdout=subprocess.PIPE,
                      close_fds=False).communicate()[0] == b"open\n"
    finally:
        os.close(leaked)


def test_a_new_session_and_a_process_group_are_made():
    for kw, session, group in (({}, False, False), ({"start_new_session": True}, True, True),
                               ({"process_group": 0}, False, True)):
        proc = native([SLEEP, "30"], **kw)
        try:
            assert (os.getsid(proc.pid) == proc.pid) is session, kw
            assert (os.getpgid(proc.pid) == proc.pid) is group, kw
        finally:
            proc.kill()
            proc.wait()


def test_signals_ignored_here_are_back_to_default_in_the_child():
    import signal
    old = signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    # perl's %SIG reports a disposition inherited as ignored (sh's `trap` does not).
    probe = ["/usr/bin/perl", "-e", 'print defined $SIG{PIPE} ? $SIG{PIPE} : "DEFAULT"']
    try:
        for restore, expected in ((True, b"DEFAULT"), (False, b"IGNORE")):
            ours = native(probe, stdout=subprocess.PIPE, restore_signals=restore).communicate()[0]
            theirs = subprocess.Popen(probe, stdout=subprocess.PIPE, restore_signals=restore).communicate()[0]
            assert ours == theirs == expected
    finally:
        signal.signal(signal.SIGPIPE, old)


def test_what_cannot_be_made_raises_as_popen_raises(tmp_path):
    for args in (["no-such-harmless-program"], ["/no/such/program"]):
        with pytest.raises(FileNotFoundError) as theirs:
            subprocess.Popen(args)
        with pytest.raises(FileNotFoundError) as ours:
            native(args)
        assert ours.value.filename == theirs.value.filename
    with pytest.raises(FileNotFoundError) as missing_dir:
        native([TRUE], cwd=tmp_path / "missing")
    assert missing_dir.value.filename == str(tmp_path / "missing")
    plain = tmp_path / "not-executable"
    plain.write_text("x")
    with pytest.raises(PermissionError):
        native([str(plain)])


def test_no_descriptor_is_left_behind_by_a_spawn_or_a_failure():
    def open_fds() -> int:
        return len(os.listdir("/dev/fd"))
    before = open_fds()
    for _ in range(20):
        native([ECHO, "x"], stdout=subprocess.PIPE).communicate()
        with pytest.raises(FileNotFoundError):
            native(["no-such-harmless-program"], stdout=subprocess.PIPE)
    assert open_fds() <= before


# -- what it cannot make, thread makes, and the record says why --------------------------------------

@pytest.mark.parametrize("kwargs, why", [
    ({"preexec_fn": lambda: None}, ("preexec_fn",)),
    ({"umask": 0o077}, ("umask",)),
    # Only the KEY is under test; Windows has no uid/gid to supply as a value.
    ({"user": getattr(os, "getuid", lambda: 0)()}, ("user",)),
    ({"group": getattr(os, "getgid", lambda: 0)()}, ("group",)),
    ({"extra_groups": [getattr(os, "getgid", lambda: 0)()]}, ("extra_groups",)),
    ({"startupinfo": object()}, ("startupinfo",)),
    ({"creationflags": 1}, ("creationflags",)),
    ({"umask": -1, "user": None, "preexec_fn": None, "group": None, "creationflags": 0}, ()),
    ({"cwd": "/", "close_fds": True, "pass_fds": (3,), "start_new_session": True}, ()),
])
def test_what_the_native_spawner_cannot_express(kwargs, why):
    assert ns.NativeSpawner().blockers(kwargs) == why


def test_a_pipe_end_on_another_standard_stream_is_not_native():
    class OnFd2:
        def fileno(self):
            return 2
    assert ns.NativeSpawner().blockers({}, stdout=2) == ("stdout_on_fd2",)
    assert ns.NativeSpawner().blockers({}, stdout=OnFd2()) == ("stdout_on_fd2",)   # a file object, by its fileno
    assert ns.NativeSpawner().blockers({}, stdout=1, stderr=2) == ()


def test_the_seam_makes_it_natively_and_falls_back_to_thread_with_a_reason():
    seen = []
    proc = ss.spawn([TRUE], on_done=seen.append)
    proc.wait()
    assert isinstance(proc, ns.NativePopen) and seen[-1].spawner == ns.NAME and seen[-1].preferred == ""
    proc = ss.spawn([TRUE], preexec_fn=lambda: None, on_done=seen.append)
    proc.wait()
    assert not isinstance(proc, ns.NativePopen)
    assert seen[-1].spawner == ss.THREAD and seen[-1].preferred == ns.NAME
    assert seen[-1].preferred_could_not == ("preexec_fn",)
    assert f"preferred={ns.NAME} (could not: preexec_fn)" in seen[-1].describe()


def test_a_spawner_whose_check_fails_still_gets_the_child_made():
    class Broken(ns.NativeSpawner):
        def blockers(self, kwargs, **streams):
            raise RuntimeError("x")
    assert ss._could_not(Broken(), {}, stdin=None, stdout=None, stderr=None) == ("blockers_failed:RuntimeError",)
    assert ss._could_not(ss.ThreadSpawner(), {"preexec_fn": print}, stdin=None, stdout=None, stderr=None) == ()


def test_an_asyncio_child_through_the_kernel_loop_is_native_and_reaped():
    async def go():
        proc = await asyncio.create_subprocess_exec(ECHO, "through the loop", stdout=asyncio.subprocess.PIPE)
        out, _ = await proc.communicate()
        return out, proc.returncode
    assert run_on_kernel_loop(go) == (b"through the loop\n", 0)


def test_many_children_at_once_are_all_made_and_reaped():
    async def go():
        procs = [await asyncio.create_subprocess_exec(TRUE) for _ in range(40)]
        return await asyncio.gather(*(p.wait() for p in procs))
    assert run_on_kernel_loop(go) == [0] * 40


def test_the_spawn_lets_other_python_threads_run():
    """The spawn call releases the GIL (ctypes CDLL): a Python thread keeps
    ticking while children are made, as it cannot while the GIL is held."""
    ticks, stop = [], threading.Event()

    def ticker():
        while not stop.is_set():
            ticks.append(time.perf_counter())
            time.sleep(0)
    t = threading.Thread(target=ticker, daemon=True)
    t.start()
    try:
        began = time.perf_counter()
        for _ in range(30):
            native([TRUE]).wait()
        ended = time.perf_counter()
    finally:
        stop.set()
        t.join()
    inside = [x for x in ticks if began <= x <= ended]
    assert len(inside) > 30


def test_elsewhere_there_is_no_native_spawner(monkeypatch):
    monkeypatch.setattr(ns.sys, "platform", "linux")
    monkeypatch.setattr(ns, "_LIBC", None)
    assert ns.available() is False and ns.spawner() is None


def test_the_bounded_runner_spawns_natively_off_the_loop_thread():
    from backend.core import bounded_subprocess as bs
    seen = []
    real = ss.spawn

    def told(*args, **kwargs):
        kwargs["on_done"] = seen.append
        return real(*args, **kwargs)

    async def go():
        return await bs.run_bounded_async([ECHO, "bounded"], timeout=5)
    import unittest.mock as mock
    with mock.patch.object(ss, "spawn", told):         # the runner calls spawn_seam.spawn by module
        done = run_on_kernel_loop(go)
    assert done is not None and done.stdout.strip() == b"bounded"
    assert seen and seen[-1].spawner == ns.NAME and seen[-1].on_loop_thread is False
    assert seen[-1].thread != threading.main_thread().name


def test_a_string_program_a_tuple_and_a_shell_of_its_own_are_popens():
    assert native(ECHO, stdout=subprocess.PIPE).communicate()[0] == b"\n"          # a string: the program itself
    assert native(("echo tuple",), shell=True, stdout=subprocess.PIPE).communicate()[0] == b"tuple\n"
    for make in (subprocess.Popen, native):
        assert make("echo $0", shell=True, executable="/bin/bash",
                    stdout=subprocess.PIPE).communicate()[0] == b"/bin/bash\n", make


def test_a_relative_path_with_a_directory_is_found_from_the_working_directory(tmp_path):
    tool = tmp_path / "bin" / "harmless-tool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\necho relative\n")
    tool.chmod(0o755)
    for args in (["bin/harmless-tool"], ["./bin/harmless-tool"]):
        theirs = subprocess.Popen(args, cwd=tmp_path, stdout=subprocess.PIPE).communicate()[0]
        assert native(args, cwd=tmp_path, stdout=subprocess.PIPE, env={"PATH": "/usr/bin:/bin"}).communicate()[0] \
            == theirs == b"relative\n"


def test_a_child_can_join_an_existing_process_group():
    leader = native([SLEEP, "30"], process_group=0)
    try:
        member = native([SLEEP, "30"], process_group=leader.pid)
        try:
            assert os.getpgid(member.pid) == leader.pid != os.getpgid(0)
        finally:
            member.kill()
            member.wait()
    finally:
        leader.kill()
        leader.wait()


def test_a_child_dropped_unwaited_is_still_reaped_by_python():
    """Popen reaps a child whose object was dropped before its wait (it is
    kept in ``subprocess._active`` and collected later) -- only for a child
    it knows it created."""
    import gc
    import warnings
    proc = native([TRUE])
    pid = proc.pid
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ResourceWarning)
        del proc
        gc.collect()
    assert pid in [p.pid for p in getattr(subprocess, "_active", [])] or _reaped(pid)


def _reaped(pid: int) -> bool:
    try:
        os.waitpid(pid, os.WNOHANG)
        return False                   # still ours to wait for: Python did not take it
    except ChildProcessError:
        return True                    # already reaped by Popen's own cleanup


def test_a_failing_spawn_call_raises_with_its_name():
    with pytest.raises(OSError) as raised:
        ns._check(22, "flags")
    assert raised.value.errno == 22 and "flags" in str(raised.value)
    ns._check(0, "flags")


def test_without_a_c_library_there_is_no_native_spawner(monkeypatch):
    monkeypatch.setattr(ns, "_LIBC", None)
    monkeypatch.setattr(ns.ctypes.util, "find_library", lambda name: None)
    assert ns.available() is False and ns.spawner() is None


def test_a_program_given_as_a_path_object_runs():
    from pathlib import Path
    assert native(Path(ECHO), stdout=subprocess.PIPE).communicate()[0] == b"\n"
    assert native([Path(ECHO), "path"], stdout=subprocess.PIPE).communicate()[0] == b"path\n"
