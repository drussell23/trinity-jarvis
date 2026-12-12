"""The native parts the tests run, made current before any test runs.

WHY
---
Tests of the audio daemon (Swift) and the DSP extension (Rust) used whatever
product happened to be on disk, and skipped when there was none. So:

* a fresh clone or worktree skipped them all -- 30 DSP tests and every
  end-to-end daemon test -- and the run still read green;
* a tree whose product was older than its sources tested the OLD code, and
  passed or failed for reasons that were not in the tree at all.

WHAT
----
A test module that runs a native artifact declares it::

    pytestmark = pytest.mark.native("jarvis-audiod")

Before the first test, :func:`prepare` makes every declared artifact current
through ``backend.core.native_build`` -- the kernel's own builder: the same
fingerprint of the sources, the same lock (one build per checkout, one
compiler per machine), the same log. A test then asks for the product with
:func:`product`, and gets it only when it was built from the sources as they
are; otherwise it is skipped with the builder's own reason ("cargo not
found", ``JARVIS_NATIVE_BUILD=off``, "build failed: exit 1"), and the session
summary names what did not run and why.

``JARVIS_NATIVE_TESTS_REQUIRED=1`` turns those skips into failures, for a run
that must prove the native parts (the same contract as
``JARVIS_PTY_TESTS_REQUIRED``). A test that asks for an artifact it did not
declare fails: it would otherwise run whatever is on disk.
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Optional

import pytest

MARKER = "native"
REQUIRED_ENV = "JARVIS_NATIVE_TESTS_REQUIRED"


class Prepared(NamedTuple):
    product: Optional[Path]   # current for the sources in this tree, or None
    reason: str               # what the builder said
    seconds: float
    known: bool = True        # False: no artifact of that name -- a typo, which fails, never skips


_PREPARED: Dict[str, Prepared] = {}
#: name -> how many tests were skipped because it was not current.
_SKIPPED: Dict[str, int] = {}


def required() -> bool:
    return (os.environ.get(REQUIRED_ENV) or "").strip().lower() in ("1", "true", "yes", "on")


def declared(items: Iterable[Any]) -> List[str]:
    """The artifact names the collected *items* declare, in a stable order."""
    return sorted({str(name) for item in items for mark in item.iter_markers(MARKER) for name in mark.args})


def prepare(items: Iterable[Any], *, ensure: Any = None) -> Dict[str, Prepared]:
    """Make every artifact *items* declare current (*ensure*: the builder's
    ``ensure``, for tests of this module). Builds one at a time, in this
    process, before any test runs -- so no test's timeout covers a compile."""
    from backend.core import native_build

    run = ensure or native_build.ensure
    for name in declared(items):
        if name in _PREPARED:
            continue
        make = native_build.ARTIFACTS.get(name)
        if make is None:
            _PREPARED[name] = Prepared(None, f"no such artifact (known: {', '.join(native_build.ARTIFACTS)})",
                                       0.0, known=False)
            continue
        artifact = make()
        began = time.monotonic()
        result = asyncio.run(run(artifact))
        stale = native_build.stale_reason(artifact)
        built = artifact.product()
        current = built if built is not None and not stale else None
        reason = result.reason if not stale or stale in result.reason else f"{stale}; {result.reason}"
        _PREPARED[name] = Prepared(current, reason, time.monotonic() - began)
    return dict(_PREPARED)


def product(name: str) -> Path:
    """The product of *name*, built from this tree's sources. Skips (or,
    with :data:`REQUIRED_ENV`, fails) when it could not be made current; fails
    when the test never declared it, or declared a name no artifact has."""
    prepared = _PREPARED.get(name)
    if prepared is None:
        pytest.fail(f"this test runs {name} but does not declare it: pytestmark = pytest.mark.native({name!r})")
    if prepared.product is not None:
        return prepared.product
    message = f"{name} is not built from this tree's sources: {prepared.reason}"
    if not prepared.known:
        pytest.fail(f"pytest.mark.native({name!r}): {prepared.reason}")
    if required():
        pytest.fail(f"{message} ({REQUIRED_ENV} is set)")
    _SKIPPED[name] = _SKIPPED.get(name, 0) + 1
    pytest.skip(message)


def summary_lines() -> List[str]:
    """What was prepared, and what did not run for want of it."""
    lines = []
    for name, prepared in sorted(_PREPARED.items()):
        state = "current" if prepared.product is not None else "NOT CURRENT"
        took = f" ({prepared.seconds:.0f}s)" if prepared.seconds >= 1 else ""
        skipped = _SKIPPED.get(name, 0)
        lines.append(f"{name}: {state} -- {prepared.reason}{took}"
                     + (f"; {skipped} test(s) skipped for it (set {REQUIRED_ENV}=1 to fail them)" if skipped else ""))
    return lines


def reset() -> None:
    """Testing seam."""
    _PREPARED.clear()
    _SKIPPED.clear()


__all__ = ["MARKER", "Prepared", "REQUIRED_ENV", "declared", "prepare", "product", "required", "reset",
           "summary_lines"]
