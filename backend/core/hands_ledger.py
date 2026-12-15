"""
hands_ledger - what the hands did in an app, as structure only, for a reader in another process.

The Senses -> O+V design (2026-11-28, section 4 "Hands" and safeguard 1):
the kernel's hands act (``app_hands``); O+V's hands sense reads, in its own
process. There is no channel between them: the kernel keeps this ledger and
the sense is woken by the file changing. A dead or absent O+V costs the
kernel one small write per operation, off the event loop.

What was kept before was ``CUExecutionSensor``'s journal: the user's goal
text and a contact's name, written by an in-process call into O+V, read
once when O+V booted and never again, and proposed outside ``senses.mode``.

One record per operation the hands closed (:func:`entry_of`), and NOTHING of
what was said, typed, read or named. A record is built ONLY from values of
closed vocabularies and from shapes that cannot hold a sentence -- there is
no parameter a caller could pass words through:

* ``action_kind`` -- one of the hands' own operations (``app_hands._ACTING``);
* ``outcome`` -- :data:`OUTCOMES`: the causal ledger's outcomes, and
  ``unverified`` for an operation done whose effect was not seen;
* ``ax_role`` -- the control's Accessibility role, as the system's constant
  (``AXButton``): an identifier, or none;
* ``app_bundle_id`` -- the app's bundle identifier (reverse-DNS), or none;
* ``display_scope`` -- :data:`SCOPES`: JARVIS's own display, or the user's;
* ``settle_ms`` -- how long its effect took to show; ``menu_trapped`` -- it
  opened a menu instead; ``editable_focus`` -- a field one can write into
  had the cursor when it closed;
* ``session`` -- the run of JARVIS (``run_id.RUN``), ``at``, and ``judged_in``
  -- the code that carried the operation out (``path in function``, as the
  turn trace names a stage's opener): where a fix would go.
* ``turn`` -- the spoken turn the operation was done for, as the event spine
  names it (``v-N``, ``turn_spine.stamp``), or none: what joins this record to
  the turn's trace and to every other sense's record of it. A record kept
  before turns were named has no ``turn`` and still reads.

A value outside its vocabulary or shape is kept as none: never as given.

The file is the runtime's own ledger shape (``bounded_ledger.BoundedLedger``:
written whole and atomically, owner-only 0600 and synced, one writer, bounded
by the policy's ``hands_ledger``). Not declared, or malformed: nothing is
kept, said once.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from backend.core.bounded_ledger import BoundedLedger

logger = logging.getLogger(__name__)

SCHEMA = "hands_steps.1"
SECTION = "hands_ledger"
NAME = "causal_ledger.json"

#: An operation done whose effect was not seen in the window.
UNVERIFIED = "unverified"
GHOST, USER = "ghost", "user"
SCOPES = (GHOST, USER)

#: An Accessibility role as the system names one: ``AX`` and an identifier.
_ROLE = re.compile(r"AX[A-Za-z0-9]{1,48}\Z")
#: A bundle identifier: dotted labels of letters, digits and hyphens.
_BUNDLE = re.compile(r"[a-z0-9-]{1,63}(\.[a-z0-9_-]{1,63}){1,7}\Z")
#: ``path in function`` (``turn_trace.opened_in``): a repository file and a Python name.
from backend.core.turn_trace import PLACE as _PLACE  # noqa: E402 -- one shape for every record that names code
from backend.core import turn_spine  # noqa: E402 -- the spoken turn an operation was done for

_SAID: Set[str] = set()
_PENDING: Set["asyncio.Future[Any]"] = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _SAID:
        _SAID.add(key)
        logger.warning(message, *args)


def outcomes() -> Tuple[str, ...]:
    """Every outcome a record may carry: the causal ledger's, and :data:`UNVERIFIED`."""
    from backend.vision.causal_ledger import UNDONE
    return ("done", UNVERIFIED, "failed", "refused", UNDONE)


def actions() -> Tuple[str, ...]:
    """Every operation a record may carry: the hands' own (``app_hands._ACTING``)."""
    from backend.core import app_hands
    return tuple(app_hands._ACTING)


def bounds() -> Optional[Dict[str, Any]]:
    """``hands_ledger``, validated: ``{"max_records", "max_age_s"}``; None
    when it does not hold (nothing is kept, said once)."""
    try:
        from backend.core import policy_file
        return BoundedLedger.bounds_of(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001
        _say_once("bounds", "[HandsLedger] %s does not hold (%s): no operation is kept", SECTION, exc)
        return None


def ledger_path() -> Path:
    """The user's own state (StateDirs ``data``), in a folder of its own."""
    return _sd.get().data_dir / "hands" / NAME


_LEDGER = BoundedLedger(SCHEMA, lambda: ledger_path(), bounds)


def _shaped(value: Any, shape: "re.Pattern[str]") -> Optional[str]:
    return value if isinstance(value, str) and shape.match(value) else None


def _bundle(pid: Any) -> Optional[str]:
    """The bundle identifier of the app running as *pid*, or None (unknown,
    not an app, or not an identifier). Asks LaunchServices: BLOCKS."""
    try:
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            return None
        from backend.ghost_hands.running_apps import bundle_of
        return _shaped(bundle_of(pid), _BUNDLE)
    except Exception:  # noqa: BLE001 -- unknown: kept as none
        return None


def entry_of(*, action: Any, outcome: Any, verified: Any = None, role: Any = None, pid: Any = None,
             ghost: Any = False, settle_ms: Any = None, menu_trapped: Any = False,
             editable_focus: Any = False, judged_in: Any = None, at: Optional[float] = None,
             turn: Any = turn_spine.AMBIENT) -> Optional[Dict[str, Any]]:
    """One closed operation as the ledger keeps it: structure only (module
    docstring). None when *action* or *outcome* is not of its vocabulary --
    nothing is kept of an operation that cannot be named. *turn*: the spoken
    turn's ``v-N`` the operation was done for (default: the one running in
    this context; None when it ran for no turn). Resolves *pid* to its
    bundle identifier: BLOCKS (call it off the loop)."""
    from backend.core.run_id import RUN
    if action not in actions() or outcome not in outcomes():
        return None
    if outcome == "done" and verified is False:
        outcome = UNVERIFIED
    waited: Optional[float] = None
    if not isinstance(settle_ms, bool) and isinstance(settle_ms, (int, float)) and 0 <= settle_ms < float("inf"):
        waited = round(float(settle_ms), 1)
    return {
        "at": time.time() if at is None else float(at),
        "session": RUN,
        "action_kind": action,
        "outcome": outcome,
        "ax_role": _shaped(role, _ROLE),
        "app_bundle_id": _bundle(pid),
        "display_scope": GHOST if ghost is True else USER,
        "settle_ms": waited,
        "menu_trapped": menu_trapped is True,
        "editable_focus": editable_focus is True,
        "judged_in": _shaped(judged_in, _PLACE),
        "turn": turn_spine.stamp(turn),
    }


def keep_now(**step: Any) -> bool:
    """Keep one closed operation (:func:`entry_of`'s arguments). BLOCKS (the
    file is written): call it off the loop, or use :func:`keep_soon`. NEVER raises."""
    try:
        return _LEDGER.keep(entry_of(**step))               # none (not of the vocabulary): not kept
    except Exception:  # noqa: BLE001
        logger.debug("[HandsLedger] an operation was not kept", exc_info=True)
        return False


def keep_soon(**step: Any) -> Optional["asyncio.Future[Any]"]:
    """Keep one closed operation from the event loop without waiting for it:
    written on a worker thread, stamped with the time it closed. The write is
    held until done (never dropped half-told by a cancelled caller). None
    when there is no running loop (nothing is kept). The turn it was done
    for is taken here, in the caller's context: the worker thread has none.
    NEVER raises."""
    try:
        step.setdefault("at", time.time())
        step.setdefault("turn", turn_spine.stamp())
        pending = asyncio.get_running_loop().run_in_executor(None, lambda: keep_now(**step))
    except Exception:  # noqa: BLE001 -- no loop, or the loop is closing
        return None
    _PENDING.add(pending)
    pending.add_done_callback(_PENDING.discard)
    return pending


async def settled() -> None:
    """Wait for every write begun by :func:`keep_soon` (a shutdown, a test)."""
    while _PENDING:
        await asyncio.gather(*list(_PENDING), return_exceptions=True)


def records(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """The kept operations inside the policy's bounds, oldest first. Read
    again whenever the file changed (a reader in another process sees each
    new record: ``bounded_ledger``)."""
    return _LEDGER.records(now)


def fields() -> Tuple[str, ...]:
    """The names a record carries -- all of them (the privacy tests pin this).
    A record kept before turns were named has every one but ``turn``."""
    return ("at", "session", "action_kind", "outcome", "ax_role", "app_bundle_id", "display_scope",
            "settle_ms", "menu_trapped", "editable_focus", "judged_in", "turn")


def structural(record: Any) -> bool:
    """Is *record* one this module could have written: exactly its fields,
    each of its vocabulary or shape? A reader counts nothing else."""
    if not isinstance(record, Mapping) or set(record) not in (set(fields()), set(fields()) - {"turn"}):
        return False
    return (record.get("turn") is None or turn_spine.stamp(record["turn"]) == record["turn"]) and (
            record["action_kind"] in actions() and record["outcome"] in outcomes()
            and record["display_scope"] in SCOPES
            and all(record[name] is None or _shaped(record[name], shape) is not None
                    for name, shape in (("ax_role", _ROLE), ("app_bundle_id", _BUNDLE), ("judged_in", _PLACE)))
            and all(isinstance(record[name], bool) for name in ("menu_trapped", "editable_focus"))
            and isinstance(record["session"], str) and re.fullmatch(r"[0-9a-f]{1,64}", record["session"]) is not None
            and (record["settle_ms"] is None
                 or (not isinstance(record["settle_ms"], bool) and isinstance(record["settle_ms"], (int, float)))))


def reset_for_tests() -> None:
    _LEDGER.reset()
    _SAID.clear()


__all__ = ["GHOST", "NAME", "SCHEMA", "SCOPES", "SECTION", "UNVERIFIED", "USER", "actions", "bounds", "entry_of",
           "fields", "keep_now", "keep_soon", "ledger_path", "outcomes", "records", "reset_for_tests", "settled",
           "structural"]
