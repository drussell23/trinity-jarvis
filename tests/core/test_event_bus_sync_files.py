"""Sync files are read off the loop, and no event is lost or read twice (S5, 2026-11-27).

``_process_sync_files`` called ``Path.exists()`` on the event loop (0.5 s
under swap in the live session), then read the file line by line -- awaiting
between lines -- and truncated it, so an event appended while it read was
erased unread. Now each file is claimed by an atomic rename and read and
removed in one worker thread (``CrossRepoTransport._claim_sync_lines``).
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import List

import pytest

from backend.core import trinity_event_bus as bus

REMOTE = bus.RepoType.PRIME


@pytest.fixture
def sync(tmp_path) -> Path:
    folder = tmp_path / "bus_sync"
    folder.mkdir()
    return folder


def _transport(sync_dir: Path) -> bus.CrossRepoTransport:
    t = bus.CrossRepoTransport(bus.RepoType.JARVIS)
    t._sync_dir = sync_dir
    return t


def _line(topic: str) -> str:
    return json.dumps(bus.TrinityEvent(topic=topic, source=REMOTE).to_dict(), default=str) + "\n"


def _file(sync_dir: Path) -> Path:
    return sync_dir / f"{REMOTE.value}_events.jsonl"


def _received(t: bus.CrossRepoTransport) -> List[str]:
    got: List[str] = []

    async def handler(event):
        got.append(event.topic)
    t._event_handlers.append(handler)
    return got


def test_written_events_are_handled_once_and_the_file_is_taken(sync) -> None:
    t = _transport(sync)
    got = _received(t)
    _file(sync).write_text(_line("a") + _line("b") + "not json\n\n")
    asyncio.run(t._process_sync_files())
    asyncio.run(t._process_sync_files())
    assert got == ["a", "b"]
    assert list(sync.iterdir()) == []


def test_no_file_reads_nothing(sync) -> None:
    t = _transport(sync)
    got = _received(t)
    asyncio.run(t._process_sync_files())
    assert got == []


def test_an_event_written_while_a_file_is_being_read_is_kept_for_the_next_pass(sync) -> None:
    path = _file(sync)
    path.write_text(_line("first"))
    real_open = open

    def open_then_write(file, *args, **kwargs):
        handle = real_open(file, *args, **kwargs)
        if str(file).startswith(str(path) + bus.CrossRepoTransport.CLAIMED):
            with real_open(path, "a") as writer:           # the other repo writes now
                writer.write(_line("late"))
        return handle
    import builtins
    original = builtins.open
    builtins.open = open_then_write
    try:
        first = bus.CrossRepoTransport._claim_sync_lines(path)
    finally:
        builtins.open = original
    assert [json.loads(l)["topic"] for l in first] == ["first"]
    second = bus.CrossRepoTransport._claim_sync_lines(path)
    assert [json.loads(l)["topic"] for l in second] == ["late"]


def test_a_file_claimed_by_a_reader_that_died_is_read(sync) -> None:
    path = _file(sync)
    (sync / f"{path.name}{bus.CrossRepoTransport.CLAIMED}99999").write_text(_line("orphaned"))
    path.write_text(_line("new"))
    lines = bus.CrossRepoTransport._claim_sync_lines(path)
    assert sorted(json.loads(l)["topic"] for l in lines) == ["new", "orphaned"]
    assert list(sync.iterdir()) == []


def test_the_file_work_runs_off_the_loop(sync) -> None:
    t = _transport(sync)
    _file(sync).write_text(_line("a"))
    threads = []
    real = bus.CrossRepoTransport._claim_sync_lines

    def recording(filepath):
        threads.append(threading.current_thread())
        return real(filepath)

    async def run():
        t._claim_sync_lines = recording  # type: ignore[assignment]
        await t._process_sync_files()
        return threading.current_thread()
    loop_thread = asyncio.run(run())
    assert threads and all(th is not loop_thread for th in threads)


def test_a_read_that_fails_is_said_and_the_other_repos_still_read(sync, caplog) -> None:
    t = _transport(sync)
    got = _received(t)
    (sync / f"{bus.RepoType.REACTOR.value}_events.jsonl").write_text(
        json.dumps(bus.TrinityEvent(topic="reactor", source=bus.RepoType.REACTOR).to_dict(), default=str) + "\n")
    real = bus.CrossRepoTransport._claim_sync_lines

    def failing(filepath):
        if REMOTE.value in filepath.name:
            raise PermissionError("denied")
        return real(filepath)
    t._claim_sync_lines = failing  # type: ignore[assignment]
    asyncio.run(t._process_sync_files())
    assert got == ["reactor"] and "denied" in caplog.text


def test_an_event_handled_before_is_not_handled_again(sync) -> None:
    t = _transport(sync)
    got = _received(t)
    line = _line("once")
    _file(sync).write_text(line)
    asyncio.run(t._process_sync_files())
    _file(sync).write_text(line)                         # the same event again
    asyncio.run(t._process_sync_files())
    assert got == ["once"]


def test_what_this_process_writes_another_reads(sync) -> None:
    writer = bus.CrossRepoTransport(REMOTE)
    writer._sync_dir = sync
    reader = _transport(sync)
    got = _received(reader)
    asyncio.run(writer._write_to_sync_file(bus.TrinityEvent(topic="hello", source=REMOTE)))
    asyncio.run(reader._process_sync_files())
    assert got == ["hello"]


def test_a_handler_that_raises_is_logged_and_the_next_still_runs(sync, caplog) -> None:
    t = _transport(sync)

    async def broken(event):
        raise RuntimeError("handler broke")
    t._event_handlers.append(broken)
    got = _received(t)
    _file(sync).write_text(_line("a"))
    asyncio.run(t._process_sync_files())
    assert got == ["a"] and "Handler error: handler broke" in caplog.text
