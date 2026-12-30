"""The frame ring has one layout, and only the native reader reads it.

The Python reader spelled the ring's offsets (8, 12, 16, 28, 32, 36) and its
own RING_SIZE beside the native writer's; a benchmark kept a third copy. A
writer of another layout would have been read as garbage. Now the layout is
defined once (CSightCapture/shm_frame_bridge.h), the native
RingReader is the only code that reads it, and these guards keep it so.
(The behaviour is pinned in test_ferrari_ring_v2_native.py, on the build.)
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "backend" / "native_extensions"
ENGINE = "JARVIS-Apple/JARVISKit/Sources/CSightCapture/"


def _tracked(*patterns: str):
    out = subprocess.run(["git", "ls-files", "--", *patterns], cwd=ROOT, capture_output=True, text=True,
                         check=True).stdout.split()
    return [ROOT / rel for rel in out if "/archive/" not in rel]


def test_the_layout_is_defined_once():
    defined = [p.relative_to(ROOT).as_posix() for p in _tracked("backend/native_extensions/*") + _tracked(ENGINE + "*")
               if p.suffix in (".h", ".hpp", ".mm", ".cpp") and "struct RingHeader {" in p.read_text(errors="replace")]
    assert defined == [ENGINE + "shm_frame_bridge.h"]


def test_the_python_reader_spells_no_offset():
    source = (ROOT / "backend/vision/shm_frame_reader.py").read_text()
    imported = {alias.name.split(".")[0] for node in ast.walk(ast.parse(source))
                if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in (node.names if isinstance(node, ast.Import) else [ast.alias(node.module or "")])}
    assert not imported & {"struct", "mmap", "ctypes"}
    for name in ("HEADER_SIZE", "RING_SIZE", "unpack_from", "shm_open", "frombuffer"):
        assert name not in source, name


def test_no_python_opens_shared_memory_itself():
    """Only the native writer and reader open a ring (a test of the reclaim
    makes an old-layout ring on purpose, through Python's own C wrapper; the
    layout tests read the raw bytes at the offsets the extension reports)."""
    found = []
    for path in _tracked("backend/*.py", "tests/*.py"):
        if path.name in ("test_ferrari_ring_v2_native.py", "test_ferrari_ring_v3_native.py",
                         "test_window_settle_native.py", "test_capture_filter_gate_native.py") \
                or path == Path(__file__).resolve():
            continue
        try:
            tree = ast.parse(path.read_bytes())
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            func = node.func if isinstance(node, ast.Call) else None
            called = getattr(func, "attr", None) or getattr(func, "id", None)
            if called == "shm_open":
                found.append(path.relative_to(ROOT).as_posix())
    assert found == []


def test_both_callers_take_whole_rgb_frames_and_neither_cleans_a_ring():
    pipeline = (ROOT / "backend/vision/realtime/frame_pipeline.py").read_text()
    loop = (ROOT / "backend/vision/lean_loop.py").read_text()
    assert "read_latest(rgb=True)" in pipeline and "read_current(rgb=True)" in loop
    assert "cleanup_stale" not in pipeline
    assert "[:, :, [2, 1, 0]]" not in loop                  # converted in the reader's one pass


def test_the_build_check_requires_the_ring_reader():
    script = (NATIVE / "build_capture_stream.sh").read_text()
    assert "hasattr(m, 'RingReader')" in script and "'version' in m.ring_layout()" in script


def test_a_named_ring_the_stream_cannot_own_stops_its_start():
    mm = (ROOT / ENGINE / "fast_capture_stream.mm").read_text()
    named = mm[mm.index("if (!config.shm_name.empty()) {"):]
    failing = named[:named.index("delegate.shmWriter = &shm_writer;")]
    assert "last_error = " in failing and "return false;" in failing


def test_the_stream_target_keeps_ieee_floats():
    """The stream classifies floats the capture source gives it (changed
    regions): under -ffast-math the compiler may assume no NaN, and a NaN
    region was kept as a change."""
    cmake = (NATIVE / "CMakeLists.txt").read_text()
    block = cmake[cmake.index("target_compile_options(fast_capture_stream PRIVATE"):]
    block = block[:block.index(")")]
    assert "-ffast-math" not in block and "-ffinite-math-only" not in block


def test_the_lean_loop_reads_the_current_frame_only_of_a_readable_stream():
    loop = (ROOT / "backend/vision/lean_loop.py").read_text()
    shm = loop[loop.index("def _try_shm_direct"):]
    shm = shm[:shm.index("\n    def ", 1)]
    gate = shm.index("stream_supervisor.of(SHM_NAME)")       # the stream's one owner, never a second judge
    assert gate < shm.index("read_current(rgb=True)")
    assert ".readable" in shm and 'stream_state() != "active"' in shm and ".assess()" not in shm
