"""The vectors of what is remembered: made after the words are kept, and never waited for."""
from __future__ import annotations

import asyncio
import sqlite3
import types

import numpy as np
import pytest

from backend.core import voice_memory as vm
from backend.core.embedder import shared

WORDS = ("tea", "coffee", "parking", "garage", "blue")


class Embedder:
    """Stands for shared.client(): a word is a direction. Keeps what it was asked, and on which lane."""

    def __init__(self):
        self.asked, self.digest, self.up, self.held = [], "space-one", True, None

    async def embed_named_async(self, texts, lane):
        self.asked.append((list(texts), lane))
        if self.held is not None:
            await self.held.wait()
        if not self.up:
            raise shared.Unavailable("not now")
        rows = np.array([[float(w in t.lower()) for w in WORDS] + [0.01] for t in texts], np.float32)
        return rows / np.linalg.norm(rows, axis=1, keepdims=True), types.SimpleNamespace(digest=self.digest)

    def texts(self, lane):
        return [t for texts, on in self.asked for t in texts if on == lane]


@pytest.fixture
def embedder(monkeypatch):
    made = Embedder()
    monkeypatch.setattr(shared, "client", lambda: made)
    monkeypatch.setattr(shared, "space_digest", lambda: made.digest)
    return made


@pytest.fixture
async def store(tmp_path, embedder):
    made = vm.VoiceMemory(tmp_path / "m.db")
    yield made
    await made.close()


async def _labels(store):
    return dict(await store._run(lambda: store._conn().execute(
        "SELECT model, COUNT(*) FROM vectors GROUP BY model").fetchall()))


async def _kept_by_an_older_jarvis(store, *facts):
    for fact in facts:
        await store.remember(fact)
    await store.filled()

    def label():
        store._conn().execute("UPDATE vectors SET model = 'BAAI/bge-small-en-v1.5'")
        store._conn().commit()
        store._forget_cached_vectors()
    await store._run(label)


async def test_a_question_goes_on_the_voice_lane_and_what_is_kept_on_the_other(store, embedder):
    await store.remember("I take tea at four")
    await store.filled()
    found = await store.recall("when is tea", floor=0.9, need_meaning=True)
    assert [m.text for m in found] == ["I take tea at four"] and found[0].similarity > 0.9
    assert embedder.texts(shared.INTERACTIVE) == ["when is tea"]
    assert "I take tea at four" in embedder.texts(shared.BACKGROUND)
    assert await _labels(store) == {"space-one": 1}


async def test_keeping_something_never_waits_for_its_vector(store, embedder):
    embedder.held = asyncio.Event()
    await asyncio.wait_for(store.remember("the garage is open"), 2)
    store.record_turn("where is parking", "on level 3")
    await asyncio.wait_for(store.settle(), 2)
    assert await _labels(store) == {}
    embedder.held.set()
    await store.filled()
    assert await _labels(store) == {"space-one": 2}


async def test_a_held_embedder_holds_nobody_else_who_reads(store, embedder):
    await store.remember("the garage is open")
    embedder.held = asyncio.Event()
    asking = asyncio.ensure_future(store.recall("garage"))
    assert len(await asyncio.wait_for(store.active_facts(), 0.2)) == 1
    embedder.held.set()
    await asking


async def test_a_question_whose_vector_is_late_is_answered_by_words_in_time(store, embedder, monkeypatch):
    await store.remember("the garage is open")
    await store.filled()
    embedder.held = asyncio.Event()
    real = vm._bound
    monkeypatch.setattr(vm, "_bound", lambda name: 0.02 if name == "query_vector_timeout_s" else real(name))
    found = await asyncio.wait_for(store.recall("garage", need_meaning=True), 2)
    assert [m.text for m in found] == ["the garage is open"] and found[0].similarity is None
    embedder.held.set()


def test_the_vectors_limit_leaves_a_turn_time_for_the_words():
    assert 0 < vm._bound("query_vector_timeout_s") < vm.recall_timeout_s()


async def test_what_has_no_vector_yet_is_found_by_words(store, embedder):
    await _kept_by_an_older_jarvis(store, "I take tea at four")
    embedder.held = asyncio.Event()                  # the old rows cannot be made again yet
    asking = asyncio.ensure_future(store.recall("tea", floor=0.9, need_meaning=True))
    await asyncio.sleep(0)
    embedder.held.set()
    found = await asking
    assert [(m.text, m.similarity) for m in found] == [("I take tea at four", None)]


@pytest.mark.parametrize("up", [True, False])
async def test_a_time_finds_what_has_no_vector_and_shares_no_word(store, embedder, up):
    async def nothing(kind=None):
        return False
    store._fill_once = nothing
    await store._run(store._record_activity, 1_000.0, 4_000.0, "Numbers", "Budget")
    await store._run(store._record_activity, 1_500.0, 4_200.0, "Pages", "Thesis")
    await store._run(store._record_activity, 5_000.0, 9_000.0, "Safari", "Flights")
    embedder.up = up
    found = await store.recall("what was I working on", kinds=(vm.ACTIVITY,), since=3_500.0, until=4_500.0)
    assert [m.text for m in found] == ["Pages: Thesis", "Numbers: Budget"]
    assert await store.recall("what was I working on", kinds=(vm.ACTIVITY,)) == []
    assert await store.recall("what was I working on", kinds=(vm.ACTIVITY,), until=4_500.0, need_meaning=True) == []


async def test_vectors_of_another_space_are_made_again_when_a_question_meets_them(store, embedder):
    await _kept_by_an_older_jarvis(store, "I take tea at four", "parking is on level 3")
    await store.recall("tea")
    await store.filled()
    assert await _labels(store) == {"space-one": 2}
    assert (await store.recall("tea", floor=0.9, need_meaning=True))[0].similarity > 0.9


async def test_a_new_space_is_never_compared_with_the_old_ones_vectors(store, embedder):
    await store.remember("I take tea at four")
    await store.filled()
    assert (await store.recall("tea"))[0].similarity is not None
    embedder.digest = "space-two"
    assert (await store.recall("tea"))[0].similarity is None
    await store.filled()
    assert await _labels(store) == {"space-two": 1} and (await store.recall("tea"))[0].similarity is not None


async def test_what_could_not_be_made_is_made_once_the_embedder_is_back(store, embedder):
    embedder.up = False
    await store.remember("I take tea at four")
    await store.filled()
    assert await _labels(store) == {}
    embedder.up = True
    await store.recall("coffee")
    await store.filled()
    assert await _labels(store) == {"space-one": 1}


async def test_any_later_use_gives_what_is_missing_its_vector(store, embedder):
    embedder.up = False
    await store.remember("I take tea at four")
    await store.filled()
    embedder.up = True
    await store.active_facts()                       # asks nothing of the embedder itself
    await store.filled()
    assert await _labels(store) == {"space-one": 1}


async def test_a_turn_kept_in_the_background_gets_its_vector_with_no_other_use(store, embedder):
    store.record_turn("where is parking", "on level 3")
    await store.filled()
    assert await _labels(store) == {"space-one": 1}


async def test_what_is_noted_of_the_screen_asks_nothing_of_the_embedder(store, embedder):
    """A note a minute would start it at boot and never let it leave."""
    store.record_activity(1_000.0, 4_000.0, "Numbers", "parking costs")
    await store.filled()
    await store.active_facts()                       # nor does a later use that asks for no vector
    await store.filled()
    assert embedder.asked == [] and await _labels(store) == {}


@pytest.mark.parametrize("use", ["speaks", "keeps a fact"])
async def test_the_notes_get_their_vectors_when_it_is_up_for_something_else(store, embedder, use):
    store.record_activity(1_000.0, 4_000.0, "Numbers", "parking costs")
    await store.settle()
    if use == "speaks":
        store.catch_up()
    else:
        await store.remember("I take tea at four")
    await store.filled()
    found = await store.recall("parking", kinds=(vm.ACTIVITY,), floor=0.9, need_meaning=True)
    assert [m.similarity > 0.9 for m in found] == [True]


async def test_a_note_does_not_make_what_still_waits_be_forgotten(store, embedder):
    embedder.up = False
    await store.remember("I take tea at four")
    await store.filled()
    store.record_activity(1_000.0, 4_000.0, "Numbers", "parking costs")
    await store.settle()
    embedder.up = True
    await store.active_facts()
    await store.filled()
    assert await _labels(store) == {"space-one": 2}


async def test_with_the_memory_switched_off_nothing_is_caught_up(store, embedder, monkeypatch):
    store.record_activity(1_000.0, 4_000.0, "Numbers", "parking costs")
    await store.settle()
    monkeypatch.setenv("JARVIS_MEMORY_ENABLED", "false")
    store.catch_up()
    await store.filled()
    assert embedder.asked == []


async def test_catching_up_with_nothing_missing_starts_nothing(store, embedder):
    await store.remember("I take tea at four")
    await store.filled()
    embedder.asked.clear()
    store._space = ""                                # as after a start
    store.catch_up()
    await store.filled()
    assert embedder.asked == [] and store._space == "space-one"


async def test_all_of_it_is_made_again_in_parts_facts_first(store, embedder, monkeypatch):
    for n in range(5):
        await store._run(store._record_activity, 1.0 + n, 2.0 + n, "Editor", f"tea {n}")
    await _kept_by_an_older_jarvis(store, "I take tea at four")
    real = vm._bound
    monkeypatch.setattr(vm, "_bound", lambda name: 2 if name == "fill_rows" else real(name))
    embedder.asked.clear()
    await store.recall("tea")
    await store.filled()
    parts = [texts for texts, lane in embedder.asked if lane == shared.BACKGROUND]
    assert max(map(len, parts)) == 2 and parts[0][0] == "I take tea at four"
    assert await _labels(store) == {"space-one": 6}


async def test_a_fact_is_forgotten_by_meaning_though_its_vector_was_still_to_come(store, embedder):
    await _kept_by_an_older_jarvis(store, "parking is on level 3", "I take tea at four")
    assert await store.forget("the parking place") == "parking is on level 3"      # not its words


async def test_a_fact_with_no_vector_is_not_forgotten_over_one_shared_word(store, embedder):
    await store.remember("the blue bin goes out on Monday")
    await store.filled()
    embedder.digest = "space-two"

    async def nothing(kind=None):
        return False
    store._fill_once = nothing
    assert await store.forget("my blue car") == ""
    assert len(await store.active_facts()) == 1


async def test_a_row_that_changed_while_its_vector_was_made_does_not_get_it(store, embedder):
    embedder.held = asyncio.Event()
    await store.remember("I take tea at four")
    while not embedder.asked:
        await asyncio.sleep(0)
    rows = await store._run(store._unfilled_rows, "space-one", None)
    await store._run(store._forget, "tea", None)
    await store._run(store._keep_vectors, rows, np.ones((1, 6), np.float32), "space-one")
    assert await _labels(store) == {}
    embedder.held.set()


async def test_a_row_whose_words_changed_meanwhile_does_not_get_the_old_words_vector(store, embedder):
    embedder.up = False
    await store.remember("I take tea at four")
    await store.filled()
    rows = await store._run(store._unfilled_rows, "space-one", None)
    await store._run(lambda: (store._conn().execute("UPDATE memory_text SET text = 'coffee'"), store._conn().commit()))
    await store._run(store._keep_vectors, rows, np.ones((1, 6), np.float32), "space-one")
    assert await _labels(store) == {}


async def test_a_row_written_again_loses_the_vector_of_its_old_words(store, embedder):
    await store.remember("I take tea at four")
    await store.filled()
    await store.recall("tea")
    assert store._vectors                            # it is in memory too
    embedder.held = asyncio.Event()
    await store._run(lambda: (store._index(vm.FACT, 1, "coffee"), store._conn().commit()))
    assert await _labels(store) == {} and not store._vectors
    embedder.held.set()


async def test_closing_does_not_wait_for_vectors(tmp_path, embedder):
    embedder.held = asyncio.Event()
    store = vm.VoiceMemory(tmp_path / "c.db")
    await store.remember("I take tea at four")
    await asyncio.wait_for(store.close(), 2)
    assert store._db is None and store._filling.done()


async def test_an_extraction_taken_back_leaves_recall_working(store, embedder, monkeypatch):
    """It left the vectors in memory as None: every later recall by meaning failed."""
    await store.remember("I take tea at four")
    await store.filled()

    def broken(*_a):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(store, "_stale_in", broken)
    with pytest.raises(sqlite3.OperationalError):
        await store.commit_extraction({}, [], [], served_by="x")
    assert (await store.recall("tea"))[0].similarity is not None


async def test_only_one_filling_at_a_time_and_it_sees_what_came_meanwhile(store, embedder):
    embedder.held = asyncio.Event()
    await store.remember("I take tea at four")
    first = store._filling
    await store.remember("parking is on level 3")
    assert store._filling is first
    embedder.held.set()
    await store.filled()
    assert await _labels(store) == {"space-one": 2}


async def test_no_model_is_loaded_in_this_process(store, embedder):
    from pathlib import Path
    source = Path(vm.__file__).read_text(encoding="utf-8")
    assert "semantic_index" not in source and "embed_named_async" in source
