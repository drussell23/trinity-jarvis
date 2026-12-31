"""A capture stream writes a shared-memory ring only when it names one.

The native StreamConfig's default ring WAS the main display's
(``/jarvis_frame_bridge``), so every stream that named none -- the
``macos_sck_stream`` wrapper behind VideoWatcher and frame_pipeline's ``sck``
mode -- opened the main display's ring and resized it under the vision loop,
and its own frames never reached ``get_frame()`` (a stream with a ring writes
only the ring). Now a stream that names no ring writes none.

Also: the visual monitor agent's 5 s ``vmsi_state.json`` loop -- a file
nothing in any repo reads, written synchronously on the event loop -- is gone.
"""
from __future__ import annotations

import ast
import functools
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "backend" / "native_extensions"
MAIN_RING = "/jarvis_frame_bridge"


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ------------------------------------------------------------------ native: no default ring

def test_the_native_config_names_no_ring_by_default():
    header = _text("JARVIS-Apple/JARVISKit/Sources/CSightCapture/fast_capture_stream.h")
    declared = re.findall(r"std::string\s+shm_name\s*(=\s*[^;]*)?;", header)
    assert declared == [""], f"shm_name must have no default ring, found {declared!r}"


def test_the_writer_has_no_ring_to_fall_into_and_refuses_an_unnamed_one():
    bridge = _text("JARVIS-Apple/JARVISKit/Sources/CSightCapture/shm_frame_bridge.h")
    assert re.search(r"explicit ShmFrameWriter\(std::string name, ", bridge)
    assert "ShmFrameWriter(std::string name =" not in bridge
    body = bridge[bridge.index("bool open(uint32_t width"):]
    first = body.split("\n")[1].strip()
    assert first == 'if (name_.empty()) { error_ = "no ring named: none is written"; return false; }'


def test_a_stream_opens_its_ring_only_when_it_names_one():
    mm = _text("JARVIS-Apple/JARVISKit/Sources/CSightCapture/fast_capture_stream.mm")
    opens = re.findall(r"shm_writer\.open\(", mm)
    assert len(opens) == 1
    named = mm[mm.index("if (!config.shm_name.empty()) {"):]
    assert named.index("if (!shm_writer.open(scaled_width, scaled_height, 4)) {") < named.index("return false;")
    assert "delegate.shmWriter = nullptr;" in mm[:mm.index("if (!config.shm_name.empty()) {")]


# ------------------------------------------------------------------ Python: only the owner names the main ring

def _names_the_main_ring(node) -> bool:
    return isinstance(node, ast.Constant) and node.value in (MAIN_RING, MAIN_RING.encode())


def _rings_given(node) -> list:
    """What *node* assigns to a ``shm_name``, as source."""
    if not isinstance(node, ast.Assign):
        return []
    return [ast.unparse(node.value) for target in node.targets
            if isinstance(target, ast.Attribute) and target.attr == "shm_name"]


@functools.lru_cache(maxsize=1)
def _ring_facts():
    """(who spells the main ring's name, who is given which ring), from every
    tracked production Python file. Each file's tree is dropped once read: all
    of them held at once kept the process minutes at its exit."""
    listed = subprocess.run(["git", "ls-files", "--", "backend/*.py", "unified_supervisor.py"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout.split()
    spelled, given = [], []
    for rel in listed:
        if "/tests/" in rel or "/archive/" in rel:
            continue
        try:
            tree = ast.parse((ROOT / rel).read_bytes())
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if _names_the_main_ring(node):
                spelled.append(rel)
            given += [(rel, source) for source in _rings_given(node)]
    return tuple(spelled), tuple(given)


def test_only_the_ring_reader_spells_the_main_rings_name():
    spelled, _given = _ring_facts()
    assert spelled == ("backend/vision/shm_frame_reader.py",), spelled


def test_every_ring_a_stream_is_given_comes_from_ring_name():
    """Python sets ``shm_name`` in one place: frame_pipeline, from the ring
    ``shm_frame_reader.ring_name()`` chose for its display or window."""
    _spelled, given = _ring_facts()
    assert given == (("backend/vision/realtime/frame_pipeline.py", "self._ring.decode()"),), given
    pipeline = _text("backend/vision/realtime/frame_pipeline.py")
    assert "self._ring = ring_name(" in pipeline or "self._ring = shm_frame_reader.ring_name(" in pipeline \
        or re.search(r"self\._ring\s*=\s*[\w.]*ring_name\(", pipeline)


def test_the_streaming_wrapper_names_no_ring():
    wrapper = _text("backend/native_extensions/macos_sck_stream.py")
    assert "shm_name" not in wrapper          # its frames come through get_frame(), not a ring


# ------------------------------------------------------------------ the agent writes no state file on a timer

def test_nothing_reads_the_file_the_loop_wrote():
    hits = subprocess.run(["git", "grep", "-l", "-F", "vmsi_state", "--", "*.py", "*.sh", "*.yaml", "*.yml", "*.json",
                           ":!" + str(Path(__file__).resolve().relative_to(ROOT))],
                          cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert hits == []
