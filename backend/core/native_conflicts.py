"""
native_conflicts - native libraries that cannot share the kernel's process.

WHY
---
2026-11-17, two boots died at 41% ("Fatal Python error: Aborted"): the
SpeechBrain speech-recognition model's SentencePiece tokenizer was loaded with
coremltools already in the process, and protobuf's mutex aborted it
(SIGABRT). Reproduced on its own (coremltools 9.0, sentencepiece 0.2.1):

* coremltools imported, then a SentencePiece model loaded -> the process aborts;
* a SentencePiece model loaded, then coremltools imported -> the process hangs.

TensorFlow (2.21) is the same, both ways -- and it is imported by nobody in
JARVIS: ``torch._dynamo`` (reached from ``torchvision.ops``) asks the import
system where TensorFlow's submodules are, which imports TensorFlow itself
whenever it is installed. torch, transformers, speechbrain, onnxruntime, grpc,
protobuf and the Google Cloud clients were tried and share the process fine.

No import order makes them share a process. An abort or a hang cannot be
caught or reported by the code that caused it; a refusal can.

WHAT
----
:data:`CONFLICTS` names the pairs. Before a loader brings one side in it calls
:func:`refuse` (``NativeLibraryConflict`` when the other side is present);
after it has, :func:`loaded`. What counts as present: a library's module
imported (``sys.modules``), or a resource :func:`loaded` recorded -- a
SentencePiece MODEL, since importing the ``sentencepiece`` module alone is
harmless. One table, asked from both sides.

Python 3.9+. Stdlib only.
"""
from __future__ import annotations

import sys
import threading
from typing import FrozenSet, List, Set

#: A SentencePiece tokenizer model loaded (every SpeechBrain speech
#: recognition model carries one).
SENTENCEPIECE_MODEL = "sentencepiece model"
COREMLTOOLS = "coremltools"
TENSORFLOW = "tensorflow"

#: Pairs that cannot share a process (see the module's notes).
CONFLICTS: FrozenSet[FrozenSet[str]] = frozenset({
    frozenset({COREMLTOOLS, SENTENCEPIECE_MODEL}),
    frozenset({TENSORFLOW, SENTENCEPIECE_MODEL}),
})

#: What is present without a module of that name: recorded by :func:`loaded`.
_RECORDED_ONLY = frozenset({SENTENCEPIECE_MODEL})

_lock = threading.Lock()
_loaded: Set[str] = set()


class NativeLibraryConflict(RuntimeError):
    """*what* was not loaded: a native library already in this process would
    bring the whole process down (an abort or a hang, not an exception)."""


def _real_module(module: object) -> bool:
    """A module loaded from a file -- not an empty namespace package: a folder
    of that name with no code (2026-11-17: TensorFlow uninstalled left two
    folders of test bytecode caches, and ``import tensorflow`` "succeeded"
    with nothing behind it)."""
    if module is None:
        return False
    if getattr(module, "__file__", None):
        return True
    origin = getattr(getattr(module, "__spec__", None), "origin", None)
    return origin not in (None, "namespace")


def present(name: str) -> bool:
    if name in _RECORDED_ONLY:
        with _lock:
            return name in _loaded
    with _lock:
        if name in _loaded:
            return True
    return _real_module(sys.modules.get(name))


def conflicting(name: str) -> List[str]:
    """What is present now that *name* cannot share the process with."""
    others = {other for pair in CONFLICTS if name in pair for other in pair if other != name}
    return sorted(o for o in others if present(o))


def refuse(name: str, what: str) -> None:
    """Raise :class:`NativeLibraryConflict` when bringing *name* in (to load
    *what*) would meet something it cannot share the process with."""
    held = conflicting(name)
    if held:
        raise NativeLibraryConflict(
            f"{what} was not loaded: it needs {name}, which cannot share this process with "
            f"{', '.join(held)} (it would abort or hang the process)")


def loaded(name: str) -> None:
    """*name* is now in this process (a loader brought it in)."""
    with _lock:
        _loaded.add(name)


def reset_for_tests() -> None:
    with _lock:
        _loaded.clear()


__all__ = ["COREMLTOOLS", "CONFLICTS", "TENSORFLOW", "NativeLibraryConflict", "SENTENCEPIECE_MODEL", "conflicting", "loaded",
           "present", "refuse", "reset_for_tests"]
