"""
module_identity - one module object under both of its import names.

``backend/`` is importable two ways: as the ``backend`` package and, with
``backend/`` itself on sys.path, top-level (``neural_mesh.x`` next to
``backend.neural_mesh.x``). Python then loads the file twice, and every
module-level singleton exists twice: the kernel's mesh coordinator was a
different object from AGI OS's, and an environment-variable guard meant to
paper over it returned the second, never-initialized one ("Coordinator not
initialized"). A module calls :func:`unify` with its ``__name__`` first
thing, and whichever name loads it, the other name resolves to the same
object.
"""
from __future__ import annotations

import importlib
import sys
from typing import Any

_PREFIX = "backend."


def unify(name: str) -> None:
    """Register the module loaded as *name* under its other import name too."""
    module = sys.modules.get(name)
    if module is None or name == "__main__":
        return                                   # a script run directly has no second name
    other = name[len(_PREFIX):] if name.startswith(_PREFIX) else _PREFIX + name
    sys.modules.setdefault(other, module)
    # A loaded parent package also exposes it as an attribute, so the
    # `import a.b.c` form resolves it too. That form reaches the module
    # THROUGH its parent, and a name answered from sys.modules never loads
    # the parent itself: `import voice.speaker_verification_service as sv`
    # raised "cannot import name 'voice'" when only `backend.voice` had been
    # loaded. So an unloaded parent package is loaded here (they are lazy).
    parent, _, child = other.rpartition(".")
    if parent and parent not in sys.modules:
        try:
            importlib.import_module(parent)
        except Exception:  # noqa: BLE001 -- the alias still serves `from a.b.c import x`
            return
    if parent in sys.modules and not hasattr(sys.modules[parent], child):
        setattr(sys.modules[parent], child, sys.modules[other])


def moved(old_name: str, new_name: str) -> Any:
    """Make *old_name* -- a module that has moved -- the module *new_name*:
    the same object under both names (and under both forms of each, with or
    without ``backend.``), so an old import, a ``monkeypatch`` of the old
    path and an ``isinstance`` against its classes all reach the code that
    runs. Called from the stub left at the old path::

        moved(__name__, "backend.core.redaction.egress_redactor")

    A re-export would be a second module: a test patching it would patch
    nothing that runs."""
    module = importlib.import_module(new_name)
    sys.modules[old_name] = module
    parent, _, child = old_name.rpartition(".")
    if parent in sys.modules:
        setattr(sys.modules[parent], child, module)
    unify(old_name)                              # and the old name's other form
    return module


__all__ = ["moved", "unify"]
