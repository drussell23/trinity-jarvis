"""JARVIS knows what the user is doing on the Mac and what they were doing --
context only: a timeline from the desktop watch, kept locally, given to the
brains; never a screenshot, never a word on its own (2026-11-13)."""
from __future__ import annotations

import asyncio
import time

import pytest

from backend.core import ambient_context as ac
from backend.core import desktop_watch as dw
from backend.core import voice_memory as vm
from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder


class Kept:
    def __init__(self):
        self.stretches = []

    def record_activity(self, at, until, app, window):
        self.stretches.append((app, window, round(until - at)))


def state(app, window="", pid=1, wid=10, bundle=""):
    return dw.DesktopState(app=app, pid=pid, bundle=bundle or f"com.test.{app.lower()}", window=window,
                           window_id=wid)


def at(ambient, event_state, now):
    ambient._front(event_state, now)


@pytest.fixture(autouse=True)
def _unprotected(monkeypatch):
    monkeypatch.setattr(ac, "_protected", lambda bundle: bundle == "com.apple.mail")
    monkeypatch.setenv("JARVIS_AMBIENT_MIN_STRETCH_S", "5")


def test_a_stretch_is_one_window_its_title_may_change_inside_it():
    kept = Kept()
    ambient = ac.AmbientContext(memory=kept)
    at(ambient, state("Notes", "Shopping", pid=1, wid=10), 1000)
    at(ambient, state("Notes", "Shopping (edited)", pid=1, wid=10), 1030)      # same window, retitled
    at(ambient, state("Safari", "Dogs - Google", pid=2, wid=20), 1100)
    at(ambient, state("Finder", "Recents", pid=3, wid=30), 1102)             # 2 s: flicking past
    at(ambient, state("Notes", "Shopping (edited)", pid=1, wid=10), 1200)
    # Notes 100 s (its latest title), Safari 2 s (flicked past: not kept), Finder 98 s.
    assert kept.stretches == [("Notes", "Shopping (edited)", 100), ("Finder", "Recents", 98)]


def test_flicking_through_apps_is_not_kept():
    kept = Kept()
    ambient = ac.AmbientContext(memory=kept)
    at(ambient, state("Notes", "A", pid=1, wid=1), 1000)
    at(ambient, state("Mail", "", pid=2, wid=2), 1001)
    at(ambient, state("Safari", "B", pid=3, wid=3), 1002)
    at(ambient, state("Notes", "A", pid=1, wid=1), 1010)
    assert kept.stretches == [("Safari", "B", 8)]


def test_a_protected_apps_window_titles_are_never_kept_or_shown():
    kept = Kept()
    ambient = ac.AmbientContext(memory=kept)
    at(ambient, state("Mail", "Re: your W2 and salary", pid=1, wid=1, bundle="com.apple.mail"), 1000)
    notes = ambient.notes(now=1060)
    at(ambient, state("Notes", "A", pid=2, wid=2), 1100)
    assert kept.stretches == [("Mail", "", 100)]
    assert "W2" not in notes and "Now in front: Mail (for 1 min)" in notes


def test_the_brains_are_told_whats_in_front_and_what_came_before(monkeypatch):
    monkeypatch.setenv("JARVIS_AMBIENT_RECENT_S", "3600")
    ambient = ac.AmbientContext(memory=Kept())
    now = time.time()
    at(ambient, state("Xcode", "JARVIS.xcodeproj", pid=1, wid=1), now - 1800)
    at(ambient, state("Safari", "Swift concurrency - Apple", pid=2, wid=2), now - 600)
    notes = ambient.notes(now=now)
    assert notes.startswith("What the user is doing on this Mac")
    assert 'Now in front: Safari -- "Swift concurrency - Apple" (for 10 min).' in notes
    assert 'Before that, most recent last: Xcode -- "JARVIS.xcodeproj"' in notes
    assert ac.AmbientContext(memory=Kept()).notes() == ""              # nothing known: nothing said


def test_it_follows_the_desktop_watch(monkeypatch):
    watch = dw.DesktopWatch()
    monkeypatch.setattr(watch, "start", lambda: True)
    monkeypatch.setattr(dw, "_WATCH", watch)
    monkeypatch.setenv("JARVIS_AMBIENT_MIN_STRETCH_S", "0")
    kept = Kept()
    ambient = ac.AmbientContext(memory=kept)
    assert ambient.start() and ambient.start()                         # once
    watch._deliver(dw.DesktopEvent(dw.APP_ACTIVATED, state("Notes", "A", pid=1, wid=1), None))
    watch._deliver(dw.DesktopEvent(dw.APP_ACTIVATED, state("Mail", "", pid=2, wid=2), None))
    assert [s[0] for s in kept.stretches] == ["Notes"] and len(watch._subscribers) == 1
    ambient.stop()
    assert not watch._subscribers


def test_switched_off_it_follows_nothing(monkeypatch):
    monkeypatch.setenv("JARVIS_AMBIENT_ENABLED", "false")
    assert ac.AmbientContext(memory=Kept()).start() is False


# ---------------------------------------------------------------- kept, and found again
def test_stretches_are_kept_locally_and_found_by_time_and_words(tmp_path):
    hashing = _StdlibHashingEmbedder()

    async def scenario():
        memory = vm.VoiceMemory(tmp_path / "m.db", embed=hashing.embed, model="hashing")
        memory.record_activity(1_000.0, 4_000.0, "Numbers", "Budget 2027.numbers")
        memory.record_activity(5_000.0, 9_000.0, "Safari", "Flights to Lisbon - Google Flights")
        await memory.settle()
        during = await memory.recall("what was I working on", kinds=(vm.ACTIVITY,), since=3_500.0, until=4_500.0)
        budget = await memory.recall("the budget spreadsheet", kinds=(vm.ACTIVITY,))
        await memory.close()
        return during, budget
    during, budget = asyncio.run(scenario())
    assert [m.text for m in during] == ["Numbers: Budget 2027.numbers"]
    assert budget[0].text == "Numbers: Budget 2027.numbers" and budget[0].until == 4_000.0
    assert " to " in budget[0].when()


def test_recall_memory_includes_what_the_user_was_doing(tmp_path, monkeypatch):
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator

    monkeypatch.setenv(vm.PATH_ENV, str(tmp_path / "a.db"))
    vm.reset_for_tests()
    store = vm.get_voice_memory()
    store._embed_override, store._model_override = _StdlibHashingEmbedder().embed, "hashing"
    orch = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)

    async def scenario():
        store.record_activity(time.time() - 3600, time.time() - 1800, "Pages", "Thesis draft")
        await store.settle()
        found = await orch._dispatch_to_memory("", {"capability": "recall_memory",
                                                    "args": {"query": "thesis draft"}})
        await store.close()
        return found
    found = asyncio.run(scenario())
    vm.reset_for_tests()
    assert found["memories"][0]["kind"] == "activity" and "Thesis draft" in found["memories"][0]["text"]


def test_the_protected_app_check_is_the_neutral_one():
    from backend.core.protected_apps import is_protected_app
    assert is_protected_app("com.apple.mail") and is_protected_app("com.1password.mac")
    assert not is_protected_app("com.apple.Notes")
