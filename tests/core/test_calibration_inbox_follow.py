"""The impostor inbox is followed on the kernel's word, and never looked at on the event loop.

Live boot 2026-11-25 13:16 (loop-stalls.log dump 4/8): the event loop wedged
2.21 s in ``voiceprint_calibration._follow_inbox`` -> ``Path.is_dir`` -> stat,
the once-a-second look at an inbox that is almost always empty. Now the inbox
-- and every batch still awaiting its manifest (written LAST, inside the
batch, so the inbox alone would never tell of it) -- is watched through
``backend.core.file_watch``, and each look runs off the loop.
"""
from __future__ import annotations

import asyncio
import json
import os
import select
import threading
from pathlib import Path

import pytest

from backend.core import file_watch
from backend.voice_unlock import voiceprint_calibration as vc

kqueue_only = pytest.mark.skipif(not file_watch.available(), reason="kqueue is macOS/BSD")


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "voiceprint"))
    root = vc.inbox_dir()
    assert root == tmp_path / "voiceprint" / vc.INBOX_NAME
    return root


class Ingest:
    """``ingest_impostor_inbox``, counted: it takes every ready batch away, as the real one does."""

    def __init__(self, root: Path) -> None:
        self.root, self.calls, self.took = root, 0, []

    async def __call__(self, **_kw):
        self.calls += 1
        for batch in sorted(self.root.iterdir()) if self.root.is_dir() else ():
            if (batch / "manifest.json").exists():
                self.took.append(batch.name)
                for f in batch.iterdir():
                    f.unlink()
                batch.rmdir()
        return len(self.took)


async def _until(condition, budget_s=5.0):
    from backend.core.adaptive_poll import until

    async def now():
        return True if condition() else None
    return await until(now, budget_s=budget_s, first_pause_s=0.01)


def _batch(root: Path, name: str, *, manifest: bool) -> Path:
    batch = root / name
    batch.mkdir(parents=True)
    (batch / "a.wav").write_bytes(b"RIFF")
    if manifest:
        (batch / "manifest.json").write_text(json.dumps({"schema": vc.MANIFEST_SCHEMA}))
    return batch


# -- one look -----------------------------------------------------------------------------------------------

def test_a_look_at_the_inbox_says_what_is_ready_and_what_is_awaited(tmp_path):
    root = tmp_path / "inbox"
    assert vc._survey_inbox(root) == (False, [])
    root.mkdir()
    assert vc._survey_inbox(root) == (False, [])
    waiting = _batch(root, "batch-1", manifest=False)
    (root / "stray-file").write_text("")                       # not a batch
    assert vc._survey_inbox(root) == (False, [waiting / "manifest.json"])
    _batch(root, "batch-2", manifest=True)
    ready, awaited = vc._survey_inbox(root)
    assert ready and awaited == [waiting / "manifest.json"]


# -- following --------------------------------------------------------------------------------------------

@kqueue_only
def test_a_batch_is_ingested_when_its_manifest_is_written_not_before(inbox, monkeypatch):
    ingest = Ingest(inbox)
    monkeypatch.setattr(vc, "ingest_impostor_inbox", ingest)

    async def go():
        task = asyncio.ensure_future(vc._follow_inbox())
        await asyncio.sleep(0.3)                                  # the inbox does not exist yet
        batch = _batch(inbox, "batch-7", manifest=False)          # created; its manifest comes last
        await asyncio.sleep(0.3)
        before_manifest = list(ingest.took)
        (batch / "manifest.json").write_text(json.dumps({"schema": vc.MANIFEST_SCHEMA}))
        assert await _until(lambda: ingest.took == ["batch-7"])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return before_manifest
    assert asyncio.run(go()) == []


@kqueue_only
def test_the_real_queue_is_ingested(inbox, monkeypatch, tmp_path):
    ingest = Ingest(inbox)
    monkeypatch.setattr(vc, "ingest_impostor_inbox", ingest)
    recording = tmp_path / "rec.wav"
    recording.write_bytes(b"RIFF")

    async def go():
        task = asyncio.ensure_future(vc._follow_inbox())
        await asyncio.sleep(0.2)
        batch = vc.queue_batch(channel="raw", basis="operator", items=[], files={"rec.wav": recording})
        assert await _until(lambda: ingest.took == [batch.name])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())


@kqueue_only
def test_a_still_inbox_is_not_looked_at_again(inbox, monkeypatch):
    inbox.mkdir(parents=True)
    ingest = Ingest(inbox)
    monkeypatch.setattr(vc, "ingest_impostor_inbox", ingest)
    looks = []
    real = vc._survey_inbox
    monkeypatch.setattr(vc, "_survey_inbox", lambda root: looks.append(1) or real(root))
    monkeypatch.setenv("JARVIS_VOICEPRINT_PROJECTION_REFRESH_S", "0.01")   # would spin if it still looked on a timer

    async def go():
        task = asyncio.ensure_future(vc._follow_inbox())
        await asyncio.sleep(0.5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert looks == [1] and ingest.calls == 0                     # the one look on arming; nothing ready


@kqueue_only
def test_a_batch_queued_before_the_follow_started_is_not_missed(inbox, monkeypatch):
    ingest = Ingest(inbox)
    monkeypatch.setattr(vc, "ingest_impostor_inbox", ingest)
    _batch(inbox, "batch-early", manifest=True)

    async def go():
        task = asyncio.ensure_future(vc._follow_inbox())
        assert await _until(lambda: ingest.took == ["batch-early"])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())


@kqueue_only
def test_every_look_is_off_the_event_loop(inbox, monkeypatch):
    ingest = Ingest(inbox)
    monkeypatch.setattr(vc, "ingest_impostor_inbox", ingest)
    threads = []
    real = vc._survey_inbox
    monkeypatch.setattr(vc, "_survey_inbox", lambda root: threads.append(threading.get_ident()) or real(root))

    async def go():
        loop_thread = threading.get_ident()
        task = asyncio.ensure_future(vc._follow_inbox())
        await asyncio.sleep(0.2)
        _batch(inbox, "batch-1", manifest=True)
        assert await _until(lambda: ingest.took == ["batch-1"])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return loop_thread
    loop_thread = asyncio.run(go())
    assert threads and loop_thread not in threads


@kqueue_only
def test_a_failing_pass_keeps_following(inbox, monkeypatch):
    calls = []

    async def failing(**_kw):
        calls.append(1)
        raise OSError("disk")
    monkeypatch.setattr(vc, "ingest_impostor_inbox", failing)

    async def go():
        task = asyncio.ensure_future(vc._follow_inbox())
        await asyncio.sleep(0.2)
        _batch(inbox, "batch-1", manifest=True)
        assert await _until(lambda: len(calls) >= 1)
        _batch(inbox, "batch-2", manifest=True)
        ok = await _until(lambda: len(calls) >= 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return ok
    assert asyncio.run(go())


@kqueue_only
def test_stopping_the_follow_takes_its_descriptor_off_the_loop(inbox, monkeypatch):
    monkeypatch.setattr(vc, "ingest_impostor_inbox", Ingest(inbox))
    made = []
    real = file_watch.FileWatch

    def recording(paths):
        watch = real(paths)
        made.append(watch.fileno())
        return watch
    monkeypatch.setattr(file_watch, "FileWatch", recording)

    async def go():
        loop = asyncio.get_running_loop()
        task = asyncio.ensure_future(vc._follow_inbox())
        assert await _until(lambda: made)
        assert made[0] in loop._selector.get_map()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return made[0] in loop._selector.get_map()
    assert asyncio.run(go()) is False


def test_without_kqueue_the_inbox_keeps_its_timed_look(inbox, monkeypatch):
    ingest = Ingest(inbox)
    monkeypatch.setattr(vc, "ingest_impostor_inbox", ingest)
    monkeypatch.setattr(file_watch, "available", lambda: False)
    monkeypatch.setenv("JARVIS_VOICEPRINT_PROJECTION_REFRESH_S", "0.01")
    _batch(inbox, "batch-1", manifest=True)

    async def go():
        task = asyncio.ensure_future(vc._follow_inbox())
        ok = await _until(lambda: ingest.took == ["batch-1"])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return ok
    assert asyncio.run(go())


# -- the watch's set can change ----------------------------------------------------------------------------

@kqueue_only
def test_a_watch_follows_the_paths_it_is_given_later(tmp_path):
    root = tmp_path / "inbox"
    root.mkdir()
    batch = root / "batch-1"
    batch.mkdir()
    with file_watch.FileWatch([root]) as watch:
        while select.select([watch.fileno()], [], [], 0.3)[0]:
            watch.drain()
        (batch / "manifest.json").write_text("{}")
        assert not select.select([watch.fileno()], [], [], 0.3)[0]  # inside the batch: the inbox says nothing
        (batch / "manifest.json").unlink()
        watch.set_paths([root, batch / "manifest.json"])
        assert batch in watch.watched()
        (batch / "manifest.json").write_text("{}")
        assert select.select([watch.fileno()], [], [], 1)[0] and watch.drain()
    watch.set_paths([root])                                       # closed: nothing
    assert watch.watched() == []


@kqueue_only
def test_one_change_is_one_pass_and_stopping_lets_the_watch_go(inbox, monkeypatch):
    """Each pass takes the watch's events (left pending, the follow would
    pass without end), and the follow's end closes the watch."""
    inbox.mkdir(parents=True)
    monkeypatch.setattr(vc, "ingest_impostor_inbox", Ingest(inbox))
    looks = []
    real = vc._survey_inbox
    monkeypatch.setattr(vc, "_survey_inbox", lambda root: looks.append(1) or real(root))

    async def go():
        before = len(os.listdir("/dev/fd"))
        task = asyncio.ensure_future(vc._follow_inbox())
        await asyncio.sleep(0.2)
        (inbox / "note").write_text("x")                          # one change
        assert await _until(lambda: len(looks) >= 2)
        await asyncio.sleep(0.3)
        settled = len(looks)
        await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return settled, len(looks), before, len(os.listdir("/dev/fd"))
    settled, final, before, after = asyncio.run(go())
    assert final == settled <= 3 and after <= before
