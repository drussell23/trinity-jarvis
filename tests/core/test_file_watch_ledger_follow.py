"""The voiceprint projection is TOLD when its ledger changes; it no longer looks every second.

2026-11-25 dump 1: the event loop wedged 0.62 s in ``voiceprint_ledger._follow``
-> ``run_in_executor`` -> ``ThreadPoolExecutor.submit``, waiting on the
process-global lock a pool holds while it starts a thread. The follower hopped
to a worker every second to look at a file that almost never changes.

Now (``backend.core.file_watch``) the kernel says when the ledger -- or the
marker an ``anchor adopt`` leaves beside it (the anchor is a Keychain item, no
file to watch) -- changed, and only then is it read. Real kqueue, real files
in a temporary directory.
"""
from __future__ import annotations

import asyncio
import json
import os
import select
import stat
import time
from pathlib import Path

import pytest

from backend.core import file_watch
from backend.voice_unlock import voiceprint_ledger as vl

pytestmark = pytest.mark.skipif(not file_watch.available(), reason="needs kqueue (macOS/BSD) or inotify (Linux)")


MOST_LOOKS = 8                                                     # more than any test here makes its filesystem change


@pytest.fixture(autouse=True)
def looks(monkeypatch):
    """How often the last placing of watches looked at the filesystem. One that goes on looking at a
    filesystem that holds still fails here, by assertion: a hang would only be a test timing out."""
    seen: list = []
    real_arm, real_look = file_watch.FileWatch._arm, file_watch.FileWatch._wanted_now

    def arm(self):
        seen.clear()
        return real_arm(self)

    def look(self):
        seen.append(1)
        assert len(seen) <= MOST_LOOKS, "it goes on looking at a filesystem that holds still"
        return real_look(self)
    monkeypatch.setattr(file_watch.FileWatch, "_arm", arm)
    monkeypatch.setattr(file_watch.FileWatch, "_wanted_now", look)
    return seen


def readable(watch: file_watch.FileWatch) -> bool:
    return bool(select.select([watch.fileno()], [], [], 0.5)[0])


def settled(watch: file_watch.FileWatch) -> None:
    """Take whatever the setup itself caused."""
    while readable(watch):
        watch.drain()


def append(path: Path, text: str = "x\n") -> None:
    with open(path, "a") as fh:
        fh.write(text)


# -- the watch ------------------------------------------------------------------------------------------

def test_an_append_is_told_and_a_still_file_says_nothing(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")
    with file_watch.FileWatch([ledger]) as watch:
        settled(watch)
        assert not watch.drain()
        append(ledger)
        assert readable(watch) and watch.drain()
        assert not watch.drain()                                   # taken: nothing more pending


def test_a_file_that_does_not_exist_yet_is_seen_when_it_appears_and_then_followed(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    with file_watch.FileWatch([ledger]) as watch:
        assert watch.watched() == [tmp_path]                       # its directory, until it exists
        ledger.write_text("first\n")
        assert readable(watch) and watch.drain()
        assert ledger in watch.watched()
        settled(watch)
        append(ledger)
        assert readable(watch) and watch.drain()


def test_a_replaced_file_is_followed_by_its_new_identity(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("old\n")
    with file_watch.FileWatch([ledger]) as watch:
        settled(watch)
        old = open(ledger, "a")                                    # a holder of the old file
        try:
            fresh = tmp_path / "ledger.new"
            fresh.write_text("new\n")
            os.replace(fresh, ledger)                              # written elsewhere, renamed over it
            assert readable(watch) and watch.drain()
            settled(watch)
            old.write("to the old one\n")
            old.flush()
            assert not readable(watch)                             # the old file is not followed now
            append(ledger)
            assert readable(watch) and watch.drain()               # the new one is
        finally:
            old.close()


def test_a_deleted_file_is_told_and_seen_again_when_recreated(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("x\n")
    with file_watch.FileWatch([ledger]) as watch:
        settled(watch)
        ledger.unlink()
        assert readable(watch) and watch.drain()
        assert ledger not in watch.watched()
        settled(watch)
        ledger.write_text("again\n")
        assert readable(watch) and watch.drain() and ledger in watch.watched()


def test_a_missing_directory_is_waited_for_through_its_nearest_ancestor(tmp_path):
    ledger = tmp_path / "voiceprints" / "deep" / "ledger.jsonl"
    with file_watch.FileWatch([ledger]) as watch:
        assert watch.watched() == [tmp_path]
        ledger.parent.mkdir(parents=True)
        for _ in range(4):                                         # each level appears in turn
            if ledger.parent in watch.watched():
                break
            assert readable(watch)
            watch.drain()
        assert ledger.parent in watch.watched()
        settled(watch)
        ledger.write_text("x\n")
        assert readable(watch) and watch.drain() and ledger in watch.watched()


def while_placing(monkeypatch, happen, after_open: bool = False) -> None:
    """What another process may do between the look that chose what to watch and the watch being
    placed: *happen(path)* runs as each path is opened for its watch (*after_open*: once it is open)."""
    real = file_watch._open_for_events

    def opened(path: Path):
        fd = real(path) if after_open else None
        happen(path)
        return fd if after_open else real(path)
    monkeypatch.setattr(file_watch, "_open_for_events", opened)


def test_a_directory_made_while_its_ancestors_watch_is_placed_is_watched_itself(tmp_path, monkeypatch):
    """2026-12-12: the kernel made O+V's state directory 110 us before the watch for a file in it was placed on
    its ancestor. Nothing written inside the directory shows there: the follower was never woken again."""
    ledger = tmp_path / "state" / "ledger.jsonl"
    while_placing(monkeypatch, lambda path: ledger.parent.mkdir(exist_ok=True))
    with file_watch.FileWatch([ledger]) as watch:
        assert watch.watched() == [ledger.parent], "not left on the ancestor"
        ledger.write_text("x\n")
        assert readable(watch) and watch.drain() and ledger in watch.watched()


def test_each_level_made_while_the_one_above_is_placed_is_followed_down(tmp_path, monkeypatch, looks):
    ledger = tmp_path / "a" / "b" / "c" / "ledger.jsonl"
    opened = []

    def one_level_more(path: Path) -> None:
        opened.append(path)
        if path != ledger.parent:
            (path / ledger.relative_to(path).parts[0]).mkdir()
    while_placing(monkeypatch, one_level_more)
    with file_watch.FileWatch([ledger]) as watch:
        assert watch.watched() == [ledger.parent]
        assert opened == [tmp_path, tmp_path / "a", tmp_path / "a" / "b", ledger.parent], "placed once per look, and no more"
        assert len(looks) == 5, "one look per level that appeared, and the one that found nothing new"


def test_a_file_that_appears_while_its_directorys_watch_is_placed_is_watched_itself(tmp_path, monkeypatch):
    """A directory tells of a file appearing in it, never of what is then written to that file."""
    ledger = tmp_path / "ledger.jsonl"
    while_placing(monkeypatch, lambda path: ledger.touch())
    with file_watch.FileWatch([ledger]) as watch:
        assert ledger in watch.watched()
        append(ledger)
        assert readable(watch) and watch.drain()


def test_a_file_replaced_between_being_opened_and_being_watched_is_watched_by_what_replaced_it(tmp_path, monkeypatch):
    ledger, other = tmp_path / "ledger.jsonl", tmp_path / "written-elsewhere"
    ledger.write_text("old\n")
    first = ledger.stat().st_ino

    def replace_once(path: Path) -> None:
        if path == ledger and not other.exists() and ledger.stat().st_ino == first:
            other.write_text("new\n")
            os.replace(other, ledger)
    while_placing(monkeypatch, replace_once, after_open=True)
    with file_watch.FileWatch([ledger]) as watch:
        assert ledger.stat().st_ino != first
        settled(watch)
        append(ledger)
        assert readable(watch) and watch.drain(), "the watch was left on the file that is gone"


def test_what_changes_while_a_drain_places_its_watches_again_is_not_missed(tmp_path, monkeypatch):
    ledger, marker = tmp_path / "state" / "ledger.jsonl", tmp_path / "marker"
    with file_watch.FileWatch([ledger, marker]) as watch:
        assert watch.watched() == [tmp_path]
        while_placing(monkeypatch, lambda path: ledger.parent.mkdir(exist_ok=True))
        marker.write_text("x\n")                              # the drain places a watch on it: the directory is made meanwhile
        assert readable(watch) and watch.drain() and watch.watched() == sorted([tmp_path, marker, ledger.parent])
        settled(watch)
        ledger.write_text("x\n")
        assert readable(watch) and watch.drain()


def test_a_filesystem_that_holds_still_is_looked_at_twice_and_placed_once(tmp_path, monkeypatch, looks):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")
    places, real_place = [], file_watch.FileWatch._place
    monkeypatch.setattr(file_watch.FileWatch, "_place", lambda self, wanted: (places.append(dict(wanted)), real_place(self, wanted))[1])
    with file_watch.FileWatch([ledger]) as watch:
        assert (len(looks), len(places)) == (2, 1) and watch.watched() == [tmp_path, ledger]
        assert set(places[0]) == {ledger, tmp_path} and all(places[0].values())


def test_closing_lets_every_descriptor_go(tmp_path):
    def open_fds() -> int:
        return len(os.listdir("/dev/fd"))
    files = [tmp_path / f"f{i}" for i in range(3)]
    for f in files:
        f.write_text("")
    before = open_fds()
    watch = file_watch.FileWatch(files)
    assert open_fds() > before
    watch.close()
    watch.close()                                                  # twice is harmless
    assert open_fds() == before and not watch.drain()


def test_without_a_notifier_a_watch_is_refused_plainly(monkeypatch):
    monkeypatch.delattr(select, "kqueue", raising=False)
    monkeypatch.setitem(file_watch._libc, "lib", None)
    assert not file_watch.available()
    with pytest.raises(RuntimeError, match="no kqueue or inotify"):
        file_watch.FileWatch([Path("/tmp/x")])


def test_an_event_loop_waits_on_it(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")

    async def go():
        loop = asyncio.get_running_loop()
        with file_watch.FileWatch([ledger]) as watch:
            settled(watch)
            woken = asyncio.Event()
            loop.add_reader(watch.fileno(), woken.set)
            try:
                loop.call_later(0.05, append, ledger)
                await asyncio.wait_for(woken.wait(), 5)
                return watch.drain()
            finally:
                loop.remove_reader(watch.fileno())
    assert asyncio.run(go())


# -- the projection follows on the kernel's word ----------------------------------------------------------

class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path


class Projection(vl.VoiceprintProjection):
    """The real follow, with the refresh counted (what it does is the
    projection's own tests' business)."""

    def __init__(self, path: Path) -> None:
        super().__init__(Ledger(path))
        self.refreshes = 0

    def refresh(self) -> bool:
        self.refreshes += 1
        return True


async def _until(condition, budget_s=5.0):
    from backend.core.adaptive_poll import until

    async def now():
        return True if condition() else None
    return await until(now, budget_s=budget_s, first_pause_s=0.01)


def test_the_projection_reads_the_ledger_only_when_it_changes(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")
    monkeypatch.setenv("JARVIS_VOICEPRINT_PROJECTION_REFRESH_S", "0.01")   # would spin if it still looked on a timer

    async def go():
        projection = Projection(ledger)
        task = asyncio.ensure_future(projection._follow())
        await asyncio.sleep(0.3)
        still = projection.refreshes
        append(ledger)
        assert await _until(lambda: projection.refreshes > still)
        after_append = projection.refreshes
        vl.note_adoption(ledger, 7)                                        # another process adopted the anchor
        assert await _until(lambda: projection.refreshes > after_append)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return still
    assert asyncio.run(go()) == 1                     # the one look on arming; none while the file was still


def test_without_kqueue_the_projection_keeps_its_timed_look(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")
    monkeypatch.setattr(file_watch, "available", lambda: False)
    monkeypatch.setenv("JARVIS_VOICEPRINT_PROJECTION_REFRESH_S", "0.01")

    async def go():
        projection = Projection(ledger)
        task = asyncio.ensure_future(projection._follow())
        ok = await _until(lambda: projection.refreshes >= 3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return ok
    assert asyncio.run(go())


def test_stopping_the_follow_releases_the_watch(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")

    async def go():
        before = len(os.listdir("/dev/fd"))
        projection = Projection(ledger)
        task = asyncio.ensure_future(projection._follow())
        await asyncio.sleep(0.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return before, len(os.listdir("/dev/fd"))
    before, after = asyncio.run(go())
    assert after <= before


def test_a_refresh_that_fails_keeps_the_follow_going(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")

    class Failing(Projection):
        def refresh(self) -> bool:
            self.refreshes += 1
            raise OSError("disk")

    async def go():
        projection = Failing(ledger)
        task = asyncio.ensure_future(projection._follow())
        await asyncio.sleep(0.2)
        append(ledger)
        assert await _until(lambda: projection.refreshes >= 1)
        append(ledger, "y\n")
        ok = await _until(lambda: projection.refreshes >= 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return ok
    assert asyncio.run(go())


# -- the adopt's marker ------------------------------------------------------------------------------------

def test_an_adopt_leaves_its_marker_beside_the_ledger_privately(tmp_path):
    ledger = tmp_path / "voiceprints" / "ledger.jsonl"
    vl.note_adoption(ledger, 12)
    marker = vl.adoption_marker(ledger)
    assert marker == ledger.with_name("ledger.jsonl.adopted")
    data = json.loads(marker.read_text())
    assert data["seq"] == 12 and abs(data["at"] - time.time()) < 60
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    assert not marker.with_name(marker.name + ".tmp").exists()


def test_the_adopt_command_leaves_the_marker_after_the_anchor_moves():
    import ast
    source = (Path(__file__).resolve().parents[2] / "backend" / "voice_unlock" / "enroll_voiceprint.py").read_text()
    tree = ast.parse(source)
    calls = [c for c in ast.walk(tree) if isinstance(c, ast.Call)]
    adopt = [c for c in calls if getattr(c.func, "attr", None) == "adopt"]
    noted = [c for c in calls if getattr(c.func, "id", None) == "note_adoption"]
    assert adopt and noted and noted[0].lineno > adopt[0].lineno


def test_an_append_before_the_watch_is_armed_is_not_missed(tmp_path):
    """Between the projection's build and the watch's arming nothing tells
    of an append: the follow looks once as soon as it is armed."""
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")

    async def go():
        projection = Projection(ledger)
        append(ledger)                                # after the build, before the follow
        task = asyncio.ensure_future(projection._follow())
        ok = await _until(lambda: projection.refreshes >= 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return ok
    assert asyncio.run(go())


def test_a_with_block_lets_every_descriptor_go(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")
    before = len(os.listdir("/dev/fd"))
    with file_watch.FileWatch([ledger]) as watch:
        assert len(os.listdir("/dev/fd")) > before
    assert len(os.listdir("/dev/fd")) == before and not watch.drain()


def test_changes_do_not_grow_the_watch(tmp_path):
    """A file that changed in place is still watched by its one descriptor:
    a change never adds another."""
    ledger, other = tmp_path / "ledger.jsonl", tmp_path / "other"
    ledger.write_text("")
    other.write_text("")
    with file_watch.FileWatch([ledger, other]) as watch:
        settled(watch)
        held = len(os.listdir("/dev/fd"))
        for _ in range(5):
            append(ledger)
            assert readable(watch) and watch.drain()
        assert len(os.listdir("/dev/fd")) == held and watch.watched() == sorted([tmp_path, ledger, other])


def test_one_change_is_one_look_the_events_are_taken(tmp_path):
    """The watch's events are taken each look: left pending, its descriptor
    would stay readable and the follow would look without end."""
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")

    async def go():
        projection = Projection(ledger)
        task = asyncio.ensure_future(projection._follow())
        await asyncio.sleep(0.2)
        armed = projection.refreshes
        append(ledger)
        assert await _until(lambda: projection.refreshes > armed)
        await asyncio.sleep(0.3)
        settled_at = projection.refreshes
        await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return armed, settled_at, projection.refreshes
    armed, settled_at, final = asyncio.run(go())
    assert final == settled_at <= armed + 2


def test_stopping_the_follow_takes_its_descriptor_off_the_loop(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")
    made = []
    real = file_watch.FileWatch

    def recording(paths):
        watch = real(paths)
        made.append(watch.fileno())
        return watch
    monkeypatch.setattr(file_watch, "FileWatch", recording)

    async def go():
        loop = asyncio.get_running_loop()
        projection = Projection(ledger)
        task = asyncio.ensure_future(projection._follow())
        assert await _until(lambda: made)
        assert made[0] in loop._selector.get_map()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return made[0] in loop._selector.get_map()
    assert asyncio.run(go()) is False
