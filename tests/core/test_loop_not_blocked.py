"""The paths that held the event loop on 2026-12-27 no longer do.

Each test puts a deliberately slow piece of work behind the path (a walk, an
import, a constructor: hundreds of milliseconds) and measures the loop's own
heartbeat while the path runs. The bound is the policy's
``measured_run.loop.stall_threshold_ms`` -- what the benchmark itself calls a
stall -- so the test and the measured run cannot disagree about it.
"""
from __future__ import annotations

import ast
import asyncio
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

# Loaded before any loop is timed, as in a running kernel (importing the thread manager alone is ~90 ms, once).
from backend.core import async_offload, thread_manager  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
SLOW_S = 0.3


def bound_s() -> float:
    policy = yaml.safe_load((ROOT / "backend/core/ouroboros/governance/brain_selection_policy.yaml").read_text())
    return policy["measured_run"]["loop"]["stall_threshold_ms"] / 1000.0


async def worst_gap(work) -> float:
    """Run *work* (a coroutine function) and return the longest the loop went without a turn."""
    worst, last, done = [0.0], [time.perf_counter()], asyncio.Event()

    async def beat():
        while not done.is_set():
            await asyncio.sleep(0.002)
            now = time.perf_counter()
            worst[0], last[0] = max(worst[0], now - last[0]), now
    beating = asyncio.ensure_future(beat())
    await asyncio.sleep(0.01)
    worst[0], last[0] = 0.0, time.perf_counter()
    try:
        await work()
    finally:
        done.set()
        await beating
    return worst[0]


def test_the_measure_itself_sees_a_blocked_loop():
    async def blocks():
        time.sleep(SLOW_S)
    assert asyncio.run(worst_gap(blocks)) > bound_s()


# -- stale bytecode --------------------------------------------------------------------------------------------

def test_pruning_stale_bytecode_asked_on_the_loop_does_not_hold_it(monkeypatch, tmp_path):
    from backend.core import bytecode_hygiene as bh
    walks = []

    def slow_walk(root):
        walks.append(threading.current_thread() is threading.main_thread())
        time.sleep(SLOW_S)
        return bh.PruneResult(removed=3)
    monkeypatch.setattr(bh, "prune_unvalidatable_bytecode", slow_walk)

    async def asked_three_times():
        assert [bh.prune_off_loop(tmp_path) for _ in range(3)] == [0, 0, 0]      # answered now
        await asyncio.sleep(SLOW_S + 0.15)
    assert asyncio.run(worst_gap(asked_three_times)) < bound_s()
    assert walks == [False], "one walk for a root at a time, never on the loop's thread"
    assert not bh._WALKING, "a finished walk is forgotten, so the next clean-up walks again"
    assert bh.prune_off_loop(tmp_path) == 3 and walks == [False, True]             # no loop here: done and counted


def test_the_cleanup_manager_prunes_through_the_off_loop_door():
    source = (ROOT / "backend/process_cleanup_manager.py").read_text()
    method = source[source.index("def _prune_unvalidatable_bytecode"):][:600]
    assert "prune_off_loop(" in method and "prune_unvalidatable_bytecode(" not in method.split('"""')[2]


# -- the model selector ----------------------------------------------------------------------------------------

def test_building_the_model_selector_imports_nothing_heavy():
    tree = ast.parse((ROOT / "backend/intelligence/model_selector.py").read_text())
    init = next(n for cls in ast.walk(tree) if isinstance(cls, ast.ClassDef) and cls.name == "IntelligentModelSelector"
                for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__")
    assert not [n for n in ast.walk(init) if isinstance(n, (ast.Import, ast.ImportFrom))]


def test_the_selectors_intent_model_is_made_once_off_the_loop(monkeypatch):
    from backend.core import async_offload
    from backend.intelligence import model_selector as ms
    made = []

    class Slow:
        def __init__(self):
            made.append(threading.current_thread() is threading.main_thread())
            time.sleep(SLOW_S)

        def predict_intent(self, query):
            return {"intent": "code", "confidence": 0.9}

    async def slow_import(dotted, *names):
        await async_offload.call_off_loop(time.sleep, SLOW_S)
        return Slow
    monkeypatch.setattr(async_offload, "import_off_loop", slow_import)
    selector = ms.IntelligentModelSelector.__new__(ms.IntelligentModelSelector)
    selector._cai_owed, selector._cai_making = True, None                     # as its constructor leaves it
    answers = []

    async def three_ask_at_once():
        answers.extend(await asyncio.gather(*(selector._classify_intent("write a function") for _ in range(3))))
    assert asyncio.run(worst_gap(three_ask_at_once)) < bound_s()
    assert made == [False] and answers == ["code"] * 3


def test_a_selector_whose_intent_model_cannot_be_made_still_classifies(monkeypatch):
    from backend.core import async_offload
    from backend.intelligence import model_selector as ms

    async def broken(dotted, *names):
        raise ImportError("no such module")
    monkeypatch.setattr(async_offload, "import_off_loop", broken)
    selector = ms.IntelligentModelSelector.__new__(ms.IntelligentModelSelector)
    selector._cai_owed, selector._cai_making = True, None                     # as its constructor leaves it
    assert isinstance(asyncio.run(selector._classify_intent("hello there")), str)
    assert selector._cai is None


def test_a_selector_told_it_has_no_intent_model_never_makes_one(monkeypatch):
    """`selector._cai = None` is a decision (tests and callers force the keyword rules with it)."""
    from backend.core import async_offload
    from backend.intelligence import model_selector as ms

    async def never(dotted, *names):
        raise AssertionError("an intent model was made")
    monkeypatch.setattr(async_offload, "import_off_loop", never)
    selector = ms.IntelligentModelSelector.__new__(ms.IntelligentModelSelector)
    selector._cai_owed, selector._cai_making = True, None
    selector._cai = None
    assert asyncio.run(selector._intent_model()) is None
    bare = ms.IntelligentModelSelector.__new__(ms.IntelligentModelSelector)      # made without its constructor
    assert asyncio.run(bare._intent_model()) is None


# -- the app library, the topology -----------------------------------------------------------------------------

def test_the_app_library_is_imported_off_the_loop(monkeypatch):
    from backend.core import async_offload
    from backend.voice import asr_context
    asked = []

    class Library:
        _app_catalog, _resolution_cache = {}, {}

        async def refresh_async(self):
            return None

    async def off_loop(dotted, *names):
        asked.append((dotted, names))
        return lambda: Library()
    monkeypatch.setattr(async_offload, "import_off_loop", off_loop)
    asyncio.run(asr_context.app_library_inventory())
    assert asked == [("backend.system.app_library", ("get_app_library",))]


def test_the_provider_topology_does_not_parse_the_policy_file_a_second_time(monkeypatch):
    from backend.core import policy_file
    from backend.core.ouroboros.governance import provider_topology as pt
    shipped = yaml.safe_load(policy_file.location().read_text())
    expected = pt._parse_topology(shipped)

    def never(*a, **k):
        raise AssertionError("the policy file was parsed again")
    monkeypatch.setattr(yaml, "safe_load", never)
    monkeypatch.setattr(yaml, "load", never)
    monkeypatch.setattr(policy_file, "sections", lambda: dict(shipped))
    assert pt._load_topology() == expected


def test_a_policy_file_that_cannot_be_read_leaves_the_topology_disabled(monkeypatch):
    from backend.core import policy_file
    from backend.core.ouroboros.governance import provider_topology as pt

    def gone():
        raise OSError("half written")
    monkeypatch.setattr(policy_file, "sections", gone)
    assert pt._load_topology() is pt._EMPTY_TOPOLOGY


# -- the footprint read ----------------------------------------------------------------------------------------

def _turns_given_away(read, calls=2000):
    """How often another thread got the interpreter while this one made *calls* reads.

    Forced switches are put out of the picture (a long switch interval), so the
    other thread runs only when a read OFFERS it the lock; it takes one step
    and gives the lock straight back."""
    turns, stop, saved = [0], threading.Event(), sys.getswitchinterval()

    def other():
        while not stop.is_set():
            turns[0] += 1
            time.sleep(0)                                   # hand it back at once
    sys.setswitchinterval(30.0)
    waiting = threading.Thread(target=other, daemon=True)
    try:
        waiting.start()
        before = turns[0]
        for _ in range(calls):
            read()
        return turns[0] - before
    finally:
        sys.setswitchinterval(saved)
        stop.set()
        waiting.join(timeout=5)


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS backend")
def test_reading_the_footprint_does_not_offer_the_interpreter_to_other_threads():
    """The import ledger reads it twice an import: each read was a point where
    the event loop's thread gave the interpreter away and waited to get it back."""
    import os
    from backend.core.sovereign_observer import darwin
    pid = os.getpid()
    assert darwin.usage(pid) is not None
    given = _turns_given_away(lambda: darwin.usage(pid))
    assert given <= 3, f"2000 reads gave the interpreter away {given} times"       # none, when the lock is kept


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS backend")
def test_the_measure_sees_a_read_that_does_offer_the_interpreter():
    import ctypes
    import os
    from backend.core.sovereign_observer import darwin
    raw = ctypes.create_string_buffer(512)
    offering = darwin._libc().proc_pid_rusage                # the handle that releases the lock
    assert _turns_given_away(lambda: offering(os.getpid(), 4, raw)) > 20         # hundreds to thousands, by load
