"""The vision handler is built once, off the event loop.

2026-11-15 08:27:30: its subsystems were constructed on the loop (5.8 s) when
the kernel activated screen observation. The kernel now asks
``aget_vision_command_handler``, which builds the one instance on a worker
thread, under the same lock the blocking getter takes.
"""
from __future__ import annotations

import inspect
import os
import subprocess
import sys
import textwrap
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]

#: Run in a clean interpreter: the module's import chain reaches transformers,
#: which another test's speech-engine import (its torchvision shim) can leave
#: unimportable in a shared pytest process.
_PROBE = textwrap.dedent("""
    import asyncio, sys, threading
    sys.path[:0] = [".", "backend"]
    from backend.api import vision_command_handler as vch

    built = []

    class Handler:
        def __init__(self):
            built.append(threading.current_thread() is threading.main_thread())

    vch.VisionCommandHandler = Handler
    vch._vision_command_handler_instance = None

    async def run():
        first, second = await asyncio.gather(vch.aget_vision_command_handler(), vch.aget_vision_command_handler())
        return first, second, vch.get_vision_command_handler()

    a, b, c = asyncio.run(run())
    assert a is b is c, "one instance"
    assert built == [False], built
    print("ok")
""")


def test_the_vision_handler_is_built_once_off_the_loop():
    out = subprocess.run([sys.executable, "-c", _PROBE], cwd=str(REPO), capture_output=True, text=True,
                         timeout=float(os.environ.get("JARVIS_TEST_SUBPROCESS_TIMEOUT_S", "240")))
    assert out.returncode == 0 and out.stdout.strip().endswith("ok"), out.stderr[-2000:]


def test_the_kernel_never_builds_the_vision_handler_on_the_loop():
    """It built one for its own screen analyzer (through the off-loop getter);
    that analyzer is retired (Part 5 PR 3) -- and the on-loop build stays gone."""
    import unified_supervisor as us
    src = inspect.getsource(us.JarvisSystemKernel)
    assert "vision_handler = get_vision_command_handler()" not in src
