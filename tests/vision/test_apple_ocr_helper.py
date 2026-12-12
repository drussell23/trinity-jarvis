"""The OCR helper never outlives the call that started it.

The helper here is a harmless stand-in (a shell script that records its pid
and sleeps): nothing is recognised and no image is read.
"""
from __future__ import annotations

import asyncio
import os
import stat
import time

import pytest

from backend.vision import apple_ocr


def stand_in(tmp_path, body: str) -> str:
    script = tmp_path / "helper.sh"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


@pytest.fixture
def helpers(monkeypatch):
    """Every helper process the module starts, as asyncio made it."""
    made = []
    real = asyncio.create_subprocess_exec

    async def recording(*cmd, **kwargs):
        proc = await real(*cmd, **kwargs)
        made.append(proc)
        return proc
    monkeypatch.setattr(apple_ocr.asyncio, "create_subprocess_exec", recording)
    return made


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)                                  # signal 0: asks, sends nothing
    except ProcessLookupError:
        return False
    return True


async def until(condition) -> None:
    deadline = time.monotonic() + 10.0
    while not condition():
        assert time.monotonic() < deadline, "never happened"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_a_helper_that_runs_past_the_timeout_is_killed(tmp_path, monkeypatch, helpers):
    monkeypatch.setattr(apple_ocr, "_get_compiled_binary", lambda: stand_in(tmp_path, "exec sleep 30"))
    assert await apple_ocr.apple_ocr_read_async("unused.png", timeout_s=0.3) == []
    (proc,) = helpers
    assert proc.returncode is not None and proc.returncode != 0     # killed and reaped, not left to finish
    assert not alive(proc.pid)


@pytest.mark.asyncio
async def test_a_helper_whose_caller_is_cancelled_is_killed(tmp_path, monkeypatch, helpers):
    monkeypatch.setattr(apple_ocr, "_get_compiled_binary", lambda: stand_in(tmp_path, "exec sleep 30"))
    reading = asyncio.ensure_future(apple_ocr.apple_ocr_read_async("unused.png", timeout_s=30.0))
    await until(lambda: helpers)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    await until(lambda: helpers[0].returncode is not None)
    assert not alive(helpers[0].pid)


@pytest.mark.asyncio
async def test_a_helper_that_answers_in_time_is_read(tmp_path, monkeypatch):
    script = stand_in(tmp_path, """echo '[{"text": "ready", "confidence": 0.9}, {"text": "faint", "confidence": 0.1}]'""")
    monkeypatch.setattr(apple_ocr, "_get_compiled_binary", lambda: script)
    assert await apple_ocr.apple_ocr_read_async("unused.png", timeout_s=5.0) == [{"text": "ready", "confidence": 0.9}]
