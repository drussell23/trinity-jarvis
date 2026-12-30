"""teardown -- how long each step of stopping JARVIS may take (policy ``teardown``).

The kernel's stop is a chain of steps, each bounded by a number of seconds
that used to be written where the step is (15 s for the in-process server,
1 s for a thread asked to exit, ...). On 2026-12-27 a stop took 30 s before
it hung: 15 s of it was one such bound being waited out. The bounds on that
measured path are declared in ``brain_selection_policy.yaml`` (``teardown``)
and read here; a step names its key and what it used before, which is what
it gets when the policy cannot be read (a stop is never refused for want of
a number).

``JARVIS_TEARDOWN_<KEY>`` (upper case) overrides a key for one run.
``unattended_reasons`` names the stops nobody is there to hear (:func:`unattended`).
Standard library only. NEVER raises.
"""
from __future__ import annotations

import math
import os
from typing import Any, Optional

SECTION = "teardown"
ENV_PREFIX = "JARVIS_TEARDOWN_"


def _positive(value: Any) -> Optional[float]:
    """*value* as a positive, finite number of seconds, else None (a bool is not a number)."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _declared(key: str) -> Any:
    try:
        from backend.core import policy_file
        return policy_file.section(SECTION).get(key)
    except Exception:  # noqa: BLE001 -- no policy to read: the caller's own bound holds
        return None


def seconds(key: str, fallback: float) -> float:
    """How long the step *key* may take: this run's override, else the
    policy's ``teardown.<key>``, else *fallback* (what the step used before
    the policy named it)."""
    for found in (_positive(os.environ.get(ENV_PREFIX + key.upper())), _positive(_declared(key))):
        if found is not None:
            return found
    return float(fallback)


def unattended(reason: Any) -> bool:
    """Was the stop asked for with nobody there to hear it? The policy's
    ``teardown.unattended_reasons`` names the reasons (a closed terminal:
    SIGHUP); a stop for one of them waits for nothing that is only said or
    shown. A list that cannot be read names nobody: somebody may be listening."""
    try:
        from backend.core import policy_file
        named = policy_file.section(SECTION).get("unattended_reasons")
    except Exception:  # noqa: BLE001 -- no policy to read
        return False
    if not isinstance(named, (list, tuple)):
        return False
    asked = str(reason or "").strip().upper()
    return bool(asked) and any(isinstance(name, str) and name.strip().upper() == asked for name in named)


__all__ = ["ENV_PREFIX", "SECTION", "seconds", "unattended"]
