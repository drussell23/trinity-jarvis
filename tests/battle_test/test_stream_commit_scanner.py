"""Flow mode reads each streamed character a bounded number of times (paper §114.8 defect 17).

Inside an unclosed code fence nothing can be committed, so the commit offset
stood still and every 16 ms tick rescanned the whole fence: 17 ms at 100,000
characters, more than the tick itself. The renderer now asks a
:class:`CommitScanner` that carries the fence state across ticks and reads
only what was appended. These tests pin the cost as an operation count
(characters examined), never as wall time, and pin that the incremental
answer is the pure function's answer for fences and blank lines split across
appends at every position.
"""
from __future__ import annotations

import asyncio
import random

import pytest

from backend.core.ouroboros.battle_test import stream_renderer as sr


def _feed(text: str, sizes):
    scanner, got, at = sr.CommitScanner(), [], 0
    for size in sizes:
        at = min(len(text), at + size)
        got.append((at, scanner.advance(text[:at])))
        if at == len(text):
            break
    return scanner, got


def test_a_long_open_fence_costs_linear_work_not_a_rescan_per_tick():
    text = "intro\n\n```python\n" + "".join(f"x = {i}\n\n" for i in range(20_000))
    size, ticks = 50, len(text) // 50 + 1
    scanner, got = _feed(text, [size] * ticks)
    assert got[-1][1] == len("intro\n\n")                  # nothing inside the fence commits
    # Each char is read once and searched for a line end at least once (a line
    # still being written is searched again next tick): linear, never a rescan.
    assert 2 * len(text) <= scanner.chars_scanned <= 3 * len(text)
    # A rescan of the open fence per tick would read ~ len(text) * ticks / 2 characters.
    assert scanner.chars_scanned * 100 < len(text) * ticks


def test_a_line_written_one_character_at_a_time_is_still_linear():
    text = "a" * 50_000 + "\n\nb"
    scanner, got = _feed(text, [1] * len(text))
    assert got[-1][1] == 50_002
    assert scanner.chars_scanned <= 3 * len(text)


@pytest.mark.parametrize("text", [
    "para one.\n\n```\ncode\n\nmore code\n```\n\nafter\n\ntail",
    "~~~\n\n~~~\n\nx\n\n",
    "a\r\n\r\nb\n\n```py\n\n",
    "  ```  \n\n``` \n\nend\n",
    "no newline at all",
    "\n\n\n```\n",
])
def test_every_split_gives_the_pure_functions_answer(text):
    for cut in range(len(text) + 1):
        for second in range(cut, len(text) + 1):
            scanner = sr.CommitScanner()
            for at in (cut, second, len(text)):
                assert scanner.advance(text[:at]) == sr.find_commit_boundary(text[:at]), (cut, second, at)


def test_random_chunkings_agree_with_the_pure_function():
    rng = random.Random(7)
    pieces = ["```", "~~~", "\n", "\n\n", "text ", "`", "``", " ", "\r\n", "py"]
    for _ in range(300):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 60)))
        scanner, at = sr.CommitScanner(), 0
        while at < len(text):
            at = min(len(text), at + rng.randint(1, 7))
            assert scanner.advance(text[:at]) == sr.find_commit_boundary(text[:at]), (text, at)


def test_a_shorter_buffer_is_a_new_stream():
    scanner = sr.CommitScanner()
    assert scanner.advance("one\n\n```\n") == 5
    assert scanner.advance("x\n\n") == 3
    assert scanner.advance("x\n\ny") == 3


class _FakeConsole:
    def __init__(self) -> None:
        self.printed = []

    def print(self, renderable) -> None:
        self.printed.append(getattr(renderable, "markup", renderable))


class _FakeLive:
    def __init__(self) -> None:
        self.console = _FakeConsole()
        self.updates = []

    def update(self, renderable) -> None:
        self.updates.append(getattr(renderable, "markup", renderable))

    def stop(self) -> None:
        pass


@pytest.fixture
def renderer(monkeypatch):
    monkeypatch.setenv("JARVIS_UI_STREAMING_ENABLED", "1")
    monkeypatch.setenv("JARVIS_UI_STREAMING_FLOW_MODE_ENABLED", "1")
    sr.reset_stream_renderer()
    r = sr.StreamRenderer()

    async def boot():
        r.start("op-scan-test", "claude")
    asyncio.run(boot())
    r._live = _FakeLive()
    sr._STREAM_OP.set("op-scan-test")
    yield r
    sr.reset_stream_renderer()


def test_the_renderer_ticks_through_a_long_fence_at_linear_cost(renderer, monkeypatch):
    calls = []
    monkeypatch.setattr(sr, "find_commit_boundary", lambda *a, **k: calls.append(a) or 0)
    body = "lead\n\n```\n" + "row\n\n" * 600 + "```\n\nafter\n\n"
    for i in range(0, len(body), 40):
        renderer._buffer = body[: i + 40]
        renderer._render_buffer_safe()
    assert calls == []                                     # no from-scratch scan per tick
    assert renderer._commit_scanner.chars_scanned <= 3 * len(body)
    printed = renderer._live.console.printed
    assert printed[0] == "lead\n\n"
    assert "".join(printed) == body                        # the fence was committed whole, once it closed
    assert sum(1 for p in printed if "```" in p) == 1


def test_a_fence_marker_split_across_ticks_still_holds_the_block(renderer):
    for piece in ("text\n\n`", "``\nin", "side\n\n", "still inside\n", "``", "`\n\nout\n\n"):
        renderer._buffer += piece
        renderer._render_buffer_safe()
    printed = renderer._live.console.printed
    assert printed == ["text\n\n", "```\ninside\n\nstill inside\n```\n\nout\n\n"]


def test_a_second_stream_on_the_same_renderer_starts_its_scan_over(renderer):
    renderer._buffer = "first\n\n```\nopen fence never closed\n"
    renderer._render_buffer_safe()
    renderer.end()
    renderer.start("op-scan-test-2", "claude")
    renderer._live = _FakeLive()
    sr._STREAM_OP.set("op-scan-test-2")
    renderer._buffer = "second stream, longer than the first one was\n\nmore"
    renderer._render_buffer_safe()
    assert renderer._live.console.printed == ["second stream, longer than the first one was\n\n"]
