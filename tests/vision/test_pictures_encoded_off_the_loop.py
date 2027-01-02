"""A screenshot is flattened, compressed and written as text off the event loop (Memory Sovereign RC3).

The analyzer compressed off the loop, but flattened the transparency and wrote the base64 on it; with compression
off, and for every desktop of a several-desktop question, the whole encoding ran on it: 10-40 ms a picture on a quiet
Mac, with the voice waiting behind it. It also reported every compressed picture as 0 bytes (read after a rewind).
"""
from __future__ import annotations

import ast
import asyncio
import base64
import io
import threading
import types
from pathlib import Path
from typing import Any, List

import numpy as np
import pytest
from PIL import Image

from backend.vision import claude_vision_analyzer_main as cvm

HEAVY = {"_create_region_composite", "_encode_image", "_compress_now", "_picture_of", "_as_base64", "astype", "b64encode", "fromarray", "paste", "save"}


@pytest.fixture
def analyzer(monkeypatch):
    """The analyzer's own methods with no client, no threads and no screen; where each slow step ran."""
    one = cvm.ClaudeVisionAnalyzer.__new__(cvm.ClaudeVisionAnalyzer)
    one.config = types.SimpleNamespace(jpeg_quality=80, max_image_dimension=4000)
    one.executor = None
    one.swift = None

    async def swift() -> Any:
        return one.swift
    monkeypatch.setattr(one, "get_swift_vision", swift, raising=False)
    one.ran = []

    def noted(owner: Any, name: str) -> None:
        real = getattr(owner, name)

        def call(*a: Any, **k: Any) -> Any:
            one.ran.append((name, threading.current_thread() is threading.main_thread()))
            return real(*a, **k)
        monkeypatch.setattr(owner, name, call)
    noted(Image.Image, "save")
    noted(Image.Image, "paste")
    noted(cvm.base64, "b64encode")
    noted(Image, "fromarray")
    return one


def picture(mode: str = "RGBA", size: Any = (64, 40)) -> Image.Image:
    return Image.new(mode, size, (200, 30, 30, 255) if mode == "RGBA" else (200, 30, 30))


def on_the_loop(one: Any) -> List[str]:
    return [name for name, main in one.ran if main]


def opened(encoded: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(encoded)))


@pytest.mark.parametrize("mode", ["RGBA", "RGB"])
def test_compressing_runs_off_the_loop_and_says_the_size_it_made(analyzer, mode):
    encoded, size = asyncio.run(analyzer._compress_and_encode(picture(mode)))
    assert {"save", "b64encode"} <= {name for name, _ in analyzer.ran} and on_the_loop(analyzer) == []
    assert size == len(base64.b64decode(encoded)) > 0
    got = opened(encoded)
    assert got.format == "JPEG" and got.size == (64, 40)
    assert all(abs(a - b) < 12 for a, b in zip(got.convert("RGB").getpixel((5, 5)), (200, 30, 30)))


def test_what_is_see_through_becomes_white(analyzer):
    clear = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    encoded, _ = asyncio.run(analyzer._compress_and_encode(clear))
    assert min(opened(encoded).getpixel((8, 8))) > 245


def test_the_quality_is_the_one_asked_for_when_it_was_asked(analyzer, monkeypatch):
    """The setting is put back, and set by others, while the worker still compresses."""
    used: List[Any] = []
    real = Image.Image.save
    monkeypatch.setattr(Image.Image, "save", lambda s, *a, **k: used.append(k["quality"]) or real(s, *a, **k))
    gate = threading.Event()

    async def held(fn: Any, *a: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(None, lambda: (gate.wait(5), fn(*a))[1])
    monkeypatch.setattr(cvm, "call_off_loop", held)

    async def go() -> None:
        task = asyncio.ensure_future(analyzer._compress_and_encode(picture("RGB")))
        await asyncio.sleep(0.05)
        analyzer.config.jpeg_quality = 5
        gate.set()
        await task
    asyncio.run(go())
    assert used == [80]


def test_the_swift_helper_compresses_off_the_loop_too(analyzer):
    where: List[bool] = []

    def compress(image: Any) -> bytes:
        where.append(threading.current_thread() is threading.main_thread())
        return b"swift made this"
    analyzer.swift = types.SimpleNamespace(enabled=True, compress_image=compress)
    assert asyncio.run(analyzer._compress_and_encode(picture())) == (base64.b64encode(b"swift made this").decode(), 15)
    assert where == [False] and on_the_loop(analyzer) == ["b64encode"]      # the last one is this test's own


def test_a_swift_helper_that_fails_or_is_off_leaves_it_to_us(analyzer):
    def fails(image: Any) -> bytes:
        raise RuntimeError("no metal")
    for swift in (types.SimpleNamespace(enabled=True, compress_image=fails),
                  types.SimpleNamespace(enabled=False, compress_image=lambda i: pytest.fail("it is off"))):
        analyzer.swift = swift
        encoded, size = asyncio.run(analyzer._compress_and_encode(picture()))
        assert opened(encoded).format == "JPEG" and size > 0


@pytest.mark.parametrize("wrap", [lambda a: a, lambda a: types.SimpleNamespace(screenshot=a)], ids=["array", "capture"])
def test_a_captured_array_becomes_a_picture_off_the_loop(analyzer, wrap):
    array = np.full((40, 64, 3), 77, dtype=np.int32)                        # 32 bits a colour: copied to 8 first
    got, _ = asyncio.run(analyzer._preprocess_image(wrap(array)))
    assert got.size == (64, 40) and got.getpixel((3, 3)) == (77, 77, 77)
    assert "fromarray" in {name for name, _ in analyzer.ran} and on_the_loop(analyzer) == []


def test_a_picture_too_big_to_send_is_made_smaller_and_the_callers_own_is_left_alone(analyzer, monkeypatch):
    monkeypatch.setenv("JARVIS_VISION_MAX_DIM", "300")
    noise = Image.fromarray(np.random.default_rng(3).integers(0, 255, (2600, 2600, 3), dtype=np.uint8))
    analyzer.config.jpeg_quality = 95
    encoded = analyzer._encode_image(noise)
    assert max(opened(encoded).size) == 300 and noise.size == (2600, 2600)


@pytest.mark.parametrize("mode", ["critical", "normal"])
def test_the_important_regions_are_put_in_one_picture(analyzer, mode):
    areas = [{"x": 0, "y": 0, "width": 20, "height": 10, "importance": 0.5},
             {"x": 30, "y": 20, "width": 20, "height": 10, "importance": 0.9}]
    made = analyzer._create_region_composite(picture("RGB"), areas, mode)
    assert made.mode == "RGB" and made.size[0] >= 20 and made.size[1] >= 10
    assert (200, 30, 30) in {c for _, c in made.getcolors(99999)}


def test_no_coroutine_of_the_analyzer_encodes_a_picture_itself():
    tree = ast.parse(Path(cvm.__file__).read_text(encoding="utf-8"))
    nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
    found: List[str] = []
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)):
        left: List[ast.AST] = list(fn.body)
        while left:
            node = left.pop()
            left += [] if isinstance(node, nested) else list(ast.iter_child_nodes(node))
            name = getattr(node.func, "attr", "") if isinstance(node, ast.Call) else ""
            if name in HEAVY:
                found.append(f"{fn.name}: {name}")
    # fromarray wraps the memory it is given (under a millisecond); only the copies before it cost
    assert sorted(set(found)) == ["_capture_from_video_stream: fromarray", "_capture_multi_space: fromarray",
                                  "analyze_screenshot: fromarray"]
