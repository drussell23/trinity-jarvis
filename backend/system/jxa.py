"""
jxa - one way to ask a Mac app something through JavaScript for Automation.

WHY
---
Each JXA caller built its script by pasting the user's words into a string
literal (Contacts: ``name: {_contains: "<name>"}`` with hand-escaped quotes)
and spawned ``osascript`` on the event loop thread. A quote or newline the
escaping missed changed the script; the spawn stalled the loop.

WHAT
----
:func:`run_jxa` runs a script whose entry point is ``function run(argv)``:
every value from outside reaches it as an ARGUMENT, never as script text, so
nothing a person says can change what the script does. The process is spawned
off the loop and bounded (``bounded_subprocess.run_bounded_async``: its
process group is reaped on timeout, a binary that keeps hanging is refused).
The script returns ``JSON.stringify(...)``; the parsed value comes back.

macOS asks the user once, per app, whether JARVIS may control it (Automation;
Contacts and Calendars have their own privacy switches). A refusal is
reported as :data:`NOT_ALLOWED` with the app's name, so a caller can say what
to switch on instead of "it failed".
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)

OK = "ok"
NOT_ALLOWED = "not_allowed"          # the user has not let JARVIS control the app
FAILED = "failed"                    # the script ran and reported an error
NO_ANSWER = "no_answer"              # timed out, could not start, or refused by the breaker

#: osascript's error numbers for "not authorised to send Apple events"
#: (errAEEventNotPermitted) and "privacy access denied" (as JXA reports them).
_DENIED_CODES = ("-1743", "-10004")


def budget_s() -> float:
    """How long one JXA call may take (``JARVIS_JXA_TIMEOUT_S``): the first
    call to an app launches it, so this is a ceiling, not an expectation."""
    try:
        return max(1.0, float(os.environ.get("JARVIS_JXA_TIMEOUT_S", "") or 20.0))
    except ValueError:
        return 20.0


@dataclass(frozen=True)
class JxaResult:
    status: str
    value: Any = None
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status == OK


def _classify_failure(stderr: str) -> str:
    return NOT_ALLOWED if any(code in stderr for code in _DENIED_CODES) else FAILED


async def run_jxa(script: str, *args: Any, timeout: Optional[float] = None,
                  key: Optional[str] = None) -> JxaResult:
    """Run *script* (``function run(argv) {... return JSON.stringify(x)}``)
    with *args* as ``argv`` (each passed as text). NEVER raises."""
    from backend.core.bounded_subprocess import run_bounded_async

    argv: Sequence[str] = [str(a) for a in args]
    proc = await run_bounded_async(
        ["osascript", "-l", "JavaScript", "-e", script, *argv],
        timeout=timeout if timeout is not None else budget_s(), text=True, key=key)
    if proc is None:
        return JxaResult(NO_ANSWER, error="no answer in time")
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        return JxaResult(_classify_failure(err), error=err[-400:])
    raw = (proc.stdout or "").strip()
    if not raw:
        return JxaResult(OK, None)
    try:
        return JxaResult(OK, json.loads(raw))
    except ValueError:
        return JxaResult(FAILED, error=f"not JSON: {raw[:120]}")


__all__ = ["FAILED", "JxaResult", "NOT_ALLOWED", "NO_ANSWER", "OK", "budget_s", "run_jxa"]
