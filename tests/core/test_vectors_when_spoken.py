"""The embedder is started as the user begins to speak, and what could not warm without it warms then."""
from __future__ import annotations

import asyncio
import time
import types

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.core import adaptive_exemplars as ax, turn_kind as tk, turn_trace, voice_memory as vm
from backend.core.adaptive_exemplars import Definition
from backend.core.embedder import shared
from backend.core.spatial import router


@pytest.fixture
def began(monkeypatch):
    asked = []
    monkeypatch.setattr(shared, "client", lambda: types.SimpleNamespace(prewarm=lambda: asked.append("embedder")))
    for name, module in (("spatial", router), ("kind", tk)):
        async def again(name=name):
            asked.append(name)
        monkeypatch.setattr(module, "warm_again", again)
    monkeypatch.setattr(vm, "get_voice_memory", lambda: types.SimpleNamespace(catch_up=lambda: asked.append("memory")))
    return asked


async def _speaks():
    async def speak(_key, _text):
        return True
    loop = mvl.VoiceLoop(speak=speak, processor=object())
    await loop.handle("speech_start", {"utterance_id": "u1"})
    while loop._tasks:
        await asyncio.gather(*list(loop._tasks))


def test_it_starts_when_the_user_begins_to_speak(began):
    asyncio.run(_speaks())
    assert began == ["embedder", "memory", "spatial", "kind"]


def test_with_no_embedder_the_turn_goes_on(monkeypatch):
    def none():
        raise shared.Unavailable("switched off")
    monkeypatch.setattr(shared, "client", none)
    asyncio.run(_speaks())


@pytest.mark.parametrize("module, kept", [(router, "_gate"), (tk, "_learner")])
def test_only_a_warming_that_failed_is_tried_again_and_once_at_a_time(monkeypatch, module, kept):
    tried, state = [], types.SimpleNamespace(failed=False)
    monkeypatch.setattr(module, kept, state)

    async def warm():
        tried.append(1)
        await asyncio.sleep(0)
    monkeypatch.setattr(module, "warm", warm)

    async def twice():
        await asyncio.gather(module.warm_again(), module.warm_again())
    asyncio.run(twice())
    assert tried == []
    state.failed = True
    asyncio.run(twice())
    assert tried == [1]


# -- the spatial router without an embedder ------------------------------------------

def _index_that(monkeypatch, error):
    def build(*_a, **_k):
        raise error
    monkeypatch.setattr(ax, "AdaptiveExemplarIndex", build)
    gate = router._Gate()
    monkeypatch.setattr(router, "_gate", gate)
    return gate


@pytest.mark.parametrize("error, dead", [(shared.Unavailable("memory is HIGH"), False), (RuntimeError("broken"), True)])
def test_an_embedder_that_is_not_there_does_not_end_the_router_for_the_session(monkeypatch, error, dead):
    gate = _index_that(monkeypatch, error)
    assert asyncio.run(router.warm()) is False
    assert (gate.dead, gate.failed) == (dead, not dead)


def test_a_warming_that_breaks_later_is_tried_again(monkeypatch):
    gate = router._Gate()
    gate.index = types.SimpleNamespace(orphans={"a": ("other", ())})
    monkeypatch.setattr(router, "_gate", gate)

    asked = []

    async def fails(index):
        asked.append(index)
        raise shared.Unavailable("gone")
    monkeypatch.setattr(tk, "relearn", fails)
    assert asyncio.run(router.warm()) is False and gate.failed and not gate.warmed
    assert asked == [gate.index]


# -- learned again in the new space ---------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    space = {"name": "old", "up": True}

    def embedded(self, texts, lane):
        if not space["up"]:
            raise shared.Unavailable("not now")
        return [[1.0, float(len(t))] for t in texts], space["name"]
    monkeypatch.setattr(ax.AdaptiveExemplarIndex, "_embedded", embedded)
    monkeypatch.setattr(shared, "space_digest", lambda: space["name"])
    monkeypatch.setattr(ax.AdaptiveExemplarIndex, "_dir", lambda self, role: tmp_path)
    monkeypatch.setattr(tk, "definitions", lambda typical, window: [Definition("a", tk.WORK, ("works",)),
                                                                     Definition("b", tk.DIRECT, ("says",))])
    monkeypatch.setattr(tk, "_read_traces", lambda: [])
    monkeypatch.setattr(turn_trace, "_WRITTEN", [])
    store = vm.VoiceMemory(tmp_path / "m.db", embed=lambda texts: [[1.0]] * len(texts), model="x")
    monkeypatch.setattr(vm, "get_voice_memory", lambda: store)
    tk.reset_for_tests()
    yield types.SimpleNamespace(space=space, store=store, file=tmp_path / "said.npz")
    tk.reset_for_tests()
    store.retire()


async def _boot(world, space, up=True):
    tk.reset_for_tests()
    world.space.update(name=space, up=up)
    return await tk.warm()


async def _learned(world):
    for n in ("one", "two"):
        world.store.record_turn(f"open the {n}", "ok", command_id=n, at=time.time() - 60)
    await world.store.settle()
    await _boot(world, "old")
    await tk.admit_into(tk._learner.index, {"one": (tk.WORK, ("x",)), "two": (tk.DIRECT, ())})


def test_what_was_learned_moves_to_the_new_space_from_the_turns_themselves(world):
    async def go():
        await _learned(world)
        world.store.amend_turn("two", "", interrupted="barge_in")          # memory no longer vouches for it
        await world.store.settle()
        assert await _boot(world, "new") is True
        held = {h[3]: (h[0], h[4]) for h in tk._learner.index._pool.values()}
        assert await _boot(world, "new") is True
        return held, tk._learner.index.refs(), tk._learner.index.orphans
    held, kept, orphans = asyncio.run(go())
    assert held == {"one": (tk.WORK, ("x",))} and kept == {"one"} and orphans == {}


def test_a_boot_needs_no_embedder_while_nothing_has_changed(world):
    async def go():
        await _learned(world)
        return await _boot(world, "old", up=False), tk._learner.index.refs()
    assert asyncio.run(go()) == (True, {"one", "two"})


def test_a_boot_without_the_embedder_loses_nothing_and_the_next_words_mend_it(world, monkeypatch):
    async def go():
        await _learned(world)
        monkeypatch.setattr(tk, "definitions", lambda typical, window: [Definition("a", tk.WORK, ("works otherwise",)),
                                                                         Definition("b", tk.DIRECT, ("says",))])
        before = world.file.read_bytes()
        assert await _boot(world, "old", up=False) is False
        assert world.file.read_bytes() == before and tk._learner.failed
        world.space["up"] = True
        await tk.warm_again()
        return tk._learner.warmed, tk._learner.index.refs()
    assert asyncio.run(go()) == (True, {"one", "two"})
