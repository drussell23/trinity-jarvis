"""`say -v ?` — asked once per process, bounded, never on the loop twice.

TWO SUBSYSTEMS WERE ASKING THE SAME IMMUTABLE QUESTION
------------------------------------------------------
`realtime_voice_communicator._discover_voices` and
`trinity_voice_coordinator._detect_best_voice` each ran
`subprocess.run(['say', '-v', '?'])` — with 15s and 5s timeouts
respectively — from their constructors. StallSampler caught BOTH on the
wedged main loop; after the screen-context fixes landed they were the only
two frames left.

The installed voice list does not change during a process's life. Two
subsystems shelling out for the same static answer is duplicated work whose
cost is paid in event-loop latency, so the answer is fetched once and shared.

WHY A RAW STRING AND NOT A PARSED MODEL
----------------------------------------
The two callers want different things from it: one builds a catalogue keyed
by name, the other picks a single best voice. Parsing here would force both
into a shape neither asked for and would put this module in the business of
deciding what a "voice" is. It caches the bytes `say` produced; meaning stays
with the caller.

FAILURE IS A DISTINCT ANSWER FROM "NO VOICES"
----------------------------------------------
`None` means the query could not be answered — timed out, refused by the
breaker, or `say` is absent (a Linux node). An empty string would say "this
machine has no voices", which is a different claim and one that would make a
caller fall back to a wrong default rather than to its own.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Optional

logger = logging.getLogger("Jarvis.SystemVoices")

SYSTEM_VOICES_SCHEMA_VERSION: str = "system_voices.1"

__all__ = [
    "SYSTEM_VOICES_SCHEMA_VERSION",
    "catalog_known",
    "reset_for_tests",
    "retry_in_s",
    "voice_catalog_raw",
]

#: Policy ``voice_catalog``; what holds where the policy cannot be read.
SECTION = "voice_catalog"
_FALLBACK = {"timeout_s": 3.0, "retry_first_s": 2.0, "retry_backoff": 2.0, "retry_max_s": 60.0}

#: A time limit outside this is a typing mistake, not a setting.
_TIMEOUT_BOUNDS = (0.5, 60.0)

_lock = threading.Lock()
#: Held for a whole lookup: callers that arrive during one wait for its answer (one lookup, not one each).
_asking = threading.Lock()
_cached: Optional[str] = None
_attempted = False
#: Lookups in a row that went unanswered, when the last was, and whether
#: that answer is final (no `say` on this machine).
_failures = 0
_failed_at = 0.0
_final = False


def _now() -> float:
    import time
    return time.monotonic()


def _say_present() -> bool:
    import shutil
    return shutil.which("say") is not None


def _policy() -> dict:
    """``voice_catalog``: each key a positive number, else its fallback."""
    try:
        from backend.core import policy_file
        found = policy_file.section(SECTION)
    except Exception:  # noqa: BLE001 -- no policy: the lookup still runs, bounded
        found = {}
    out = dict(_FALLBACK)
    for key in out:
        value = found.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            out[key] = float(value)
    return out


def _timeout_s() -> float:
    """How long `say -v ?` may take: ``JARVIS_VOICE_CATALOG_TIMEOUT_S``,
    else the policy's ``voice_catalog.timeout_s``.

    `say -v ?` reads a local catalogue and returns in milliseconds; a long
    budget does not make a slow machine succeed, it makes a wedged one
    expensive. A lookup that runs out of it is asked again later
    (:func:`retry_in_s`), not kept as the answer.
    """
    declared = _policy()["timeout_s"]
    try:
        said = float((os.environ.get("JARVIS_VOICE_CATALOG_TIMEOUT_S") or "").strip() or declared)
    except ValueError:
        said = declared
    return max(_TIMEOUT_BOUNDS[0], min(_TIMEOUT_BOUNDS[1], said))


def catalog_known() -> bool:
    """Has the voice list been read? False while a lookup is still owed (it
    timed out) or cannot be made: "this voice is not installed" may be said,
    and remembered, only of a list that was read."""
    with _lock:
        return _cached is not None


def retry_in_s() -> float:
    """Seconds until an unanswered lookup is made again (0 when none is
    owed): ``retry_first_s``, times ``retry_backoff`` for each lookup in a
    row that went unanswered, at most ``retry_max_s``."""
    with _lock:
        failures, final, known = _failures, _final, _cached is not None
    if known or final or failures == 0:
        return 0.0
    found = _policy()
    return min(found["retry_max_s"], found["retry_first_s"] * found["retry_backoff"] ** (failures - 1))


def _owed(force: bool) -> bool:
    """Is a lookup to be made now?"""
    with _lock:
        if force or not _attempted:
            return True
        if _cached is not None or _final:
            return False
        failed_at = _failed_at
    return _now() - failed_at >= retry_in_s()


def _ask() -> Optional[str]:
    """`say -v ?` once, bounded: its output, else None."""
    try:
        from backend.core.bounded_subprocess import run_bounded
        completed = run_bounded(["say", "-v", "?"], timeout=_timeout_s(), text=True)
        if completed is not None and completed.returncode == 0:
            return completed.stdout or ""
        logger.debug("[SystemVoices] `say -v ?` unanswered (timeout, breaker, or it failed)")
    except Exception as exc:  # noqa: BLE001
        logger.debug("[SystemVoices] catalog query failed: %s", exc, exc_info=True)
    return None


def voice_catalog_raw(force: bool = False) -> Optional[str]:
    """The raw stdout of ``say -v ?``, cached per process. NEVER raises.

    Returns None when the query could not be answered. On a machine without
    `say` that is final. A lookup that timed out is NOT the answer: it is
    made again once :func:`retry_in_s` has passed (until 2026-12-27 it was
    kept for the life of the process -- a busy boot cost the session its
    voice). A list that was read is never asked for again. ``force=True``
    re-asks now (tests, and an operator who just installed a voice).
    """
    with _asking:
        if _owed(force):
            present = _say_present()
            _keep(_ask() if present else None, present)
    with _lock:
        return _cached


def _keep(result: Optional[str], present: bool) -> None:
    """Record one lookup's outcome: the list, or one more that went unanswered."""
    global _cached, _attempted, _failures, _failed_at, _final  # noqa: PLW0603
    with _lock:
        _attempted = True
        if result is not None:
            _cached, _failures = result, 0
        else:
            _failures, _failed_at, _final = _failures + 1, _now(), not present


def reset_for_tests() -> None:
    """Test-only."""
    global _cached, _attempted, _failures, _failed_at, _final  # noqa: PLW0603
    with _lock:
        _cached = None
        _attempted = False
        _failures, _failed_at, _final = 0, 0.0, False
