"""import_ledger -- what each module's import cost this process: time AND memory.

``python -X importtime`` says how long a module took. It does not say what it
weighs, and on a 16 GB Mac the weight is the question. This times the same
call (``importlib._bootstrap._find_and_load``: asked only for a module not
loaded yet) and reads the process's physical footprint on both sides of it.

A row: ``module``, ``under`` (the import that asked for it), ``ms``/``mb`` with
everything it pulled in, ``self_ms``/``self_mb`` without. The footprint is the
PROCESS's: when another thread worked meanwhile some of a figure may be that
thread's, so a row made while two threads were importing says ``shared``.

Armed for a measured run only (:mod:`measured_run`). NEVER changes what an
import does: the real function runs, its result or its exception is passed on.
"""
from __future__ import annotations

import importlib
import logging
import os
import threading
import time
from typing import Any, Callable, List, Optional

logger = logging.getLogger(__name__)

NAME = "imports"
_MB = 1024.0 * 1024.0


def footprint_reader() -> Callable[[], Optional[float]]:
    """A reader of this process's footprint in MB; of None where this OS has no backend."""
    from backend.core.sovereign_observer import platform_backend

    backend, _ = platform_backend.load()
    if backend is None:
        return lambda: None

    def read() -> Optional[float]:
        used = backend.usage(os.getpid())
        return used.footprint / _MB if used is not None else None
    return read


class _Load:
    """One import in progress: its name, and what the imports inside it cost."""

    __slots__ = ("name", "inner_ms", "inner_mb")

    def __init__(self, name: str) -> None:
        self.name, self.inner_ms, self.inner_mb = name, 0.0, 0.0


class ImportLedger:
    def __init__(self, put: Callable[[dict], None], real: Callable[..., Any], *, over_ms: float, over_mb: float,
                 footprint: Optional[Callable[[], Optional[float]]] = None) -> None:
        self._put, self._real, self._over_ms, self._over_mb = put, real, over_ms, over_mb
        self._size = footprint or footprint_reader()
        self._mine = threading.local()
        self._importing = 0                          # threads inside an import (an estimate: no lock is taken)

    def __call__(self, name: str, import_: Any) -> Any:
        stack: List[_Load] = self._mine.__dict__.setdefault("stack", [])
        self._importing += not stack
        load, began, size = _Load(name), time.perf_counter(), self._size()
        stack.append(load)
        try:
            return self._real(name, import_)
        finally:
            shared = self._importing > 1
            stack.pop()
            self._importing -= not stack
            self._settle(load, stack, (time.perf_counter() - began) * 1000.0, size, shared)

    def _settle(self, load: _Load, stack: List[_Load], ms: float, before: Optional[float], shared: bool) -> None:
        try:
            after = self._size()
            mb = after - before if after is not None and before is not None else None
            if stack:
                stack[-1].inner_ms += ms
                stack[-1].inner_mb += mb or 0.0
            if ms >= self._over_ms or (mb or 0.0) >= self._over_mb:
                self._put({"kind": "import", "module": load.name, "under": stack[-1].name if stack else "",
                           "ms": round(ms, 2), "self_ms": round(ms - load.inner_ms, 2),
                           "mb": None if mb is None else round(mb, 2),
                           "self_mb": None if mb is None else round(mb - load.inner_mb, 2), "shared": shared})
        except Exception:  # noqa: BLE001 -- a measurement never fails an import
            pass


def install() -> str:
    """Arm it when this process is measured; what was done, in words. NEVER raises."""
    from backend.core import measured_run

    try:
        if measured_run.folder() is None:
            return "off (not a measured run)"
        bootstrap = importlib._bootstrap             # type: ignore[attr-defined]
        if isinstance(bootstrap._find_and_load, ImportLedger):
            return "already armed"
        over = measured_run.positive(measured_run.section("imports"), "record_over_ms", "record_over_mb")
        rows = measured_run.queue(NAME)
        assert rows is not None
        bootstrap._find_and_load = ImportLedger(rows.put, bootstrap._find_and_load,
                                                over_ms=over["record_over_ms"], over_mb=over["record_over_mb"])
        return f"armed -> {rows.path}"
    except Exception as exc:  # noqa: BLE001 -- the boot goes on unmeasured, and says so
        return f"NOT armed: {type(exc).__name__}: {exc}"
