"""One owner for each heavy job (RC6): a second one cannot be added quietly.

Two owners of one job each pay for it: two copies of the speaker model, two
screen streams, two desktop watchers. Read from the source, by file and function.

* the desktop watcher has one owner, and that is asserted outright;
* the speaker model and the screen stream still have several. Those are listed
  here, and the list only ever gets shorter: a new one fails, and one that is
  gone must be taken off.

Single pictures are another rule's (``test_capture_gate_coverage.py``). What a
reading of the text cannot see is a class or a path handed in from elsewhere.
"""
from __future__ import annotations

import ast
import functools
import subprocess
from pathlib import Path
from typing import Callable, Dict, Iterator, Optional, Set, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[2]
Site = Tuple[str, str]

_SPEAKER = "EncoderClassifier"
_LOADERS = ("from_hparams", "safe_from_hparams")
_STREAMS = ("AVCaptureSession", "AVCaptureScreenInput", "SCStream")
_STREAM_CALLS = ("CGDisplayStreamCreate", "CGDisplayStreamCreateWithDispatchQueue")
_WATCHER = "desktop_watcher"
_STARTERS = ("start_worker", "Popen", "run", "create_subprocess_exec", "create_subprocess_shell")

#: Who loads a speaker model now. The one that stays is the operator's choice (Wave 2).
SPEAKER_LOADERS: Set[Site] = {
    ("backend/core/ouroboros/governance/comms/duplex/biometric_scorer.py", "_default_load"),
    ("backend/core/process_isolated_ml_loader.py", "_worker_load_speechbrain_model"),
    ("backend/voice/engines/speechbrain_engine.py", "_inner_encoder_load"),
    ("backend/voice/engines/speechbrain_engine.py", "_load_ecapa_fallback"),
    ("backend/voice/speaker_recognition.py", "_load_speechbrain_model"),
    ("backend/voice_unlock/intelligent_voice_unlock_service.py", "_load_model"),
    ("backend/voice_unlock/ml_engine_registry.py", "_load_sync"),
}
#: Who opens a screen stream from Python now. ``jarvis-sightd`` is the owner, and it is native.
STREAM_OPENERS: Set[Site] = {
    ("backend/vision/macos_native_capture.py", "start_capture"),
    ("backend/vision/macos_video_capture_advanced.py", "_start_avfoundation_capture"),
    ("backend/vision/macos_video_capture_advanced.py", "start_capture"),
    ("backend/vision/video_stream_capture.py", "start_capture"),
}


def _name(node: Optional[ast.AST]) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _loads_a_speaker_model(call: ast.Call) -> bool:
    """``EncoderClassifier.from_hparams(...)`` or ``safe_from_hparams(<that class, or its dotted name>, ...)``."""
    if _name(call.func) not in _LOADERS:
        return False
    given = [call.func.value] if isinstance(call.func, ast.Attribute) else []
    return any(_name(node) == _SPEAKER or (isinstance(node, ast.Constant) and str(node.value).endswith("." + _SPEAKER))
               for node in given + call.args[:1])


def _opens_a_stream(call: ast.Call) -> bool:
    """``AVCaptureSession.alloc()`` (and its like), or a ``CGDisplayStreamCreate`` call."""
    if _name(call.func) in _STREAM_CALLS:
        return True
    return isinstance(call.func, ast.Attribute) and call.func.attr == "alloc" and _name(call.func.value) in _STREAMS


def _makes_a_watch(call: ast.Call) -> bool:
    return _name(call.func) == "DesktopWatch"


def _sites(tree: ast.AST, found: Callable[[ast.Call], bool]) -> Iterator[str]:
    """The innermost function around each call *found* says yes to."""
    def visit(node: ast.AST, owner: str) -> Iterator[str]:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node.name
        if isinstance(node, ast.Call) and found(node):
            yield owner
        for child in ast.iter_child_nodes(node):
            yield from visit(child, owner)
    return visit(tree, "<module>")


def _starts_the_watcher(tree: ast.AST) -> bool:
    """The file names the watcher's program in a string and starts processes."""
    named = any(isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) < 200
                and n.value.endswith((_WATCHER, _WATCHER + ".py")) for n in ast.walk(tree))
    return named and any(isinstance(n, ast.Call) and _name(n.func) in _STARTERS for n in ast.walk(tree))


@functools.lru_cache(maxsize=1)
def _trees() -> Dict[str, ast.AST]:
    """Every shipped Python file that names one of the jobs, parsed once."""
    listed = subprocess.run(["git", "ls-files", "backend/*.py", "unified_supervisor.py"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout.splitlines()
    words = (_SPEAKER, "CGDisplayStream", _WATCHER, "DesktopWatch", *_STREAMS)
    trees = {}
    for name in listed:
        if "/tests/" in name or "/test_" in name or not (ROOT / name).is_file():
            continue
        text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
        if any(word in text for word in words):
            trees[name] = ast.parse(text)
    return trees


def _owners(found: Callable[[ast.Call], bool]) -> Set[Site]:
    return {(name, owner) for name, tree in _trees().items() for owner in _sites(tree, found)}


@pytest.mark.parametrize("found, listed, job", [
    (_loads_a_speaker_model, SPEAKER_LOADERS, "loads a speaker model"),
    (_opens_a_stream, STREAM_OPENERS, "opens a screen stream"),
])
def test_no_new_owner_and_none_listed_that_is_gone(found, listed, job):
    now = _owners(found)
    assert now - listed == set(), f"one more place that {job}: ask the owner for it instead"
    assert listed - now == set(), f"no longer {job}: take it off the list"


def test_the_desktop_watcher_has_one_owner():
    assert _owners(_makes_a_watch) == {("backend/core/desktop_watch.py", "get_desktop_watch")}
    assert {name for name, tree in _trees().items() if _starts_the_watcher(tree)} == {"backend/core/desktop_watch.py"}


@pytest.mark.parametrize("source, found, n", [
    ("def f():\n    EncoderClassifier.from_hparams(source=s)\n", _loads_a_speaker_model, 1),
    ("m.EncoderClassifier.from_hparams(source=s)\n", _loads_a_speaker_model, 1),
    ("safe_from_hparams(EncoderClassifier, source=s)\n", _loads_a_speaker_model, 1),
    ("safe_from_hparams('speechbrain.inference.speaker.EncoderClassifier', source=s)\n", _loads_a_speaker_model, 1),
    ("safe_from_hparams('speechbrain.inference.ASR.EncoderDecoderASR', source=s)\n", _loads_a_speaker_model, 0),
    ("EncoderDecoderASR.from_hparams(source=s)\n", _loads_a_speaker_model, 0),
    ("x = EncoderClassifier\n", _loads_a_speaker_model, 0),
    ("AVFoundation.AVCaptureSession.alloc().init()\n", _opens_a_stream, 1),
    ("SCStream.alloc().initWithFilter_(f)\n", _opens_a_stream, 1),
    ("Quartz.CGDisplayStreamCreate(1, 2)\n", _opens_a_stream, 1),
    ("NSObject.alloc().init()\n", _opens_a_stream, 0),
    ("dw.DesktopWatch()\n", _makes_a_watch, 1),
    ("dw.get_desktop_watch()\n", _makes_a_watch, 0),
])
def test_each_shape_is_seen_and_each_look_alike_is_not(source, found, n):
    assert len(list(_sites(ast.parse(source), found))) == n


@pytest.mark.parametrize("source, started", [
    ("subprocess.Popen([py, 'backend/ghost_hands/desktop_watcher.py'])\n", True),
    ("async def f():\n    await create_subprocess_exec(py, '-m', 'backend.ghost_hands.desktop_watcher')\n", True),
    ("subprocess.Popen([py, 'cgevent_worker.py'])\n", False),
    ("names = {'backend/ghost_hands/desktop_watcher.py'}\n", False),
])
def test_a_second_start_of_the_watcher_is_seen(source, started):
    assert _starts_the_watcher(ast.parse(source)) is started
