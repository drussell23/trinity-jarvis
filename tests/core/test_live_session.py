"""backend.core.live_session -- whether the user is being served right now, told across processes.

The kernel's voice state reaches an O+V in another process through a private
record, and everything there that already yields to a live session works
unchanged. Real files, a real kqueue, and a real second process as the
writer.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import live_session as ls
from backend.core import spend_pools, voice_activity as va

pytestmark = pytest.mark.skipif(not hasattr(__import__("select"), "kqueue"), reason="needs kqueue")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    va.reset()
    ls.reset_for_tests()
    monkeypatch.setattr(spend_pools, "_signals", [])
    yield
    va.reset()
    ls.reset_for_tests()


async def until(check, tries: int = 500) -> bool:
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.01)
    return False


# -- voice_activity: a state that still holds is confirmed, sparingly ---------------------------------------

def test_a_state_noted_again_is_confirmed_only_after_a_third_of_the_stale_time(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ACTIVITY_STALE_S", "30")
    clock = [100.0]
    monkeypatch.setattr(va.time, "monotonic", lambda: clock[0])
    changed: List[str] = []
    confirmed: List[str] = []
    va.on_change(changed.append)
    stop = va.on_confirm(confirmed.append)
    va.note(va.HEARING)
    clock[0] += 9.9
    va.note(va.HEARING, "more words")
    assert changed == [va.HEARING] and confirmed == []                    # too soon after the change was told
    clock[0] += 0.1
    va.note(va.HEARING)
    assert confirmed == [va.HEARING]
    clock[0] += 5
    va.note(va.HEARING)
    assert confirmed == [va.HEARING]                                       # 5 s after the confirmation: not again
    clock[0] += 5
    va.note(va.HEARING)
    assert confirmed == [va.HEARING, va.HEARING] and changed == [va.HEARING]
    va.note(va.IDLE)
    clock[0] += 60
    va.note(va.IDLE)
    assert confirmed == [va.HEARING, va.HEARING] and changed == [va.HEARING, va.IDLE]   # idle is never confirmed
    stop()
    va.note(va.SPEAKING)
    clock[0] += 60
    va.note(va.SPEAKING)
    assert confirmed == [va.HEARING, va.HEARING]


def test_a_confirmer_that_raises_never_reaches_the_voice_surface_and_reset_forgets_it(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(va.time, "monotonic", lambda: clock[0])

    def broken(state):
        raise RuntimeError("reader gone")
    va.on_confirm(broken)
    va.note(va.THINKING)
    clock[0] += 60
    va.note(va.THINKING)
    assert va._current.state == va.THINKING
    va.reset()
    assert va._confirmers == [] and va._told_at == 0.0 and "on_confirm" in va.__all__


# -- the record -----------------------------------------------------------------------------------------------

def test_the_record_is_private_carries_the_state_and_never_a_word(tmp_path):
    record = tmp_path / "run" / "deep" / ls.NAME
    va.note(va.HEARING, "my password is hunter2")
    assert ls.write(va.current().state, record) is True
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    found = json.loads(record.read_text())
    assert sorted(found) == ["at", "pid", "since", "state", "v"] and found["v"] == ls.VERSION
    assert found["state"] == "hearing" and found["pid"] == os.getpid() and found["since"] <= found["at"]
    assert "hunter2" not in record.read_text()
    assert ls.write("shouting", record) and json.loads(record.read_text())["state"] == "idle"
    assert [p.name for p in record.parent.iterdir()] == [ls.NAME]         # no temporary file left
    assert ls.write("idle", tmp_path / "run" / "deep" / ls.NAME / "under-a-file") is False


def test_the_default_record_is_in_the_runtime_folder():
    from backend.core.state_dirs import get as state_dirs
    assert ls.path() == state_dirs().runtime_dir / ls.NAME


def test_reading_no_record_is_none_and_one_that_cannot_be_understood_is_an_error(tmp_path):
    record = tmp_path / ls.NAME
    assert ls.read(record) is None
    ls.write("speaking", record)
    found = ls.read(record)
    assert (found.state, found.pid) == ("speaking", os.getpid()) and abs(found.at - time.time()) < 5
    good = {"v": ls.VERSION, "state": "idle", "pid": 1, "at": 1.0, "since": 1.0}
    record.write_text(json.dumps(good))
    assert ls.read(record) == ls.Reading("idle", 1, 1.0, 1.0)
    for bad, why in (("", "cannot be understood"), ("not json", "cannot be understood"), ("[]", "cannot be understood"),
                     (json.dumps({**good, "pid": "x"}), "cannot be understood"),
                     (json.dumps({k: v for k, v in good.items() if k != "since"}), "cannot be understood"),
                     (json.dumps({k: v for k, v in good.items() if k != "v"}), "cannot be understood"),
                     (json.dumps({**good, "v": 2}), "is version 2; this reader knows 1"),
                     (json.dumps({**good, "v": True}), "is version True"),
                     (json.dumps({**good, "state": "awaiting_consent"}), "a state this reader does not know")):
        record.write_text(bad)
        with pytest.raises(ValueError, match=why):
            ls.read(record)


def test_what_a_record_means(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ACTIVITY_STALE_S", "30")
    now = 1000.0
    mine = os.getpid()
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    assert ls.meaning(None) == ""                                          # no kernel has published here
    assert ls.meaning(ls.Reading("hearing", mine, now - 1), now=now) == "the user is live with JARVIS (hearing)"
    assert ls.meaning(ls.Reading("thinking", mine, now - 30), now=now) == "the user is live with JARVIS (thinking)"
    stale = ls.meaning(ls.Reading("thinking", mine, now - 31), now=now)
    assert stale.startswith("JARVIS said thinking 31s ago and has not confirmed it since") and "ruled out" in stale
    assert ls.meaning(ls.Reading("speaking", gone.pid, now - 1), now=now) == ""    # a dead kernel serves no one
    assert ls.meaning(ls.Reading("speaking", gone.pid, now - 99), now=now) == ""
    assert ls.meaning(ls.Reading("idle", mine, now - 99), now=now) == ""           # idle does not go stale
    assert ls.meaning(ls.Reading("hearing", mine, time.time())) == "the user is live with JARVIS (hearing)"


def test_a_living_writer_that_goes_silent_is_noticed_without_any_new_record(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ACTIVITY_STALE_S", "30")
    record = tmp_path / ls.NAME
    ls.write("hearing", record)
    assert ls._repeat(record) == "hearing" and ls.why_live() == "the user is live with JARVIS (hearing)"
    real = time.time
    monkeypatch.setattr(ls.time, "time", lambda: real() + 60)              # a minute passes; nothing is written
    assert "has not confirmed it since" in ls.why_live()


# -- the kernel's side: publish ------------------------------------------------------------------------------------

def test_publishing_records_what_is_so_now_each_change_each_confirmation_and_idle_when_stopped(tmp_path, monkeypatch):
    record = tmp_path / ls.NAME
    clock = [100.0]
    monkeypatch.setattr(va.time, "monotonic", lambda: clock[0])
    va.note(va.SPEAKING)
    stop = ls.publish(record)
    assert ls.read(record).state == "speaking"                             # what it was when publishing began
    va.note(va.HEARING, "words")
    first = ls.read(record)
    assert first.state == "hearing"
    clock[0] += 60
    time.sleep(0.02)
    va.note(va.HEARING, "more words")                                      # confirmed: written again
    assert ls.read(record).state == "hearing" and ls.read(record).at > first.at
    va.note(va.THINKING)
    assert ls.read(record).state == "thinking"
    stop()
    assert ls.read(record).state == "idle"
    va.note(va.SPEAKING)
    assert ls.read(record).state == "idle"                                 # no longer published


# -- O+V's side: follow ----------------------------------------------------------------------------------------------

def test_a_follower_repeats_each_state_and_says_why_the_user_is_live(tmp_path):
    record = tmp_path / ls.NAME
    seen: List[str] = []

    async def go():
        ls.write("idle", record)
        task = asyncio.ensure_future(ls.follow(record))
        assert await until(lambda: ls.why_live in spend_pools._signals)
        va.on_change(seen.append)
        await asyncio.sleep(0.3)                                           # it is watching by now
        out = [spend_pools.live_now()]
        ls.write("hearing", record)
        assert await until(lambda: va.current().state == "hearing")
        out.append(spend_pools.live_now())
        ls.write("thinking", record)
        assert await until(lambda: va.current().state == "thinking")
        out.append(spend_pools.live_now())
        ls.write("idle", record)
        assert await until(lambda: va.current().state == "idle")
        out.append(spend_pools.live_now())
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return out
    out = asyncio.run(go())
    assert out == ["", "the user is live with JARVIS (hearing)", "the user is live with JARVIS (thinking)", ""]
    assert seen == ["hearing", "thinking", "idle"]


def test_a_record_that_appears_later_is_followed_and_one_already_live_is_live_at_once(tmp_path):
    late = tmp_path / "later" / ls.NAME

    async def go(record, write_first: bool):
        if write_first:
            ls.write("speaking", record)
        task = asyncio.ensure_future(ls.follow(record))
        if write_first:
            ok = await until(lambda: va.current().state == "speaking")
        else:
            await asyncio.sleep(0.3)
            ls.write("hearing", record)
            ok = await until(lambda: va.current().state == "hearing")
        task.cancel()
        return ok
    assert asyncio.run(go(late, False)) is True
    va.reset()
    assert asyncio.run(go(tmp_path / ls.NAME, True)) is True


def test_a_record_that_cannot_be_understood_holds_work_back_and_one_whose_writer_died_does_not(tmp_path):
    record = tmp_path / ls.NAME
    record.write_text("half a rec")
    assert ls._repeat(record) == "thinking" and "cannot be understood" in ls.why_live()
    newer = {"v": ls.VERSION + 1, "state": "idle", "pid": os.getpid(), "at": time.time(), "since": time.time()}
    record.write_text(json.dumps(newer))
    assert ls._repeat(record) == "thinking" and "is version 2" in ls.why_live()       # a newer writer: not misread
    record.write_text(json.dumps({**newer, "v": ls.VERSION, "state": "enrolling"}))
    assert ls._repeat(record) == "thinking" and "does not know ('enrolling')" in ls.why_live()
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    record.write_text(json.dumps({**newer, "v": ls.VERSION, "state": "hearing", "pid": gone.pid}))
    assert ls._repeat(record) == "idle" and ls.why_live() == ""
    assert ls._repeat(tmp_path / "none.json") == "idle" and ls.why_live() == ""


WRITER = ("import sys, time; sys.path.insert(0, {root!r}); "
          "from backend.core import live_session as ls, voice_activity as va; "
          "stop = ls.publish({record!r}); print('up', flush=True); "
          "sys.stdin.readline(); va.note(va.HEARING, 'secret words'); print('hearing', flush=True); "
          "sys.stdin.readline(); va.note(va.IDLE); print('idle', flush=True); sys.stdin.readline()")


def test_another_process_speaking_is_heard_here_and_the_pool_is_told_the_moment_it_starts(tmp_path):
    """End to end: a second process is the kernel; this one is O+V."""
    root = str(Path(__file__).resolve().parents[2])
    record = tmp_path / ls.NAME
    told: List[str] = []

    async def go():
        kernel = subprocess.Popen([sys.executable, "-B", "-c", WRITER.format(root=root, record=str(record))],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        loop = asyncio.get_running_loop()
        try:
            assert (await loop.run_in_executor(None, kernel.stdout.readline)).strip() == "up"
            task = asyncio.ensure_future(ls.follow(record))
            await asyncio.sleep(0.3)
            va.on_change(told.append)                                      # as background_agent_pool listens
            before = spend_pools.live_now()
            kernel.stdin.write("\n"); kernel.stdin.flush()
            assert (await loop.run_in_executor(None, kernel.stdout.readline)).strip() == "hearing"
            assert await until(lambda: bool(spend_pools.live_now()))
            during = spend_pools.live_now()
            kernel.stdin.write("\n"); kernel.stdin.flush()
            assert (await loop.run_in_executor(None, kernel.stdout.readline)).strip() == "idle"
            assert await until(lambda: not spend_pools.live_now())
            task.cancel()
            return before, during, record.read_text()
        finally:
            kernel.kill()
            kernel.wait()
    before, during, text = asyncio.run(go())
    assert before == "" and during == "the user is live with JARVIS (hearing)" and told == ["hearing", "idle"]
    assert "secret" not in text


def test_where_files_cannot_be_watched_it_says_so_and_registers_nothing(tmp_path, monkeypatch, caplog):
    from backend.core import file_watch
    monkeypatch.setattr(file_watch, "available", lambda: False)
    with caplog.at_level("WARNING", logger=ls.logger.name):
        asyncio.run(ls.follow(tmp_path / ls.NAME))
    assert "does not know when the user is live" in caplog.text and spend_pools._signals == []


def test_cancelling_a_follower_closes_its_watch(tmp_path, monkeypatch):
    from backend.core import file_watch
    made: List[Any] = []
    real = file_watch.FileWatch
    monkeypatch.setattr(file_watch, "FileWatch", lambda p: made.append(real(p)) or made[-1])

    async def go():
        task = asyncio.ensure_future(ls.follow(tmp_path / ls.NAME))
        assert await until(lambda: bool(made))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return True
        return False
    assert asyncio.run(go()) is True and made[0]._closed is True


# -- what mutation testing showed was unpinned ---------------------------------------------------------------

def test_the_follower_reads_once_per_change_and_takes_its_reader_off_the_loop(tmp_path, monkeypatch):
    record = tmp_path / ls.NAME
    ls.write("idle", record)
    reads: List[int] = []
    real = ls._repeat
    monkeypatch.setattr(ls, "_repeat", lambda where: reads.append(1) or real(where))

    async def go():
        loop = asyncio.get_running_loop()
        removed: List[int] = []
        real_remove = loop.remove_reader
        monkeypatch.setattr(loop, "remove_reader", lambda fd: removed.append(fd) or real_remove(fd))
        task = asyncio.ensure_future(ls.follow(record))
        assert await until(lambda: bool(reads))
        await asyncio.sleep(0.3)
        quiet = len(reads)                                                 # waiting on the file: it does not spin
        ls.write("hearing", record)
        assert await until(lambda: va.current().state == "hearing")
        await asyncio.sleep(0.3)
        after = len(reads)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return quiet, after, removed
    quiet, after, removed = asyncio.run(go())
    assert quiet == 1 and 2 <= after <= 3 and len(removed) == 1


def test_a_follower_that_breaks_says_o_v_no_longer_knows(tmp_path, monkeypatch, caplog):
    def broken(where):
        raise RuntimeError("disk gone")
    monkeypatch.setattr(ls, "_repeat", broken)
    with caplog.at_level("WARNING", logger=ls.logger.name):
        asyncio.run(ls.follow(tmp_path / ls.NAME))
    assert "no longer followed: O+V does not know when the user is live" in caplog.text


def test_a_record_that_cannot_be_put_in_place_leaves_the_old_one_and_no_temporary_file(tmp_path, monkeypatch):
    record = tmp_path / ls.NAME
    ls.write("hearing", record)

    def refused(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(ls.os, "replace", refused)
    assert ls.write("idle", record) is False
    assert ls.read(record).state == "hearing" and [p.name for p in tmp_path.iterdir()] == [ls.NAME]


def test_since_is_when_the_state_began_and_now_for_idle(tmp_path, monkeypatch):
    record = tmp_path / ls.NAME
    clock = [100.0]
    monkeypatch.setattr(va.time, "monotonic", lambda: clock[0])
    va.note(va.THINKING)
    clock[0] += 40                                                         # forty seconds into the same state
    va.note(va.THINKING)
    ls.write(va.THINKING, record)
    found = ls.read(record)
    assert 39 <= found.at - found.since <= 41
    ls.write(va.IDLE, record)
    idle = ls.read(record)
    assert idle.since == idle.at
    with pytest.raises(Exception):
        found.state = "idle"                                               # a reading is not edited afterwards
    assert ls._held is None and ls._unreadable == ""


# -- where it is switched on ---------------------------------------------------------------------------------

def test_the_kernel_publishes_before_it_brings_o_v_up_and_o_v_follows_before_its_sentinel_starts():
    root = Path(__file__).resolve().parents[2]
    kernel = (root / "unified_supervisor.py").read_text()
    assert kernel.count("_live_session.publish()") == 1
    assert kernel.index("_live_session.publish()") < kernel.index("_ov_sibling.get().bring_up()")
    organism = (root / "backend/core/ouroboros/battle_test/harness.py").read_text()
    assert organism.count("live_session.follow()") == 1
    assert organism.index("live_session.follow()") < organism.index("await self._start_sentinel_loop()")
