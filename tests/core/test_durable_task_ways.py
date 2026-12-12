"""The ways of doing a task that worked survive a restart (2026-11-15).

The plan cache was an in-memory ChromaDB collection from the day it was
written (``EphemeralClient``): every way JARVIS learned was gone at the next
restart, so a repeated request asked a model again. The ways now live in
JARVIS's one local memory (``voice_memory``'s ``plans``), each namespace apart,
counted when a replay works again and forgotten when one fails.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time

import pytest

from backend.core import voice_memory as vm
from backend.neural_mesh.agents import step_plan_cache as spc
from tests.support import fake_credentials as fake


@pytest.fixture
def path(tmp_path, monkeypatch):
    p = tmp_path / "mem" / "memory.db"
    monkeypatch.setenv(vm.PATH_ENV, str(p))
    monkeypatch.delenv("JARVIS_MEMORY_ENABLED", raising=False)
    vm.reset_for_tests()
    yield p
    vm.reset_for_tests()


def _process(path):
    """A fresh process's view of the store: its own memory and its own cache."""
    memory = vm.VoiceMemory(path, model="none")
    return memory, spc.StepPlanCache(memory)


def go(coro):
    return asyncio.run(coro)


STEPS = ["Click search bar", "Type Zach", "Press Enter"]


# ---------------------------------------------------------------- restart
def test_a_way_kept_by_one_process_is_replayed_by_the_next(path):
    async def first():
        memory, cache = _process(path)
        assert await cache.record_outcome("Send Zach hi", "WhatsApp", STEPS,
                                          replayed=False, replayed_whole=False, worked=True) == spc.KEPT
        await memory.close()

    async def after_restart():
        memory, cache = _process(path)
        try:
            assert await cache.get_cached_plan("send zach hi!", "whatsapp") == STEPS    # the same request
            assert await cache.get_cached_plan("Send Zach bye", "WhatsApp") is None     # another one
            kept = await memory.plan(spc.SIGHT_STEPS, spc.plan_key("WhatsApp", "Send Zach hi"))
            assert kept.verified_runs == 1 and kept.app == "WhatsApp" and kept.goal == "Send Zach hi"
        finally:
            await memory.close()
    go(first())
    go(after_restart())


@pytest.mark.asyncio
async def test_the_hands_learn_a_way_and_after_a_restart_do_it_without_a_brain_call(path, monkeypatch):
    """End to end: a run the brain chose is kept; a NEW process (new memory,
    new cache) replays it through the real hands with no brain call, counts
    it, and reports the task as done from the kept way."""
    from backend.core import app_hands as h, desktop_open, ghost_task
    from tests.core.test_app_hands import Actuator, Gate
    from tests.core.test_ghost_workspace_part4 import WINDOW, _renumbered

    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0")

    async def opened(name):
        return desktop_open.OpenOutcome(True, "app", name, name, "open -a")
    monkeypatch.setattr(desktop_open, "open_app", opened)
    written = {"elements": [*WINDOW["elements"][:2], {**WINDOW["elements"][2], "value": "milk"}]}
    learned = {"turns": [{"structure_digest": h.structure_of(WINDOW),
                          "ops": [h.describe_op({"op": "type", "id": "e3", "text": "milk", "mode": "replace_all"}, WINDOW),
                                  {"op": "done", "summary": "Wrote milk."}]}]}

    first_memory, first_cache = _process(path)
    monkeypatch.setattr(spc, "get_step_plan_cache", lambda: first_cache)
    chosen = h.HandsOutcome(h.DONE, "Notes", "Wrote milk.", [], record=learned)
    await ghost_task._keep_way("write milk", "Notes", chosen, None)
    await first_memory.close()                                      # the process ends

    memory, cache = _process(path)                                  # a new one starts
    monkeypatch.setattr(spc, "get_step_plan_cache", lambda: cache)
    way = await ghost_task._remembered_way("write milk", "Notes")
    assert way == learned

    async def never(*a, **k):
        raise AssertionError("the brain was asked for a way it had already learned")
    out = await h.operate("Notes", "write milk", actuator=Actuator([_renumbered(WINDOW), written]), gate=Gate(),
                          brain=never, replay=way)
    assert out.ok and out.replayed_turns == 1 and ghost_task._replayed_whole(out, way)
    await ghost_task._keep_way("write milk", "Notes", out, way)
    kept = await memory.plan(spc.AX_REPLAY, spc.plan_key("Notes", "write milk"))
    assert kept.verified_runs == 2                                   # taught once, worked again
    assert await cache.get_cached_plan("write milk", "Notes") is None   # never in the sight namespace
    await memory.close()


# ---------------------------------------------------------------- the one decision
def test_replays_are_counted_a_failed_one_forgets_and_the_next_way_that_works_is_kept(path):
    async def run():
        memory, cache = _process(path)
        key = spc.plan_key("Slack", "post standup")
        try:
            await cache.record_outcome("post standup", "Slack", STEPS, replayed=False, replayed_whole=False,
                                       worked=True)
            assert await cache.record_outcome("post standup", "Slack", STEPS, replayed=True,
                                              replayed_whole=True, worked=True) == spc.CONFIRMED
            assert (await memory.plan(spc.SIGHT_STEPS, key)).verified_runs == 2
            # The app changed: the replay failed -> forgotten, the next run plans live.
            assert await cache.record_outcome("post standup", "Slack", STEPS, replayed=True,
                                              replayed_whole=True, worked=False) == spc.FORGOTTEN
            assert await cache.get_cached_plan("post standup", "Slack") is None
            # The live run that then works is the way kept, counted afresh.
            new = ["Click the new composer", "Type standup", "Press Enter"]
            assert await cache.record_outcome("post standup", "Slack", new, replayed=False,
                                              replayed_whole=False, worked=True) == spc.KEPT
            kept = await memory.plan(spc.SIGHT_STEPS, key)
            assert kept.steps == new and kept.verified_runs == 1
            # Partly replayed, partly chosen afresh, and it worked: the new way
            # replaces the old one whole.
            newer = ["Click the new composer", "Type standup", "Click Send"]
            assert await cache.record_outcome("post standup", "Slack", newer, replayed=True,
                                              replayed_whole=False, worked=True) == spc.KEPT
            assert (await memory.plan(spc.SIGHT_STEPS, key)).steps == newer
            # A failed run with nothing replayed changes nothing.
            assert await cache.record_outcome("post standup", "Slack", newer, replayed=False,
                                              replayed_whole=False, worked=False) == spc.UNCHANGED
            assert (await memory.plan(spc.SIGHT_STEPS, key)).steps == newer
        finally:
            await memory.close()
    go(run())


def test_the_namespaces_never_read_each_other(path):
    async def run():
        memory, cache = _process(path)
        try:
            await cache.store_plan("write milk", "Notes", ["sight step"])
            await cache.store_plan("write milk", "Notes", ['{"turns": []}'], keyspace=spc.AX_REPLAY)
            assert await cache.get_cached_plan("write milk", "Notes") == ["sight step"]
            assert await cache.get_cached_plan("write milk", "Notes", keyspace=spc.AX_REPLAY) == ['{"turns": []}']
            assert await cache.invalidate("write milk", "Notes", keyspace=spc.AX_REPLAY) is True
            assert await cache.get_cached_plan("write milk", "Notes") == ["sight step"]
            assert await cache.plan_count(spc.SIGHT_STEPS) == 1 and await cache.plan_count() == 1
        finally:
            await memory.close()
    go(run())


# ---------------------------------------------------------------- what is not kept
def test_a_way_that_holds_a_secret_is_not_kept(path):
    async def run():
        memory, cache = _process(path)
        try:
            secret = ["Click the token field", f"Type {fake.ANTHROPIC_KEY}", "Press Enter"]
            assert await cache.store_plan("set the key", "Terminal", secret) is False
            assert await cache.get_cached_plan("set the key", "Terminal") is None
        finally:
            await memory.close()
    go(run())


def test_memory_switched_off_keeps_no_way(path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_ENABLED", "false")

    async def run():
        memory, cache = _process(path)
        try:
            assert await cache.record_outcome("g", "Notes", STEPS, replayed=False, replayed_whole=False,
                                              worked=True) == spc.UNCHANGED
            assert await cache.get_cached_plan("g", "Notes") is None and await cache.plan_count() == 0
        finally:
            await memory.close()
    go(run())
    assert not path.exists()                     # nothing was even opened


def test_an_unreadable_way_is_dropped_and_the_run_plans_live(path):
    async def run():
        memory, cache = _process(path)
        await cache.store_plan("g", "Notes", STEPS)
        await memory.close()
        db = sqlite3.connect(str(path))
        db.execute("UPDATE plans SET steps = 'not json'")
        db.commit()
        db.close()
        memory, cache = _process(path)
        try:
            assert await cache.get_cached_plan("g", "Notes") is None
            assert await cache.plan_count() == 0                  # healed: the bad row is gone
        finally:
            await memory.close()
    go(run())


def test_a_way_not_worked_again_within_the_retention_is_dropped_at_open(path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_PLAN_RETENTION_DAYS", "10")

    async def run():
        memory, cache = _process(path)
        old = time.time() - 11 * 86400
        await memory.keep_plan(spc.SIGHT_STEPS, spc.plan_key("Notes", "old"), app="Notes", goal="old",
                               steps=STEPS, at=old)
        await cache.store_plan("fresh", "Notes", STEPS)
        await memory.close()
        memory, cache = _process(path)
        try:
            assert await cache.get_cached_plan("old", "Notes") is None
            assert await cache.get_cached_plan("fresh", "Notes") == STEPS
        finally:
            await memory.close()
    go(run())


def test_a_store_that_cannot_be_used_is_a_miss_never_a_failure():
    class Broken:
        async def plan(self, *a, **k):
            raise sqlite3.DatabaseError("file is not a database")
        keep_plan = confirm_plan = forget_plan = plan_count = plan

    cache = spc.StepPlanCache(Broken())

    async def run():
        assert await cache.get_cached_plan("g", "Notes") is None
        assert await cache.store_plan("g", "Notes", STEPS) is False
        assert await cache.record_outcome("g", "Notes", STEPS, replayed=True, replayed_whole=True,
                                          worked=False) == spc.UNCHANGED
        assert await cache.plan_count() == 0
    go(run())


def test_the_file_stays_private(path):
    async def run():
        memory, cache = _process(path)
        await cache.store_plan("g", "Notes", STEPS)
        await memory.close()
    go(run())
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert oct(os.stat(path.parent).st_mode & 0o777) == "0o700"


def test_no_second_store_or_embedder_remains():
    """One local store: the cache imports no store or model of its own."""
    import ast
    import inspect
    imported = set()
    for node in ast.walk(ast.parse(inspect.getsource(spc))):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not imported & {"chromadb", "sentence_transformers", "sqlite3", "numpy"}, imported
    assert "backend.core.voice_memory" in imported
