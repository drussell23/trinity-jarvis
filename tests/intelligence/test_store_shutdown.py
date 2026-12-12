"""The process-wide stores close, and a process that used them can exit.

2026-11-14: a test run that passed every test sat at interpreter exit for 28
minutes. Two aiosqlite worker threads (non-daemon: they keep the interpreter
alive until their connection is closed) were still open -- the learning
database's and the shared hybrid sync's:

* the store is loaded under two module names (``backend.intelligence.X`` and
  ``intelligence.X``), so the supervisor's ``close_learning_database()``
  closed the copy nobody used;
* nothing closed the shared ``HybridDatabaseSync`` (``reset_instance`` only
  forgot it);
* and the stores outlive the loop that opened them (each test's
  ``asyncio.run``), so closing them later met tasks on a closed loop.

Nothing here writes outside ``tmp_path``.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import List

import pytest

from backend.core.safe_asyncio import cancel_tasks_safely

REPO = Path(__file__).resolve().parents[2]


# -- one cancel, whichever loop a task belongs to --------------------------------------

def test_a_task_on_a_closed_loop_is_left_alone_not_raised_on() -> None:
    dead = asyncio.new_event_loop()
    task = dead.create_task(asyncio.sleep(30))
    dead.call_soon(dead.stop)
    dead.run_forever()                              # the task starts and waits
    dead.close()                                    # ...and its loop is gone
    assert asyncio.run(cancel_tasks_safely([task], timeout=1.0)) == [None]
    task._log_destroy_pending = False               # it can never run again; nothing to report


def test_a_task_on_another_live_loop_is_cancelled_by_its_own_loop() -> None:
    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    made: List[asyncio.Task] = []
    ready = threading.Event()

    def make() -> None:
        made.append(loop.create_task(asyncio.sleep(30)))
        ready.set()

    loop.call_soon_threadsafe(make)
    assert ready.wait(5)
    try:
        began = time.monotonic()
        asyncio.run(cancel_tasks_safely(made, timeout=5.0))
        assert time.monotonic() - began < 2               # not awaited from here
        end = time.monotonic() + 5
        while not made[0].done() and time.monotonic() < end:
            time.sleep(0.01)
        assert made[0].cancelled()
    finally:
        loop.call_soon_threadsafe(loop.stop)
        runner.join(5)
        loop.close()


def test_this_loops_tasks_are_cancelled_and_awaited() -> None:
    async def go() -> None:
        mine = asyncio.ensure_future(asyncio.sleep(30))
        done = asyncio.ensure_future(asyncio.sleep(0, result=7))
        assert await done == 7
        assert await cancel_tasks_safely([mine, done], timeout=1.0) == [None, 7]
        assert mine.cancelled()

    asyncio.run(go())


# -- one module object, so one instance --------------------------------------------------

@pytest.mark.parametrize("module", ["learning_database", "hybrid_database_sync"])
def test_both_import_names_are_one_module(module: str) -> None:
    import importlib
    a = importlib.import_module(f"backend.intelligence.{module}")
    b = importlib.import_module(f"intelligence.{module}")
    assert a is b


# -- the shared sync can be closed, not only forgotten ------------------------------------

def test_the_shared_sync_is_closed_once_and_forgotten() -> None:
    from backend.intelligence import hybrid_database_sync as hds

    calls: List[str] = []

    class Shared:
        async def shutdown(self) -> None:
            calls.append("shutdown")

    class Broken:
        async def shutdown(self) -> None:
            raise RuntimeError("redis gone")

    saved = hds.HybridDatabaseSync._instance
    try:
        hds.HybridDatabaseSync._instance = Shared()
        assert asyncio.run(hds.close_hybrid_sync()) is True and calls == ["shutdown"]
        assert hds.HybridDatabaseSync._instance is None
        assert asyncio.run(hds.close_hybrid_sync()) is False and calls == ["shutdown"]
        hds.HybridDatabaseSync._instance = Broken()
        assert asyncio.run(hds.close_hybrid_sync()) is True           # reported, never raised
        assert hds.HybridDatabaseSync._instance is None
    finally:
        hds.HybridDatabaseSync._instance = saved


# -- the whole story, in a process of its own -----------------------------------------------

def test_a_process_that_used_the_learning_database_exits(tmp_path: Path) -> None:
    """Opened under one name in one event loop, closed under the other name
    from a new loop -- the way a test (and the supervisor's shutdown) does --
    and the process then exits on its own, with no store thread left."""
    script = tmp_path / "store_user.py"
    script.write_text(textwrap.dedent(f"""
        import asyncio, sys, threading
        sys.path[:0] = [{str(REPO)!r}, {str(REPO / 'backend')!r}]
        from intelligence.learning_database import get_learning_database

        async def open_it():
            db = await get_learning_database(config={{"enable_hybrid_sync": False,
                                                     "enable_cloud_adapter": False,
                                                     "enable_learning_orchestrator": False,
                                                     "enable_ml_features": False}}, fast_mode=True)
            assert db is not None and db.db is not None

        asyncio.run(open_it())                       # its loop is closed from here on
        from backend.intelligence.learning_database import close_learning_database
        asyncio.run(close_learning_database())       # the other name, a new loop
        # A closed aiosqlite connection's thread ends at its next queue poll;
        # one still open never does. Each is given the budget to end.
        for t in threading.enumerate():
            if t is not threading.main_thread() and not t.daemon:
                t.join(float(sys.argv[1]))
        alive = [t.name for t in threading.enumerate()
                 if t is not threading.main_thread() and not t.daemon and t.is_alive()]
        print("NON_DAEMON", alive, flush=True)
    """))
    # The data folder named outright (backend.core.state_dirs): this test is
    # about shutdown, not about which layout a fresh home would get.
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path),
           "JARVIS_DATA_DIR": str(tmp_path / ".jarvis"), "JARVIS_LAYOUT_FILE": str(tmp_path / "layout.json"),
           "JARVIS_LEARNING_DB_LOCAL_FIRST": "true"}
    budget = float(os.environ.get("JARVIS_TEST_STORE_EXIT_BUDGET_S", "120"))
    try:
        done = subprocess.run([sys.executable, str(script), str(budget / 4)], env=env, cwd=str(tmp_path), capture_output=True,
                              text=True, timeout=budget)
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"the process did not exit within {budget}s: {(exc.stdout or '')[-2000:]}")
    assert done.returncode == 0, done.stderr[-3000:]
    assert "NON_DAEMON []" in done.stdout, done.stdout[-2000:]
    assert (tmp_path / ".jarvis" / "learning" / "jarvis_learning.db").exists()   # it really opened one, here


# -- 2026-11-19: an open cancelled part-way left its thread polling forever ---------------
#    (aiosqlite 0.19 resets its state only on Exception; CancelledError is a
#    BaseException -- omnilib/aiosqlite#259). Every run of
#    tests/voice/test_asr_context.py then waited at exit on that thread.

def _aiosqlite_threads() -> List[threading.Thread]:
    import aiosqlite.core as core
    return [t for t in threading.enumerate() if isinstance(t, core.Connection) and t.is_alive()]


def _gone(before: List[threading.Thread], within: float) -> List[threading.Thread]:
    """aiosqlite threads not in *before* still alive once each was given
    *within* seconds to end (it ends at its next queue poll)."""
    for t in _aiosqlite_threads():
        if t not in before:
            t.join(within)
    return [t for t in _aiosqlite_threads() if t not in before]


BUDGET = float(os.environ.get("JARVIS_TEST_STORE_EXIT_BUDGET_S", "120"))


def test_an_open_cancelled_part_way_leaves_no_thread(tmp_path: Path, monkeypatch) -> None:
    """The race, made deterministic: the open completes on the connection's
    thread and the task is cancelled before it resumes. aiosqlite 0.19 then
    keeps ``_running`` set (it resets it only on Exception) and the thread
    polls forever; cancelled any earlier, the thread dies on its own when the
    loop closes, which proves nothing."""
    import aiosqlite.core as core
    from backend.core import aiosqlite_safe

    real = core.Connection._connect

    async def opened_then_cancelled(self):
        await real(self)                               # really open: the thread runs, the connection exists
        raise asyncio.CancelledError()                 # ...and the caller is cancelled as it returns
    monkeypatch.setattr(core.Connection, "_connect", opened_then_cancelled)
    before = _aiosqlite_threads()

    async def go() -> None:
        await aiosqlite_safe.connect(str(tmp_path / "x.db"))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert _gone(before, BUDGET / 4) == []


def test_an_open_that_fails_leaves_no_thread(tmp_path: Path) -> None:
    from backend.core import aiosqlite_safe

    before = _aiosqlite_threads()
    async def go() -> None:
        await aiosqlite_safe.connect(str(tmp_path / "no" / "such" / "folder" / "x.db"))
    with pytest.raises(Exception):
        asyncio.run(go())
    assert _gone(before, BUDGET / 4) == []


def test_a_connection_whose_set_up_fails_is_closed_not_leaked(tmp_path: Path, monkeypatch) -> None:
    from backend.intelligence import learning_database as ldb

    async def broken(conn, timeout):
        raise RuntimeError("set-up failed")
    monkeypatch.setattr(ldb, "_configure_sqlite_connection", broken)
    before = _aiosqlite_threads()
    with pytest.raises(RuntimeError):
        asyncio.run(ldb.create_sqlite_connection(str(tmp_path / "x.db")))
    assert _gone(before, BUDGET / 4) == []


def test_a_learning_database_start_cancelled_part_way_is_closed(tmp_path: Path, monkeypatch) -> None:
    """The singleton opens its connection, then its start is cancelled (its
    loop ends): the instance is closed, not only forgotten."""
    from backend.intelligence import learning_database as ldb

    async def init_then_hang(self, fast_mode=False):
        self.db = await ldb.create_sqlite_connection(str(tmp_path / "learning.db"))
        await asyncio.Event().wait()                   # never finishes starting
    monkeypatch.setattr(ldb.JARVISLearningDatabase, "initialize", init_then_hang)
    monkeypatch.setattr(ldb, "_db_instance", None)
    before = _aiosqlite_threads()

    async def go() -> None:
        task = asyncio.ensure_future(ldb.get_learning_database(fast_mode=True))
        for _ in range(1000):                          # until the connection is open (no fixed sleep)
            if _aiosqlite_threads() != before:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(BaseException):
            await task
    asyncio.run(go())
    assert ldb._db_instance is None
    assert _gone(before, BUDGET / 4) == []


def test_a_process_that_opened_a_store_and_never_closed_it_still_exits(tmp_path: Path) -> None:
    """No owner closes it -- a tool, a script, a test run without the
    conftest: the process closes its stores as the interpreter shuts down
    (``process_stores.close_at_exit``), so it exits on its own."""
    script = tmp_path / "store_user.py"
    script.write_text(textwrap.dedent(f"""
        import asyncio, sys
        sys.path[:0] = [{str(REPO)!r}, {str(REPO / 'backend')!r}]
        from backend.intelligence.learning_database import get_learning_database

        async def open_it():
            db = await get_learning_database(config={{"enable_hybrid_sync": False,
                                                     "enable_cloud_adapter": False,
                                                     "enable_learning_orchestrator": False,
                                                     "enable_ml_features": False}}, fast_mode=True)
            assert db is not None and db.db is not None
        asyncio.run(open_it())
        print("OPENED", flush=True)                    # and nothing closes it
    """))
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path),
           "JARVIS_DATA_DIR": str(tmp_path / ".jarvis"), "JARVIS_LAYOUT_FILE": str(tmp_path / "layout.json"),
           "JARVIS_LEARNING_DB_LOCAL_FIRST": "true"}
    try:
        done = subprocess.run([sys.executable, str(script)], env=env, cwd=str(tmp_path), capture_output=True,
                              text=True, timeout=BUDGET)
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"the process did not exit within {BUDGET}s: {(exc.stdout or '')[-2000:]}")
    assert done.returncode == 0 and "OPENED" in done.stdout, done.stderr[-3000:]


# -- the one list -----------------------------------------------------------------------

def test_stores_close_in_order_only_if_loaded_and_one_failure_never_keeps_the_next_open(monkeypatch) -> None:
    import types
    from backend.core import process_stores as ps

    order: List[str] = []

    def store(name, fail=False):
        mod = types.ModuleType(name)

        async def close():
            order.append(name)
            if fail:
                raise RuntimeError("broken")
        setattr(mod, dict((m, f) for _n, m, f in ps.STORES)[name], close)
        return mod
    first, second, third, *others = (m for _n, m, _f in ps.STORES)
    for other in others:                                                        # not loaded: not this test's subject
        monkeypatch.delitem(sys.modules, other, raising=False)
        monkeypatch.delitem(sys.modules, other[len("backend."):], raising=False)
    monkeypatch.setitem(sys.modules, first, store(first, fail=True))
    monkeypatch.delitem(sys.modules, second, raising=False)
    monkeypatch.delitem(sys.modules, second[len("backend."):], raising=False)
    monkeypatch.delitem(sys.modules, third, raising=False)
    monkeypatch.setitem(sys.modules, third[len("backend."):], store(third))     # loaded under its short name only
    out = asyncio.run(ps.close_process_stores())
    assert order == [first, third]                                              # in order; never imported the second
    assert out[ps.STORES[0][0]].startswith("RuntimeError") and out[ps.STORES[1][0]] == "not open"
    assert out[ps.STORES[2][0]] == "closed"


def test_a_store_that_does_not_close_in_time_is_reported(monkeypatch) -> None:
    import types
    from backend.core import process_stores as ps

    mod = types.ModuleType(ps.STORES[0][1])

    async def stuck():
        await asyncio.Event().wait()
    setattr(mod, ps.STORES[0][2], stuck)
    monkeypatch.setitem(sys.modules, ps.STORES[0][1], mod)
    monkeypatch.setenv("JARVIS_STORE_CLOSE_TIMEOUT", "0.05")
    assert "did not close" in asyncio.run(ps.close_process_stores())[ps.STORES[0][0]]


def test_the_exit_hook_is_registered_once_and_never_raises(monkeypatch) -> None:
    from backend.core import process_stores as ps

    registered = []
    monkeypatch.setattr(threading, "_register_atexit", registered.append, raising=False)
    ps._reset_for_tests()
    try:
        assert ps.close_at_exit() and ps.close_at_exit()
        assert registered == [ps._at_interpreter_shutdown]
        monkeypatch.setattr(ps, "close_process_stores", lambda: (_ for _ in ()).throw(RuntimeError()))
        ps._at_interpreter_shutdown()                                          # swallowed, never raised

        def too_late(fn):
            raise RuntimeError("can't register atexit after shutdown")
        ps._reset_for_tests()
        monkeypatch.setattr(threading, "_register_atexit", too_late)
        assert ps.close_at_exit() is False
    finally:
        ps._reset_for_tests()


# -- one way to open: awaited or ``async with``, every caller through the guard -----------

def test_async_with_opens_through_the_guard_and_closes_at_the_end(tmp_path: Path) -> None:
    from backend.core import aiosqlite_safe

    before = _aiosqlite_threads()

    async def go() -> int:
        async with aiosqlite_safe.connect(str(tmp_path / "x.db")) as db:
            await db.execute("create table t (v integer)")
            await db.execute("insert into t values (7)")
            await db.commit()
            async with db.execute("select v from t") as cur:
                return (await cur.fetchone())[0]
    assert asyncio.run(go()) == 7
    assert _gone(before, BUDGET / 4) == []


def test_a_body_that_raises_still_closes(tmp_path: Path) -> None:
    from backend.core import aiosqlite_safe

    before = _aiosqlite_threads()

    async def go() -> None:
        async with aiosqlite_safe.connect(str(tmp_path / "x.db")):
            raise RuntimeError("the body failed")
    with pytest.raises(RuntimeError):
        asyncio.run(go())
    assert _gone(before, BUDGET / 4) == []


def test_a_close_that_is_cancelled_still_ends_the_thread(tmp_path: Path, monkeypatch) -> None:
    """aiosqlite's own ``__aexit__`` only awaits close(): cancelled there, the
    thread was left running."""
    import aiosqlite.core as core
    from backend.core import aiosqlite_safe

    async def cancelled_close(self):
        raise asyncio.CancelledError()
    monkeypatch.setattr(core.Connection, "close", cancelled_close)
    before = _aiosqlite_threads()

    async def go() -> None:
        async with aiosqlite_safe.connect(str(tmp_path / "x.db")):
            pass
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert _gone(before, BUDGET / 4) == []


def test_it_takes_what_aiosqlite_takes_and_honours_a_patched_connect(tmp_path: Path, monkeypatch) -> None:
    import aiosqlite
    from backend.core import aiosqlite_safe

    seen = []
    real = aiosqlite.connect

    def spy(database, *args, **kwargs):
        seen.append((database, args, kwargs))
        return real(database, *args, **kwargs)
    monkeypatch.setattr(aiosqlite, "connect", spy)          # as a harness patches it

    async def go() -> None:
        db = await aiosqlite_safe.connect(str(tmp_path / "x.db"), iter_chunk_size=32, timeout=2.0)
        await db.close()
    asyncio.run(go())
    assert seen == [(str(tmp_path / "x.db"), (), {"iter_chunk_size": 32, "timeout": 2.0})]


def test_no_production_code_opens_aiosqlite_directly() -> None:
    """Every connection opens through ``backend.core.aiosqlite_safe``: a direct
    ``aiosqlite.connect`` is the open a cancellation can leak (omnilib/aiosqlite#259)."""
    import ast

    found = subprocess.run(["git", "-C", str(REPO), "grep", "-l", "aiosqlite", "--", "*.py", ":!tests"],
                           capture_output=True, text=True).stdout.split()
    direct = []
    for rel in found:
        if rel == "backend/core/aiosqlite_safe.py":
            continue
        for n in ast.walk(ast.parse((REPO / rel).read_text(encoding="utf-8"))):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "connect"
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "aiosqlite"):
                direct.append(f"{rel}:{n.lineno}")
    assert direct == [], direct


def test_an_open_cancelled_part_way_in_async_with_leaves_no_thread(tmp_path: Path, monkeypatch) -> None:
    """The same race as the awaited open, through ``async with`` (33 of the 42
    call sites open this way)."""
    import aiosqlite.core as core
    from backend.core import aiosqlite_safe

    real = core.Connection._connect

    async def opened_then_cancelled(self):
        await real(self)
        raise asyncio.CancelledError()
    monkeypatch.setattr(core.Connection, "_connect", opened_then_cancelled)
    before = _aiosqlite_threads()

    async def go() -> None:
        async with aiosqlite_safe.connect(str(tmp_path / "x.db")):
            pytest.fail("the body must not run when the open was cancelled")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert _gone(before, BUDGET / 4) == []



# -- 2026-11-22: a set-up that failed after the open left the connection open -------------
#    The oracle's store opened a corrupt file (sqlite opens anything), failed on
#    its first PRAGMA with the connection still in a local variable, and nothing
#    could close it. A test run that had printed its results never ended; the
#    kernel would have waited at its exit the same way. The set-up is part of
#    the open now (``connect(..., ready=)``).

def test_a_set_up_that_succeeds_hands_over_a_ready_connection(tmp_path: Path) -> None:
    from backend.core import aiosqlite_safe

    seen = []

    async def set_up(conn) -> None:
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("CREATE TABLE t (n INTEGER)")
        seen.append(conn)
    before = _aiosqlite_threads()

    async def go() -> None:
        db = await aiosqlite_safe.connect(str(tmp_path / "x.db"), ready=set_up)
        try:
            assert seen == [db]                              # the one connection, set up before it was handed over
            await db.execute("INSERT INTO t VALUES (1)")
        finally:
            await db.close()                                 # (a failing test must not also leave a thread)
        async with aiosqlite_safe.connect(str(tmp_path / "y.db"), ready=set_up) as other:
            assert seen[-1] is other                         # ...and before the body of an ``async with``
            await other.execute("INSERT INTO t VALUES (2)")
    asyncio.run(go())
    assert _gone(before, BUDGET / 4) == []


@pytest.mark.parametrize("failure", [RuntimeError("set-up failed"), asyncio.CancelledError()],
                         ids=["fails", "is cancelled"])
@pytest.mark.parametrize("how", ["awaited", "async with"])
def test_a_set_up_that_does_not_finish_closes_the_connection(tmp_path: Path, failure, how) -> None:
    from backend.core import aiosqlite_safe

    held = []

    async def set_up(conn) -> None:
        held.append(conn)
        await conn.execute("PRAGMA journal_mode=WAL")       # it really opened, and really ran something
        raise failure
    before = _aiosqlite_threads()

    async def go() -> None:
        if how == "awaited":
            await aiosqlite_safe.connect(str(tmp_path / "x.db"), ready=set_up)
        else:
            async with aiosqlite_safe.connect(str(tmp_path / "x.db"), ready=set_up):
                pytest.fail("the body must not run on a connection that is not ready")
    with pytest.raises(type(failure)):
        asyncio.run(go())
    assert len(held) == 1 and held[0]._connection is None    # closed, not only abandoned
    assert _gone(before, BUDGET / 4) == []


def test_a_corrupt_oracle_database_leaves_no_thread(tmp_path: Path) -> None:
    """The case as it happened: the file opens, its first PRAGMA says "file is
    not a database", and the store quarantines it. Its thread is gone whether
    or not anyone closes the store afterwards."""
    from backend.core.ouroboros import oracle_persistence as P

    db = tmp_path / "oracle.db"
    db.write_bytes(b"this is not a sqlite database at all \x00\x01\x02")
    before = _aiosqlite_threads()

    async def go():
        provider = P.AioSqliteProvider(db, integrity_timeout_s=5.0)
        loaded = await provider.load()
        return loaded, provider._conn                        # (never closed here)
    loaded, kept = asyncio.run(go())
    assert loaded is None and kept is None
    assert not db.exists() and any(p.name.startswith("oracle.db.corrupt.") for p in tmp_path.iterdir())
    assert _gone(before, BUDGET / 4) == []


def test_an_oracle_open_cancelled_during_its_set_up_leaves_no_thread(tmp_path: Path, monkeypatch) -> None:
    from backend.core.ouroboros import oracle_persistence as P

    real = P.AioSqliteProvider._configure

    async def cancelled_part_way(self, conn) -> None:
        await conn.execute("PRAGMA journal_mode=WAL")
        raise asyncio.CancelledError()
    monkeypatch.setattr(P.AioSqliteProvider, "_configure", cancelled_part_way)
    before = _aiosqlite_threads()

    async def go() -> None:
        provider = P.AioSqliteProvider(tmp_path / "oracle.db")
        await provider._conn_or_open()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert _gone(before, BUDGET / 4) == []
    monkeypatch.setattr(P.AioSqliteProvider, "_configure", real)

    async def works() -> None:                               # ...and the store opens normally afterwards
        provider = P.AioSqliteProvider(tmp_path / "oracle.db")
        try:
            conn = await provider._conn_or_open()
            assert conn is provider._conn and await provider._conn_or_open() is conn
            async with conn.execute("PRAGMA journal_mode") as cur:       # handed over set up, as before
                assert (await cur.fetchone())[0] == "wal"
            async with conn.execute("PRAGMA busy_timeout") as cur:
                assert (await cur.fetchone())[0] == provider._busy_timeout_ms
        finally:
            await provider.close()
    asyncio.run(works())
    assert _gone(before, BUDGET / 4) == []


def test_no_opened_connection_waits_in_a_local_variable() -> None:
    """Read from the source. An awaited open belongs to something that can
    close it the moment it exists: an ``async with``, a ``return``, or an
    attribute its owner's ``close()`` reaches. Kept in a local variable while
    more statements run, it is closed by nobody if one of them fails -- the
    set-up goes in ``ready=`` instead."""
    import ast

    listed = subprocess.run(["git", "grep", "-l", "-F", "aiosqlite_safe.connect(", "--", "*.py"],
                            cwd=REPO, capture_output=True, text=True, timeout=120).stdout.split()
    assert "backend/core/ouroboros/oracle_persistence.py" in listed and "backend/intelligence/learning_database.py" in listed
    waiting = []
    for rel in listed:
        if rel.startswith("tests/"):
            continue
        for node in ast.walk(ast.parse((REPO / rel).read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            value = node.value
            if (isinstance(value, ast.Await) and isinstance(value.value, ast.Call)
                    and ast.unparse(value.value.func) == "aiosqlite_safe.connect"):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(t, ast.Name) for t in targets):
                    waiting.append(f"{rel}:{node.lineno}")
    assert waiting == []
