"""No unit test's outcome depends on how loaded this Mac is.

``local_model_admission`` decides whether a local model may run from the
LIVE host: the memory level (``_read_host_pressure``, the canonical
``memory_pressure_gate``), the paging rate and the audio graph's overloads
(``_read_contention``), and an async warm-up that runs ``log show``
(``warm_contention_async``). A unit test of something else -- how
``PrimeProvider`` builds a request, which sampling it forwards -- reached
that admission on its way and was DEFERRED whenever the Mac happened to be
paging: 2026-11-30, ``test_providers::TestPrimeProvider`` and
``test_sibling_sampling_threading`` failed or passed with the machine's
load ("19.3% free ... swapping in at 6.9 MiB/s"), on main and on a branch
alike.

So every test sees a DECLARED host -- calm, in the gate's own vocabulary --
at those three readers, the way ``network_guard`` keeps tests off paid
providers and ``desktop_guard`` off the desktop. The admission logic itself
still runs; only its view of the machine is declared:

* a test that drives the admission with a host of its own patches the
  readers over this one, as ``test_local_model_admission`` does;
* a test ABOUT the readers -- it drives the real sensors underneath them
  (``psutil``, the paging sampler, the audio probe) -- is marked
  ``@pytest.mark.live_host("memory")`` / ``("contention")`` and sees those
  real readers, the other dimension still declared (bare: every reader
  real);
* a whole run opts in with ``JARVIS_LIVE_HOST_TESTS=1``.
"""
from __future__ import annotations

import os
from typing import Any, Dict, FrozenSet, List, Tuple

LIVE_ENV = "JARVIS_LIVE_HOST_TESTS"
MARKER = "live_host"
SOURCE = "hermetic-test-host"
#: The host dimensions a test may ask to read for real.
MEMORY, CONTENTION = "memory", "contention"
DIMENSIONS: FrozenSet[str] = frozenset({MEMORY, CONTENTION})


def live_dimensions(node: Any = None) -> FrozenSet[str]:
    """Which host dimensions this run, or this test, reads for real: every
    one under ``JARVIS_LIVE_HOST_TESTS``; those a ``live_host`` marker names
    (all, for a bare marker); none otherwise. A name the guard does not know
    is refused, loudly: a typo must not silently pin what a test meant to
    read."""
    if (os.environ.get(LIVE_ENV, "") or "").strip().lower() in ("1", "true", "yes", "on"):
        return DIMENSIONS
    marks = list(node.iter_markers(MARKER)) if node is not None else []
    if not marks:
        return frozenset()
    named = {str(a) for m in marks for a in m.args}
    unknown = named - DIMENSIONS
    if unknown:
        raise ValueError(f"live_host names no such host dimension: {sorted(unknown)} "
                         f"(known: {sorted(DIMENSIONS)})")
    return frozenset(named) if named else DIMENSIONS


def calm_reading() -> Tuple[str, float, str]:
    """The memory reading of a host with nothing in use: the gate's own
    level for a fully free machine (``memory_pressure_gate``), so the
    declared host speaks the vocabulary the admission ladder reads."""
    from backend.core.ouroboros.governance.memory_pressure_gate import PressureLevel

    full = 100.0
    return (str(PressureLevel.OK.value), full, SOURCE)


def no_contention() -> Tuple[int, List[str], Dict[str, Any]]:
    """No paging, no audio overload: nothing to escalate."""
    return (0, [], {"source": SOURCE})


async def _no_warmup() -> None:
    """The audio probe's ``log show`` is never run for a declared host."""
    return None


def pin(monkeypatch: Any, live: FrozenSet[str] = frozenset()) -> None:
    """Declare the calm host at the admission's live readers for one test
    (undone when it ends), except the dimensions in *live*."""
    if live >= DIMENSIONS:
        return
    from backend.core.ouroboros.governance import local_model_admission as lma

    if MEMORY not in live:
        reading = calm_reading()
        monkeypatch.setattr(lma, "_read_host_pressure", lambda: reading)
    if CONTENTION not in live:
        monkeypatch.setattr(lma, "_read_contention", no_contention)
        monkeypatch.setattr(lma, "warm_contention_async", _no_warmup)
