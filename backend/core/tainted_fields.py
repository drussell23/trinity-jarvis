"""Fields on the screen that show a typed secret -- and nothing of the secret.

A secret's VALUE lives in the turn's vault (``secret_vault``) and is wiped
when the turn ends: it is never kept. But the field it was typed into keeps
showing it after the turn is over -- "type my code here", then "what's on my
screen?" is two turns, and the second must not send the digits away in
pixels. So where such fields are is kept HERE, apart from any value:

* each :class:`TaintedField` is a locator only -- the worker's pin for the
  field (``ax_pin``), its app's pid and window -- with when it was tainted
  and last seen;
* the pictures cleared to leave while any field is tainted are kept by
  digest (``frame_digest``): never a pixel, never a value.

A field stays tainted until there is EVIDENCE it no longer shows the secret:
the worker says it is gone (its window closed, the page went away) or it is
empty now. Every capture that finds it still there renews it. Time alone
never releases a field that can be found -- an expiry that let a picture of
visible digits leave would be the leak this exists to stop. Only a taint
with no locator (the field could not be kept when the secret was typed) ends
by time, ``vision_loop.capture_mask.unlocated_ttl_s``: until then every
picture is withheld, so the bound is on blindness, not on safety.

Process-wide (one backend process types and captures), thread-safe.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

#: How many cleared pictures are remembered (the vision loop keeps a few frames).
MAX_CLEARED = 512


@dataclass(frozen=True)
class TaintedField:
    key: str                          # the pin, or "unlocated:<n>" when none could be kept
    pin: Optional[str]
    pid: Optional[int]
    window_id: Optional[int]
    since: float                      # monotonic
    seen: float                       # monotonic: last found still there

    @property
    def located(self) -> bool:
        return bool(self.pin)


_lock = threading.Lock()
_fields: Dict[str, TaintedField] = {}
_cleared: "OrderedDict[str, None]" = OrderedDict()
_unlocated = 0


def unlocated_ttl_s() -> float:
    """``vision_loop.capture_mask.unlocated_ttl_s`` from the policy. Raises when missing."""
    from backend.core import policy_file

    # The policy file parsed once per change (policy_file), never per call.
    section = policy_file.section("vision_loop")
    value = (section.get("capture_mask") or {}).get("unlocated_ttl_s")
    if value is None or float(value) <= 0:
        raise ValueError("vision_loop.capture_mask.unlocated_ttl_s is not in the policy")
    return float(value)


def taint(pin: Optional[str], pid: Optional[int], window_id: Optional[int]) -> TaintedField:
    """A field now shows a secret. *pin* "" or None: it could not be kept, so
    no picture can be masked for it -- every one is withheld while it lasts."""
    global _unlocated
    now = time.monotonic()
    with _lock:
        if pin:
            key = str(pin)
        else:
            _unlocated += 1
            key = f"unlocated:{_unlocated}"
        field = TaintedField(key, str(pin) if pin else None, pid, window_id, now, now)
        _fields[key] = field
        return field


def active() -> Tuple[TaintedField, ...]:
    """The fields still tainted (an unlocated one past its time is dropped)."""
    now = time.monotonic()
    with _lock:
        held = list(_fields.values())
    if any(not f.located for f in held):
        try:
            ttl = unlocated_ttl_s()
        except (OSError, ValueError):
            ttl = None                         # unreadable policy: never expire (withhold), never guess
        if ttl is not None:
            with _lock:
                for f in held:
                    if not f.located and now - f.since > ttl:
                        _fields.pop(f.key, None)
                held = list(_fields.values())
    return tuple(held)


def observed(field: TaintedField, reading: Mapping[str, Any]) -> bool:
    """A capture read *field* (``cursor_free.pinned``): released when it is
    gone or empty (True: released), renewed when it is still there."""
    if reading.get("gone") or (reading.get("ok") and reading.get("empty")):
        release(field.key)
        return True
    if reading.get("ok"):
        with _lock:
            if field.key in _fields:
                _fields[field.key] = TaintedField(field.key, field.pin, field.pid, field.window_id, field.since,
                                                  time.monotonic())
    return False


def release(key: str) -> None:
    with _lock:
        _fields.pop(key, None)


def clear_frame(digest: str) -> None:
    """A picture may leave (masked for every tainted field when it was taken, or taken with none)."""
    with _lock:
        _cleared[digest] = None
        _cleared.move_to_end(digest)
        while len(_cleared) > MAX_CLEARED:
            _cleared.popitem(last=False)


def frame_cleared(digest: str) -> bool:
    with _lock:
        return digest in _cleared


def reset_for_tests() -> None:
    global _unlocated
    with _lock:
        _fields.clear()
        _cleared.clear()
        _unlocated = 0


__all__ = ["MAX_CLEARED", "TaintedField", "active", "clear_frame", "frame_cleared", "observed", "release",
           "reset_for_tests", "taint", "unlocated_ttl_s"]
