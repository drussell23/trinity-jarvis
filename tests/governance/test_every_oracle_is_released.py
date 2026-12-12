"""Every Oracle a process builds is known, so none can keep the interpreter from exiting.

An Oracle's store is an aiosqlite connection: a NON-daemon thread until it is
closed. Test files that built an Oracle and did not release it never exited
(``test_oracle_cache_atomic`` and ``test_oracle_cache_symmetry`` hung every
run that included them). The Oracle keeps a register; the test session's own
fixture releases what a test left.
"""
from __future__ import annotations

import asyncio
import gc
import subprocess
import sys
import textwrap
from pathlib import Path

import backend.core.ouroboros.oracle as O

ROOT = Path(__file__).resolve().parents[2]


def test_an_oracle_is_on_the_register_while_it_is_referenced_and_off_it_after():
    before = len(O.live_oracles())
    built = O.TheOracle()
    assert built in O.live_oracles() and len(O.live_oracles()) == before + 1
    bare = O.TheOracle.__new__(O.TheOracle)                                # never built: holds nothing to release
    assert bare not in O.live_oracles()
    del built
    gc.collect()
    assert len(O.live_oracles()) == before


def test_releasing_all_releases_each_once_more_safely_and_says_how_many(monkeypatch):
    released = []

    async def release(self):
        released.append(self)
    monkeypatch.setattr(O.TheOracle, "release_resources", release)
    for stale in O.live_oracles():
        O._LIVE.discard(stale)
    one, two = O.TheOracle(), O.TheOracle()
    assert asyncio.run(O.release_all()) == 2 and set(map(id, released)) == {id(one), id(two)}
    assert asyncio.run(O.release_all()) == 2                               # idempotent: asked again, done again
    del one, two
    released.clear()                                                       # the last references to them
    gc.collect()
    assert asyncio.run(O.release_all()) == 0


def test_the_session_fixture_is_wired_to_the_register():
    conftest = (ROOT / "tests" / "conftest.py").read_text()
    at = conftest.index("def _every_oracle_a_test_builds_is_released():")
    body = conftest[at:conftest.index("@pytest.fixture", at)]
    assert "module.live_oracles()" in body and "module.release_all()" in body and "autouse=True" in conftest[at - 40:at]


CHILD = textwrap.dedent('''
    import asyncio, sys
    sys.path.insert(0, {root!r})
    import backend.core.ouroboros.oracle as O
    from backend.core.ouroboros import oracle_persistence as op

    async def go():
        O.OracleConfig.SQLITE_DB_FILE = __import__("pathlib").Path({db!r})
        oracle = O.TheOracle()
        oracle._persistence, oracle._persistence_built = op.AioSqliteProvider({db!r}), True
        await oracle._persistence.set_meta("k", "v")              # the connection thread is running now
        print("open", flush=True)
        if {release!r}:
            print("released", await O.release_all(), flush=True)
        return oracle
    kept = asyncio.run(go())
    print("end of script", flush=True)
''')


def child(tmp_path, *, release: bool):
    return subprocess.Popen(
        [sys.executable, "-B", "-c", CHILD.format(root=str(ROOT), db=str(tmp_path / "oracle.db"), release=release)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        env={**__import__("os").environ, "PYTHONDONTWRITEBYTECODE": "1"})


def test_a_process_that_releases_its_oracles_exits_and_one_that_does_not_never_does(tmp_path):
    """The fault and its cure, in real processes. (The one left hanging is killed here.)"""
    if not __import__("backend.core.ouroboros.oracle_persistence", fromlist=["x"]).AIOSQLITE_AVAILABLE:
        import pytest
        pytest.skip("aiosqlite is not installed")
    cured = child(tmp_path / "a", release=True) if (tmp_path / "a").mkdir() is None else None
    out, _ = cured.communicate(timeout=120)
    assert cured.returncode == 0 and out.split() == ["open", "released", "1", "end", "of", "script"]
    (tmp_path / "b").mkdir()
    hung = child(tmp_path / "b", release=False)
    try:
        lines = [hung.stdout.readline().strip(), hung.stdout.readline().strip()]
        assert lines == ["open", "end of script"]                          # the script is over...
        try:
            hung.wait(timeout=5)
            exited = True
        except subprocess.TimeoutExpired:
            exited = False
        assert exited is False                                             # ...and the interpreter cannot leave
    finally:
        hung.kill()
        hung.wait()
