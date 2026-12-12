"""One J-Prime: one start at a time, on every launcher (S3/S6, 2026-11-27).

The live session ran four J-Primes. The bring-up read a foreign server's 404
as "not serving" and started one; J-Prime, finding its port taken, moved to
another one and told only itself; a start that missed its ready budget was
left running while the next began; and a lock inside one process could not
stop a second process doing the same. Now (``backend/core/sibling_lease`` +
``trinity_siblings._start_held``): a cross-process mutex, an atomic lease of
who is starting what, a port held by someone else is named and never started
over, the start must be the process serving the port, and a start that does
not answer is ended. Every subject is a process this test started; no real
port is read.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from typing import List

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="flock and POSIX process groups")

from backend.core import sibling_lease as sl  # noqa: E402
from backend.core.ouroboros.governance import trinity_siblings as ts  # noqa: E402

URL = "http://127.0.0.1:8000/api/version"


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    for k in ("JARVIS_PRIME_URL", "JARVIS_TRINITY_AUTOSTART", "JARVIS_STALE_SIBLING_POLICY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("JARVIS_LOCAL_PRIME_ENABLED", "true")
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("JARVIS_JPRIME_START_CMD", "run-mind --port {port}")
    monkeypatch.setenv("JARVIS_TRINITY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("JARVIS_JPRIME_START_BUDGET_S", "5")
    monkeypatch.setattr(ts, "_STARTED", {})
    monkeypatch.setattr(ts, "_holders", lambda base: [])
    monkeypatch.setattr(ts, "_serving_pids", lambda base: set())
    monkeypatch.setattr(ts, "sibling_staleness", lambda sib, base: None)
    root = tmp_path / "leases"
    root.mkdir()
    monkeypatch.setattr(sl, "folder", lambda: root)
    return root


@pytest.fixture
def children():
    made: List[subprocess.Popen] = []

    def make(code: str = "import time; time.sleep(300)") -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        made.append(p)
        return p
    yield make
    for p in made:
        if p.poll() is None:
            p.kill()
        p.wait()


#: What the last bring-up said, line by line.
SAID: List[str] = []


def _said(fragment: str) -> bool:
    return any(fragment in line for line in SAID)


def _ensure(*, probe, spawn=None, clock=None):
    clock = clock or Clock()
    spawned: List[str] = []
    SAID.clear()

    def default_spawn(cmd, values):
        spawned.append(cmd)
        return None
    st = ts.ensure_sibling("jprime", say=SAID.append, probe=probe, spawn=spawn or default_spawn,
                           sleep=clock.sleep, clock=clock, lent=lambda sib, base: "")
    return st, spawned


def _lease_for(proc, *, served=False, budget=60.0, owner_alive=False) -> sl.Lease:
    lease = sl.new_lease("jprime", pid=proc.pid, url="http://127.0.0.1:8000", port=8000, ready_budget_s=budget)
    assert lease is not None
    if not owner_alive:
        lease = sl.Lease(**{**lease.__dict__, "owner_pid": proc.pid, "owner_started": lease.owner_started - 99})
    if served:
        lease = sl.Lease(**{**lease.__dict__, "served": True})
    sl.write(lease)
    return lease


# ------------------------------------------------------------------ the lease
def test_a_lease_is_written_whole_private_and_read_back(children, _world) -> None:
    proc = children()
    lease = _lease_for(proc)
    path = _world / "jprime.lease.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sl.read("jprime") == lease
    assert [p.name for p in _world.iterdir()] == ["jprime.lease.json"]      # no temp file left behind


@pytest.mark.parametrize("content", ["not json", json.dumps({"schema": "other"}), json.dumps([1]),
                                     json.dumps({"schema": sl.SCHEMA, "key": "jprime"})])
def test_an_unreadable_or_foreign_lease_is_no_lease(_world, content) -> None:
    (_world / "jprime.lease.json").write_text(content)
    assert sl.read("jprime") is None


def test_a_lease_from_before_served_existed_reads_as_not_served(children, _world) -> None:
    lease = _lease_for(children())
    raw = json.loads((_world / "jprime.lease.json").read_text())
    del raw["served"]
    (_world / "jprime.lease.json").write_text(json.dumps(raw))
    assert sl.read("jprime") == lease and sl.read("jprime").served is False


def test_only_the_start_it_names_clears_a_lease(children) -> None:
    lease = _lease_for(children())
    assert sl.clear("jprime", "another start") is False and sl.read("jprime") == lease
    assert sl.clear("jprime", lease.nonce) is True and sl.read("jprime") is None
    assert sl.clear("jprime", lease.nonce) is False


def test_a_lease_is_live_only_while_its_process_is_that_process_in_this_boot(children, monkeypatch) -> None:
    proc = children()
    lease = _lease_for(proc)
    assert sl.is_live(lease)
    assert not sl.is_live(sl.Lease(**{**lease.__dict__, "started": lease.started - 5}))     # a reused pid
    real = sl._boot()
    monkeypatch.setattr(sl, "_boot", lambda: real + 60)                                    # the Mac restarted
    assert not sl.is_live(lease)
    monkeypatch.setattr(sl, "_boot", lambda: real)
    proc.kill()
    proc.wait()
    assert not sl.is_live(lease)


def test_in_flight_is_live_unserved_and_within_its_budget(children) -> None:
    proc = children()
    assert sl.in_flight(_lease_for(proc, budget=60))
    assert not sl.in_flight(_lease_for(proc, budget=0))
    assert not sl.in_flight(_lease_for(proc, served=True))
    assert not sl.in_flight(None)


def test_a_new_lease_for_a_process_already_gone_is_none() -> None:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert sl.new_lease("jprime", pid=p.pid, url="u", port=1, ready_budget_s=1) is None


def test_the_mutex_is_held_against_another_process_and_released(_world, tmp_path) -> None:
    ready = tmp_path / "holding"
    holder = subprocess.Popen([sys.executable, "-c",
                               "import fcntl, os, sys, time\n"
                               f"fd = os.open({str(_world / 'jprime.lock')!r}, os.O_RDWR | os.O_CREAT, 0o600)\n"
                               "fcntl.flock(fd, fcntl.LOCK_EX)\n"
                               f"open({str(ready)!r}, 'w').close()\n"
                               "sys.stdin.read()\n"], stdin=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        with sl.held("jprime", wait_s=0.3) as got:
            assert got is False
        holder.stdin.close()
        holder.wait(timeout=30)
        with sl.held("jprime", wait_s=10) as got:
            assert got is True
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait()


def test_the_mutex_is_released_after_its_holder_raises() -> None:
    with pytest.raises(RuntimeError):
        with sl.held("jprime", wait_s=1) as got:
            assert got
            raise RuntimeError("boom")
    with sl.held("jprime", wait_s=0.2) as again:
        assert again is True


# ------------------------------------------------------------------ the bring-up
def test_a_port_held_by_something_else_is_named_and_never_started_over(monkeypatch) -> None:
    monkeypatch.setattr(ts, "_holders", lambda base: [":8000 nginx[77], 2.0 h old, parent 1: nginx"])
    st, spawned = _ensure(probe=lambda u, t: False)
    assert st.state == "failed" and "held by :8000 nginx[77]" in st.detail and spawned == []
    assert _said("its port is held by :8000 nginx[77]")


def test_another_launchers_start_still_in_its_budget_is_waited_for_not_doubled(children) -> None:
    proc = children()
    lease = _lease_for(proc, budget=60)
    clock = Clock()
    st, spawned = _ensure(probe=lambda u, t: clock.t >= 3.0, clock=clock)
    assert st.state == "serving" and spawned == []
    assert _said("is starting -- waiting for it") and _said("serving at http://127.0.0.1:8000")
    assert sl.read("jprime").served is True and sl.read("jprime").nonce == lease.nonce
    assert proc.poll() is None


def test_a_start_that_has_served_is_never_ended_or_doubled_for_being_slow(children) -> None:
    proc = children()
    _lease_for(proc, served=True)
    st, spawned = _ensure(probe=lambda u, t: False)
    assert st.state == "unanswering" and "has served" in st.detail and spawned == [] and _said("has served")
    assert st.pid is None                                    # not this process's start: not its to stop
    assert proc.poll() is None


def test_running_after_serving_is_a_served_start_that_is_still_that_process(children) -> None:
    proc = children()
    assert sl.running_after_serving(_lease_for(proc, served=True))
    assert not sl.running_after_serving(_lease_for(proc, served=False))
    assert not sl.running_after_serving(None)
    served = _lease_for(proc, served=True)
    proc.kill(); proc.wait()
    assert not sl.running_after_serving(served)


def test_an_unanswering_sibling_is_named_by_its_lease_and_never_raises(children, monkeypatch) -> None:
    proc = children()
    lease = _lease_for(proc, served=True)
    assert ts.unanswering("jprime") == f"{lease.said()} has served at {lease.url} but does not answer now"
    _lease_for(proc, served=False)
    assert ts.unanswering("jprime") == ""                    # a start still starting is not "unanswering"
    monkeypatch.setattr(sl, "read", lambda key: (_ for _ in ()).throw(OSError("unreadable")))
    assert ts.unanswering("jprime") == ""


def test_the_runtime_state_of_a_silent_sibling_is_unanswering_while_it_runs_else_down(children) -> None:
    proc = children()
    _lease_for(proc, served=True)
    silent = dict(probe=lambda u, t: False, lent=lambda s, b: "")
    assert ts.sibling_runtime_state("jprime", **silent) == "unanswering"
    proc.kill(); proc.wait()
    assert ts.sibling_runtime_state("jprime", **silent) == "down"
    assert ts.sibling_runtime_state("jprime", probe=lambda u, t: True, lent=lambda s, b: "") == "serving"


def test_a_start_nobody_waits_for_that_never_served_is_ended_then_started_again(children) -> None:
    stale = children()
    old = _lease_for(stale, budget=0)
    st, spawned = _ensure(probe=lambda u, t: False)
    assert stale.wait(timeout=30) is not None                      # ended
    assert _said("never served -- ended it") and _said("not serving at http://127.0.0.1:8000 -- starting it")
    assert spawned == ["run-mind --port {port}"]
    assert st.state == "failed"                                   # the fake start never answers
    lease = sl.read("jprime")
    assert lease is None or lease.nonce != old.nonce


def test_a_start_is_leased_while_it_starts_and_marked_served_when_it_answers(children) -> None:
    proc = children()
    clock = Clock()
    seen = []

    def probe(u, t):
        lease = sl.read("jprime")
        seen.append(lease is not None and lease.pid == proc.pid and not lease.served)
        return clock.t >= 2.0
    st, _ = _ensure(probe=probe, spawn=lambda cmd, values: proc, clock=clock)
    assert st.state == "started" and st.pid == proc.pid and _said("started, serving at")
    assert any(seen) and sl.read("jprime").served is True and sl.read("jprime").pid == proc.pid


def test_a_start_that_exits_before_answering_is_said_at_once(children) -> None:
    gone = children("import sys; sys.exit(98)")
    gone.wait()
    clock = Clock()
    st, _ = _ensure(probe=lambda u, t: False, spawn=lambda cmd, values: gone, clock=clock)
    assert st.state == "failed" and "exited (98) before it answered" in st.detail and _said("exited (98)")
    assert clock.t < 5.0                                          # it did not wait out the budget
    assert sl.read("jprime") is None


def test_a_start_that_misses_its_budget_is_ended_and_its_lease_cleared(children) -> None:
    proc = children()
    st, _ = _ensure(probe=lambda u, t: False, spawn=lambda cmd, values: proc)
    assert st.state == "failed" and "did not answer" in st.detail and "it was stopped" in st.detail
    assert proc.wait(timeout=30) is not None
    assert sl.read("jprime") is None and ts.started_here("jprime") == []


def test_a_port_answered_by_someone_else_is_not_taken_for_the_start(children, monkeypatch) -> None:
    proc = children()
    monkeypatch.setattr(ts, "_serving_pids", lambda base: {999999})
    clock = Clock()
    st, _ = _ensure(probe=lambda u, t: clock.t >= 1.0, spawn=lambda cmd, values: proc, clock=clock)
    assert st.state == "serving" and "not the start PID" in st.detail and _said("not the start PID")
    assert proc.wait(timeout=30) is not None and sl.read("jprime") is None


def test_the_start_serving_its_own_port_is_taken_as_it(children, monkeypatch) -> None:
    proc = children()
    monkeypatch.setattr(ts, "_serving_pids", lambda base: {proc.pid})
    clock = Clock()
    st, _ = _ensure(probe=lambda u, t: clock.t >= 1.0, spawn=lambda cmd, values: proc, clock=clock)
    assert st.state == "started" and proc.poll() is None


def test_another_launcher_holding_the_start_past_the_budget_is_never_doubled(monkeypatch) -> None:
    import contextlib

    @contextlib.contextmanager
    def busy(key, *, wait_s, root=None):
        yield False
    monkeypatch.setattr(sl, "held", busy)
    st, spawned = _ensure(probe=lambda u, t: False)
    assert st.state == "failed" and "another launcher held its start" in st.detail and spawned == []
    assert "(no lease written)" in st.detail and _said("another launcher held its start")


def test_a_launcher_that_waited_finds_the_start_serving(monkeypatch) -> None:
    calls = []

    def probe(u, t):
        calls.append(u)
        return len(calls) >= 2              # it came up while this launcher waited for the mutex
    st, spawned = _ensure(probe=probe)
    assert st.state == "serving" and spawned == [] and _said("serving at http://127.0.0.1:8000")


def test_another_launchers_start_is_seen_as_launching(children) -> None:
    proc = children()
    _lease_for(proc, budget=60, owner_alive=True)
    assert "jprime is being started by PID" in ts.launching("localhost:8000")
    assert ts.launching("http://127.0.0.1:8090") == ""


def test_the_holders_are_this_hosts_listeners_on_a_loopback_port_only(monkeypatch) -> None:
    from backend.core import owned_process as op
    monkeypatch.undo()                                          # the real seams (the autouse stand-ins off)
    asked = []
    monkeypatch.setattr(op, "listeners", lambda ports: asked.append(list(ports)) or [])
    assert ts._holders("http://127.0.0.1:8000") == [] and asked == [[8000]]
    assert ts._holders("http://10.0.0.5:8000") == [] and asked == [[8000]]   # another host: not looked at


def test_the_busy_mutex_names_the_start_it_holds(children, monkeypatch) -> None:
    import contextlib
    lease = _lease_for(children(), budget=60, owner_alive=True)

    @contextlib.contextmanager
    def busy(key, *, wait_s, root=None):
        yield False
    monkeypatch.setattr(sl, "held", busy)
    st, _ = _ensure(probe=lambda u, t: False)
    assert lease.said() in st.detail


def test_a_never_served_start_that_cannot_be_ended_is_not_doubled(children, monkeypatch) -> None:
    from backend.core import process_identity as pi
    _lease_for(children(), budget=0)
    monkeypatch.setattr(pi, "kill_process_tree", lambda pid, grace: False)
    st, spawned = _ensure(probe=lambda u, t: False)
    assert st.state == "failed" and "could not be ended" in st.detail and spawned == []
    assert _said("could not end it")


def test_a_start_with_no_process_never_writes_back_an_old_lease(children) -> None:
    gone = children()
    old = _lease_for(gone, budget=0)
    gone.kill()
    gone.wait()                                          # an old, dead start
    clock = Clock()
    st, spawned = _ensure(probe=lambda u, t: clock.t >= 1.0, clock=clock)   # its replacement gives no process
    assert st.state == "started" and spawned
    assert sl.read("jprime") is None or sl.read("jprime").nonce != old.nonce


def test_this_processs_start_is_launching_while_it_starts(children) -> None:
    proc = children()
    clock = Clock()
    seen = []

    def probe(u, t):
        seen.append(ts.launching("http://127.0.0.1:8000"))
        return clock.t >= 2.0
    _ensure(probe=probe, spawn=lambda cmd, values: proc, clock=clock)
    assert any("being started by this process" in s for s in seen)


def test_the_kill_grace_is_the_handovers(monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_DAEMON_HANDOVER_KILL_GRACE_S", "3.5")
    assert ts._kill_grace() == 3.5


def test_a_tree_is_the_process_and_all_it_started(children, tmp_path) -> None:
    said = tmp_path / "grandchild"
    # parent -> child -> grandchild: the grandchild is not the parent's own child.
    inner = f"import subprocess, sys, time; c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)']); open({str(said)!r}, 'w').write(str(c.pid)); time.sleep(300)"
    parent = children("import subprocess, sys, time\n"
                      f"subprocess.Popen([sys.executable, '-c', {inner!r}])\n"
                      "time.sleep(300)\n")
    deadline = time.monotonic() + 30
    while not (said.exists() and said.read_text()) and time.monotonic() < deadline:
        time.sleep(0.02)
    grandchild = int(said.read_text())
    try:
        assert {parent.pid, grandchild} <= ts._tree(parent.pid)
    finally:
        os.kill(grandchild, 9)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    assert ts._tree(gone.pid) == set()


def test_the_serving_pids_are_asked_of_this_host_for_a_loopback_port_only(monkeypatch) -> None:
    from backend.core import process_identity as pi
    monkeypatch.undo()
    asked = []
    monkeypatch.setattr(pi, "listener_pids", lambda ports: asked.append(list(ports)) or {7})
    assert ts._serving_pids("http://127.0.0.1:8000") == {7} and asked == [[8000]]
    assert ts._serving_pids("http://10.0.0.5:8000") == set() and asked == [[8000]]


# --------------------------------------------------------------- the lease's edges
def test_a_lease_cannot_be_changed_and_says_who_it_is(children) -> None:
    import dataclasses
    lease = _lease_for(children())
    with pytest.raises(dataclasses.FrozenInstanceError):
        lease.pid = 1  # type: ignore[misc]
    assert lease.said() == (f"jprime start PID {lease.pid} for http://127.0.0.1:8000 by PID {lease.owner_pid}"
                            f" (nonce {lease.nonce[:8]})")


def test_the_leases_live_in_the_runtime_folder(monkeypatch) -> None:
    monkeypatch.undo()
    from backend.core import state_dirs
    folder = sl.folder()
    assert folder == state_dirs.get().path("runtime") / "siblings" and folder.is_dir()


def test_a_lease_with_another_schema_is_not_read_even_when_whole(children, _world) -> None:
    _lease_for(children())
    raw = json.loads((_world / "jprime.lease.json").read_text())
    raw["schema"] = "sibling_lease.0"
    (_world / "jprime.lease.json").write_text(json.dumps(raw))
    assert sl.read("jprime") is None


def test_an_unreadable_lease_is_said(_world, caplog) -> None:
    (_world / "jprime.lease.json").write_text("{")
    assert sl.read("jprime") is None and "unreadable" in caplog.text


def test_a_write_that_fails_leaves_no_temp_file_and_says_so(children, _world, monkeypatch) -> None:
    lease = _lease_for(children())

    def no_replace(a, b):
        raise OSError("disk full")
    monkeypatch.setattr(sl.os, "replace", no_replace)
    with pytest.raises(OSError, match="disk full"):
        sl.write(lease)
    assert sorted(p.name for p in _world.iterdir()) == ["jprime.lease.json"]


def test_marking_a_lease_served_returns_and_writes_it(children) -> None:
    lease = _lease_for(children())
    served = sl.mark_served(lease)
    assert served.served and sl.read("jprime") == served and served.nonce == lease.nonce


def test_a_start_at_the_end_of_its_budget_is_no_longer_in_flight(children, monkeypatch) -> None:
    lease = _lease_for(children(), budget=60)
    with monkeypatch.context() as m:
        m.setattr(sl.time, "time", lambda: lease.ready_by)
        assert not sl.in_flight(lease)


def test_start_times_within_the_platforms_resolution_are_one_process(monkeypatch) -> None:
    from backend.core import owned_process
    monkeypatch.setattr(owned_process, "start_resolution_s", lambda: 0.5)
    assert sl._same(1.0, 1.5) and not sl._same(1.0, 1.6)


def test_an_unreadable_boot_time_is_not_live(children, monkeypatch) -> None:
    lease = _lease_for(children())

    def broken():
        raise RuntimeError("no boot time")
    monkeypatch.setattr(sl, "_boot", broken)
    assert sl.is_live(lease) is False


def test_without_flock_the_mutex_is_taken_at_once_and_makes_no_file(_world, monkeypatch) -> None:
    monkeypatch.setattr(sl, "_fcntl", None)
    with sl.held("jprime", wait_s=0) as got:
        assert got is True
    assert not (_world / "jprime.lock").exists()


def test_the_mutex_closes_what_it_opens(_world) -> None:
    import psutil
    me = psutil.Process()
    before = me.num_fds()
    for _ in range(5):
        with sl.held("jprime", wait_s=1):
            pass
    assert me.num_fds() == before


def test_the_module_says_what_it_offers() -> None:
    names = {}
    exec("from backend.core.sibling_lease import *", names)
    assert {"Lease", "held", "read", "write", "clear", "new_lease", "mark_served", "in_flight", "is_live",
            "running_after_serving",
            "folder", "FOLDER", "SCHEMA"} <= set(names)
    assert not {"json", "os", "time", "logger", "replace"} & set(names)     # only what it offers
