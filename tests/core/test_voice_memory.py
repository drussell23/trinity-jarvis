"""What JARVIS remembers across sessions: every turn and the user's facts, in
one local SQLite file, recalled by meaning and by words through the
assistant's own embedder (2026-11-13: nothing outlived the process)."""
from __future__ import annotations

import asyncio
import os
import stat
import time

import pytest

from backend.core import voice_memory as vm
from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder
from tests.support import fake_credentials as fake


@pytest.fixture
def embed():
    """A deterministic stand-in for the shared embedder (word hashing)."""
    hashing = _StdlibHashingEmbedder()
    calls = []

    def run(texts):
        calls.append(list(texts))
        return hashing.embed(texts)
    run.calls = calls
    return run


@pytest.fixture
def store(tmp_path, embed, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_RECALL_MIN_SIMILARITY", "0.2")
    monkeypatch.setenv("JARVIS_MEMORY_FORGET_SIMILARITY", "0.3")
    made = []

    def make():
        memory = vm.VoiceMemory(tmp_path / "mem" / "memory.db", embed=embed, model="hashing")
        made.append(memory)
        return memory
    return make


def go(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- turns outlive the process
def test_a_turn_is_kept_and_recalled_by_a_later_process(store):
    async def first():
        memory = store()
        memory.record_turn("find my three biggest files in downloads", "The biggest is Codex.dmg.",
                           [{"name": "run_command", "arguments": {"command": "du"},
                             "outcome": ["Done: listed files"]}])
        await memory.settle()
        await memory.close()
    go(first())

    async def later():
        memory = store()
        found = await memory.recall("what were my biggest downloads files")
        await memory.close()
        return found
    found = go(later())
    assert found and found[0].kind == vm.TURN
    assert "user: find my three biggest files" in found[0].text and "JARVIS: The biggest is Codex.dmg." in found[0].text
    assert "did: run_command -> Done: listed files" in found[0].text


def test_recording_never_waits_on_the_write(tmp_path, monkeypatch):
    def slow(texts):
        time.sleep(0.4)
        return _StdlibHashingEmbedder().embed(texts)

    async def scenario():
        memory = vm.VoiceMemory(tmp_path / "m.db", embed=slow, model="hashing")
        started = time.monotonic()
        memory.record_turn("hello there", "Hi.")
        returned = time.monotonic() - started
        ticks = 0
        end = time.monotonic() + 0.3
        while time.monotonic() < end:              # the loop keeps running meanwhile
            await asyncio.sleep(0.01)
            ticks += 1
        await memory.settle()
        found = await memory.recall("hello")
        await memory.close()
        return returned, ticks, found
    returned, ticks, found = go(scenario())
    assert returned < 0.05 and ticks > 10 and found


def test_the_current_conversation_is_left_out_of_recall(store):
    async def scenario():
        memory = store()
        memory.record_turn("what is the weather in paris", "Sunny.", at=1000.0)
        memory.record_turn("what is the weather in paris again", "Still sunny.", at=5000.0)
        await memory.settle()
        found = await memory.recall("weather paris", before=4000.0, kinds=(vm.TURN,))
        await memory.close()
        return found
    found = go(scenario())
    assert [m.at for m in found] == [1000.0]


def test_recall_within_a_time_span(store):
    async def scenario():
        memory = store()
        memory.record_turn("book a table at noma", "Done.", at=1_000.0)
        memory.record_turn("book a table at geranium", "Done.", at=90_000.0)
        await memory.settle()
        found = await memory.recall("book a table", since=50_000.0)
        await memory.close()
        return found
    assert [m.at for m in go(scenario())] == [90_000.0]


# ---------------------------------------------------------------- facts
def test_a_fact_is_remembered_updated_and_forgotten(store):
    async def scenario():
        memory = store()
        first = await memory.remember("my sister Ana's birthday is June 3")
        again = await memory.remember("My sister Ana's birthday is June 3")
        moved = await memory.remember("my sister Ana's birthday is June 4",
                                      replaces="sister Ana's birthday June 3")
        now = await memory.recall("when is ana's birthday", kinds=(vm.FACT,))
        gone = await memory.forget("Ana's birthday")
        after = await memory.recall("when is ana's birthday", kinds=(vm.FACT,))
        nothing = await memory.forget("the colour of my car")
        await memory.close()
        return first, again, moved, now, gone, after, nothing
    first, again, moved, now, gone, after, nothing = go(scenario())
    assert first["remembered"] == "my sister Ana's birthday is June 3"
    assert again.get("already") is True
    assert moved["replaced"] == "my sister Ana's birthday is June 3"
    assert [m.text for m in now] == ["my sister Ana's birthday is June 4"]
    assert gone == "my sister Ana's birthday is June 4" and after == [] and nothing == ""


def test_a_secret_said_aloud_is_not_kept(store, tmp_path):
    async def scenario():
        memory = store()
        memory.record_turn(f"my key is {fake.ANTHROPIC_KEY}", "Noted.")
        kept = await memory.remember(f"the AWS key is {fake.AWS_ACCESS_KEY}")
        await memory.settle()
        await memory.close()
        return kept
    kept = go(scenario())
    raw = (tmp_path / "mem" / "memory.db").read_bytes()
    for wal in (tmp_path / "mem").glob("memory.db-*"):
        raw += wal.read_bytes()
    assert fake.ANTHROPIC_KEY.encode() not in raw and fake.AWS_ACCESS_KEY.encode() not in raw
    # A fact is kept to be brought back; one that holds a secret is not kept at all.
    assert kept == {"remembered": "", "replaced": "", "refused": "secret"}


def test_the_file_is_private_to_the_user(store, tmp_path):
    async def scenario():
        memory = store()
        await memory.remember("I take my coffee black")
        await memory.close()
    go(scenario())
    assert stat.S_IMODE(os.stat(tmp_path / "mem").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(tmp_path / "mem" / "memory.db").st_mode) == 0o600


# ---------------------------------------------------------------- what the brains are given
def test_notes_for_a_request_come_from_facts_and_earlier_turns(store):
    async def scenario():
        memory = store()
        await memory.remember("I take my coffee black with no sugar")
        notes = await memory.context_for("how do I take my coffee")
        none = await memory.context_for("what is the capital of peru")
        await memory.close()
        return notes, none
    notes, none = go(scenario())
    # What the user asked to be remembered stands for every turn, whatever is
    # asked (tests/core/test_working_context.py); nothing ELSE bears on Peru.
    assert notes.startswith("What you know about the user") and "coffee black with no sugar (they said so)" in notes
    assert none == notes and "What you remember" not in none


def test_a_slow_recall_never_delays_the_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_RECALL_TIMEOUT_S", "0.05")

    def slow(texts):
        time.sleep(0.5)
        return _StdlibHashingEmbedder().embed(texts)

    async def scenario():
        memory = vm.VoiceMemory(tmp_path / "m.db", embed=slow, model="hashing")
        started = time.monotonic()
        notes = await memory.context_for("anything at all")
        waited = time.monotonic() - started
        await memory.close()
        return notes, waited
    notes, waited = go(scenario())
    assert notes == "" and waited < 0.3


def test_switched_off_nothing_is_kept_or_recalled(store, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_ENABLED", "false")

    async def scenario():
        memory = store()
        memory.record_turn("remember nothing", "OK.")
        await memory.settle()
        found = await memory.recall("remember nothing")
        notes = await memory.context_for("remember nothing")
        await memory.close()
        return found, notes
    assert go(scenario()) == ([], "")


def test_old_turns_are_dropped_after_the_retention(tmp_path, embed, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_TURN_RETENTION_DAYS", "1")
    monkeypatch.setenv("JARVIS_MEMORY_RECALL_MIN_SIMILARITY", "0.1")
    path = tmp_path / "m.db"

    async def write():
        memory = vm.VoiceMemory(path, embed=embed, model="hashing")
        memory.record_turn("an old question about tea", "Old.", at=time.time() - 3 * 86400)
        memory.record_turn("a new question about tea", "New.")
        await memory.settle()
        await memory.close()

    async def read():
        memory = vm.VoiceMemory(path, embed=embed, model="hashing")
        found = await memory.recall("question about tea", kinds=(vm.TURN,))
        await memory.close()
        return found
    go(write())
    assert [m.text.split("\n")[0] for m in go(read())] == ["user: a new question about tea"]


def test_without_an_embedder_recall_works_by_words(tmp_path):
    async def scenario():
        memory = vm.VoiceMemory(tmp_path / "m.db", embed=lambda texts: None, model="none")
        await memory.remember("the garage remote is on the fridge")
        found = await memory.recall("garage remote")
        await memory.close()
        return found
    assert [m.text for m in go(scenario())] == ["the garage remote is on the fridge"]


# ---------------------------------------------------------------- one embedder in RAM
def test_the_memory_and_the_spatial_router_share_one_embedder():
    from backend.core.ouroboros.governance import semantic_index as si
    import inspect
    from backend.core.spatial import router

    assert si.shared_embedder() is si.shared_embedder()
    # The router scores through the one exemplar engine, whose embedder is the shared one.
    from backend.core.adaptive_exemplars import AdaptiveExemplarIndex
    assert "shared_embedder()" in inspect.getsource(AdaptiveExemplarIndex._embedder)
    assert "AdaptiveExemplarIndex(" in inspect.getsource(router._Gate.prepare) and "_Embedder(" not in inspect.getsource(router)
    assert "shared_embedder" in inspect.getsource(vm.VoiceMemory._vectors_of)
    assert "_Embedder(" not in inspect.getsource(vm)


# ---------------------------------------------------------------- the actions
@pytest.mark.parametrize("name, effect", [("remember_fact", "acts"), ("recall_memory", "reads_personal"),
                                          ("forget_fact", "acts")])
def test_remember_recall_and_forget_are_declared_reflex_actions(name, effect):
    from backend.core import agent_bindings as ab

    allowed = ab.plannable_actions()
    assert allowed.get(name) == "voice_memory"
    contract = ab.resolve_action(name).contract
    assert contract is not None and contract.reflex
    assert ab.get_agent_bindings()["voice_memory"].effect_for(name) == effect


def test_the_actions_carry_out_remember_recall_and_forget(tmp_path, embed, monkeypatch):
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator

    monkeypatch.setenv(vm.PATH_ENV, str(tmp_path / "a.db"))
    monkeypatch.setenv("JARVIS_MEMORY_RECALL_MIN_SIMILARITY", "0.1")
    monkeypatch.setenv("JARVIS_MEMORY_FORGET_SIMILARITY", "0.2")
    vm.reset_for_tests()
    store = vm.get_voice_memory()
    store._embed_override, store._model_override = embed, "hashing"
    orch = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)

    def step(capability, **args):
        return {"capability": capability, "args": args}

    async def scenario():
        kept = await orch._dispatch_to_memory("", step("remember_fact", fact="I park on level 3"))
        found = await orch._dispatch_to_memory("", step("recall_memory", query="where do I park"))
        gone = await orch._dispatch_to_memory("", step("forget_fact", fact="where I park"))
        none = await orch._dispatch_to_memory("", step("recall_memory", query="where do I park"))
        await store.close()
        return kept, found, gone, none
    kept, found, gone, none = go(scenario())
    vm.reset_for_tests()
    assert kept["success"] and kept["result"] == "I'll remember that I park on level 3"
    assert found["memories"][0]["text"] == "I park on level 3" and "I park on level 3" in found["result"]
    assert gone["forgotten"] == "I park on level 3"
    assert none["memories"] == [] and "don't remember" in none["result"]


def test_conversation_turns_carry_when_they_were_said():
    from backend.api.unified_command_processor import UnifiedContext

    context = UnifiedContext(conversation_history=[])
    context.record_turn("user", "hello")
    [turn] = context.recent_turns()
    assert isinstance(turn["at"], float) and abs(turn["at"] - time.time()) < 5


def test_iso_times_are_read_as_local_time():
    assert vm.parse_when("2026-11-13") == pytest.approx(
        time.mktime(time.strptime("2026-11-13", "%Y-%m-%d")))
    assert vm.parse_when("") is None and vm.parse_when("yesterday") is None


# ---------------------------------------------------------------- the process's store closes at shutdown
def test_the_process_store_closes_writing_what_was_recorded_and_ending_its_thread(store, monkeypatch):
    """2026-11-15 08:53: nothing closed the process's memory at shutdown; its
    worker thread (voice-memory_0) outlived the kernel's shutdown and the
    forced exit could cut a turn still being written."""
    import threading

    async def run():
        memory = store()
        monkeypatch.setattr(vm, "_STORE", memory)
        memory.record_turn("remember the gate colour is blue", "I'll remember that.")
        await vm.close_voice_memory()                 # no settle() of its own: close writes it
        assert vm._STORE is None
        await vm.close_voice_memory()                 # idempotent: nothing left to close

        reopened = store()
        found = await reopened.recall("what is the gate code")
        await reopened.close()
        return found
    found = go(run())
    assert found and "gate colour is blue" in found[0].text

    def alive():
        return [t.name for t in threading.enumerate() if t.name.startswith("voice-memory")]
    deadline = time.monotonic() + 5.0
    while alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive()


def _ended(memory) -> bool:
    """Its worker thread has ended (joined, boundedly: a thread that does not
    end is the failure this asserts against)."""
    for thread in list(memory._executor._threads):
        thread.join(timeout=10)
    return not any(t.is_alive() for t in memory._executor._threads)


def test_a_store_replaced_for_another_path_writes_out_closes_and_ends_its_thread(tmp_path, embed, monkeypatch):
    """The store for an old path was dropped open: its connection and its
    worker thread lived on, and a thread still working held the interpreter
    at exit (``Py_FinalizeEx`` waits for every non-daemon thread)."""
    monkeypatch.setenv(vm.PATH_ENV, str(tmp_path / "a.db"))
    vm.reset_for_tests()

    async def run():
        first = vm.get_voice_memory()
        first._embed_override, first._model_override = embed, "hashing"
        first.record_turn("remember the gate colour is blue", "I'll remember that.")     # still being written
        monkeypatch.setenv(vm.PATH_ENV, str(tmp_path / "b.db"))
        return first, vm.get_voice_memory()
    first, second = go(run())
    assert second is not first and _ended(first) and first._db is None

    async def reopen():
        again = vm.VoiceMemory(tmp_path / "a.db", embed=embed, model="hashing")
        found = await again.recall("what is the gate code")
        await again.close()
        return found
    assert "gate colour is blue" in go(reopen())[0].text                  # the queued turn was written first
    vm.reset_for_tests()
    assert _ended(second)


def test_a_reset_store_is_retired_and_closing_it_after_is_harmless(tmp_path, embed, monkeypatch):
    monkeypatch.setenv(vm.PATH_ENV, str(tmp_path / "a.db"))
    vm.reset_for_tests()
    store = vm.get_voice_memory()
    store._embed_override, store._model_override = embed, "hashing"
    go(store.remember("I park on level 3"))                              # the connection is open
    vm.reset_for_tests()
    assert vm._STORE is None and _ended(store) and store._db is None
    store.retire()                                                       # idempotent
    go(store.close())                                                    # and never raises after it


def test_a_test_session_never_fetches_nor_loads_the_embedders_weights():
    """A fresh worktree's tests downloaded 64 MB of weights into the repo's
    ``.jarvis`` on the memory's worker thread (2026-11-15); a tree that had
    them ran the real model and one without did not (tests/conftest.py,
    ``_HERMETIC_STATE``)."""
    from pathlib import Path

    from backend.core.ouroboros.governance.semantic_index import _Embedder, _fastembed_cache_dir

    repo = Path(__file__).resolve().parents[2]
    cache = _fastembed_cache_dir()
    assert os.environ.get("HF_HUB_OFFLINE") == "1"
    assert cache is not None and repo not in cache.resolve().parents
    assert _Embedder().embed(["remember the gate colour is blue"]) is None       # unavailable, at once
    assert not any(cache.rglob("*.onnx"))                                        # and nothing was fetched


def test_closing_a_store_retired_while_its_worker_is_busy_never_raises(tmp_path, embed):
    import threading

    store = vm.VoiceMemory(tmp_path / "m.db", embed=embed, model="hashing")
    go(store.remember("I park on level 3"))
    release = threading.Event()
    store._executor.submit(release.wait, 10)          # the worker is busy: the close is still queued behind it
    store.retire()
    go(store.close())                                 # nothing new is handed to a worker that is shutting down
    release.set()
    assert _ended(store) and store._db is None


def test_closing_never_opens_a_store(monkeypatch):
    monkeypatch.setattr(vm, "_STORE", None)
    made = []
    monkeypatch.setattr(vm, "VoiceMemory", lambda *a, **k: made.append(1))
    go(vm.close_voice_memory())
    assert made == []


def test_the_kernel_closes_the_conversation_memory_among_its_stores():
    """Through the one list (``process_stores``), first: its pending turns are
    written before the stores after it close."""
    import inspect

    import unified_supervisor as us
    from backend.core import process_stores as ps
    assert "close_process_stores" in inspect.getsource(us.JarvisSystemKernel._close_process_stores)
    # ...after what reads it (the fact extractor and the promise audit end first), before the stores behind it.
    assert ps.STORES[:3] == (("fact extraction", "backend.core.memory_extraction", "close_extractor"),
                             ("promise audit", "backend.core.promise_audit", "close_auditor"),
                             ("conversation memory", "backend.core.voice_memory", "close_voice_memory"))


def test_closing_from_another_loop_does_not_wait_on_that_loops_writes(store):
    """A turn recorded on one event loop (a test's asyncio.run, ended) and a
    close from another (the shutdown's own): the close neither raises on the
    foreign future nor loses the turn -- it is queued on the worker."""
    memory = store()

    async def record():
        memory.record_turn("remember the boat is moored at pier six", "I'll remember that.")
    asyncio.run(record())                         # its loop ends with the write still in flight
    asyncio.run(memory.close())                   # another loop
    assert _ended(memory)

    async def recall():
        again = store()
        try:
            return await again.recall("where is the boat moored")
        finally:
            await again.close()
    found = asyncio.run(recall())
    assert found and "pier six" in found[0].text
