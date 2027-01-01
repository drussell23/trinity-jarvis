"""
ov_work_state - whether O+V is doing heavy work now, said by O+V for the kernel that admits its memory.

The kernel starts O+V beside itself under a grant from the memory authority
(``core.ov_sibling``). An idle O+V watching its senses' ledgers needs little;
an operation in planning, generation or verification needs much more, and
only for as long as it runs. The two are different processes with no
channel between them, so O+V says which it is in ONE small file, and the
kernel -- woken by the file changing (``file_watch``), never on a timer --
holds a second grant, the work burst, exactly while O+V says it works.

O+V side (:func:`install`): every operation's phase changes through one
seam (``op_context.register_phase_transition_observer``). An operation is
WORKING while its phase is one ``ov_sibling.burst.phases`` names; an
operation waiting for a person (``APPROVE``), finished or failed is not. The
file is written only when O+V goes from no working operation to some, or
back -- not at every phase -- off the event loop, private (0600), replaced
atomically.

The file holds ``working`` (bool), ``ops`` (how many operations work now)
and ``at`` (when it was written). Nothing else: no goal, no file name, no
word. A reader that started its O+V after ``at`` ignores it (a record left
by an earlier run is no evidence about this one).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Optional, Set

logger = logging.getLogger(__name__)

NAME = "work.json"


def state_path() -> Path:
    """The user's own state (StateDirs ``data``), beside the sibling's footprint."""
    return _sd.get().data_dir / "ov_sibling" / NAME


def working_phases() -> Optional[FrozenSet[str]]:
    """``ov_sibling.burst.phases``: the phase names an operation works in;
    None when the policy does not hold (nothing is said)."""
    try:
        from backend.core import policy_file
        phases = policy_file.section("ov_sibling")["burst"]["phases"]
        if not isinstance(phases, list) or not phases or not all(isinstance(p, str) and p for p in phases):
            raise ValueError("burst.phases is a list of phase names")
        return frozenset(p.strip().upper() for p in phases)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[OvWorkState] ov_sibling.burst.phases does not hold (%s): no work state is said", exc)
        return None


def _whole(value: Any, low: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """What O+V last said (``working``, ``ops``, ``at``, ``request_epoch``),
    or None (nothing said, unreadable, not of the shape). Blocking."""
    import json
    try:
        found = json.loads(Path(path if path is not None else state_path()).read_text())
        working, ops, at = found.get("working"), found.get("ops"), found.get("at")
        epoch = found.get("request_epoch")
        if not isinstance(working, bool) or not _whole(ops) or not _number(at) or not _whole(epoch):
            return None
        return {"working": working, "ops": ops, "at": float(at), "request_epoch": epoch}
    except Exception:  # noqa: BLE001
        return None


# -- how long O+V needs to end ----------------------------------------------------------------------------
#
# O+V composes its own teardown budget from the work its teardown is configured to do. The kernel must not
# import the engine to ask, so O+V says it here once it is up, and the kernel's deadline rests on it
# (``core.ov_stop``). ``pid`` is O+V itself, not the tether the kernel holds.

TEARDOWN_NAME = "teardown.json"


def teardown_path() -> Path:
    """Beside the work state (StateDirs ``data``)."""
    return state_path().parent / TEARDOWN_NAME


def publish_teardown(budget_s: float, *, path: Optional[Path] = None) -> bool:
    """O+V says how long its own teardown may take. Blocking. True when written. NEVER raises."""
    try:
        import os
        from backend.core.kernel_runtime_identity import write_private_json
        if not _number(budget_s) or not 0 < budget_s < float("inf"):
            raise ValueError(f"not a teardown budget: {budget_s!r}")
        write_private_json(path if path is not None else teardown_path(),
                           {"budget_s": float(budget_s), "pid": os.getpid(), "at": time.time()})
        return True
    except Exception:  # noqa: BLE001 -- the kernel then uses the policy's own value
        logger.debug("[OvWorkState] teardown budget not published", exc_info=True)
        return False


def read_teardown(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """What O+V last published, or None (nothing, unreadable, not of the shape). Blocking."""
    import json
    try:
        found = json.loads(Path(path if path is not None else teardown_path()).read_text())
        budget, pid, at = found.get("budget_s"), found.get("pid"), found.get("at")
        if not _number(budget) or not 0 < budget < float("inf") or not _whole(pid, 1) or not _number(at):
            return None
        return {"budget_s": float(budget), "pid": pid, "at": float(at)}
    except Exception:  # noqa: BLE001
        return None


# -- the kernel's answer: the burst grant ---------------------------------------------------------------
#
# What the kernel did with O+V's request, the other way across the same
# boundary: O+V's operations wait for it before their heavy work
# (``governance.burst_gate``). One private record, replaced whole, written by
# the kernel each time the burst changes:
#
# * ``for_request_epoch`` -- the request it answers (``request_epoch`` above):
#   an answer to an earlier request is never taken for an answer to this one;
# * ``state`` -- ``granted`` | ``refused`` | ``none`` (nothing held: no work, or
#   the policy does not hold);
# * ``granted_mb`` -- how much (0 unless granted);
# * ``reason`` -- the authority's word when refused, said as it was said;
# * ``kernel_pid`` -- whose answer: O+V believes only its own kernel's;
# * ``emitted_at`` -- when (wall clock).

GRANT_NAME = "burst_grant.json"
GRANTED, REFUSED, NONE = "granted", "refused", "none"
GRANT_STATES = frozenset({GRANTED, REFUSED, NONE})


def grant_path() -> Path:
    """Beside the work state (StateDirs ``data``): one folder, both directions."""
    return state_path().parent / GRANT_NAME


def write_grant(state: str, *, epoch: int, granted_mb: float = 0.0, reason: str = "",
                path: Optional[Path] = None) -> bool:
    """The kernel's answer (above). Blocking. True when written. NEVER raises."""
    try:
        import os
        from backend.core.kernel_runtime_identity import write_private_json
        if state not in GRANT_STATES:
            raise ValueError(f"not a grant state: {state!r}")
        write_private_json(path if path is not None else grant_path(), {
            "for_request_epoch": int(epoch), "state": state,
            "granted_mb": round(float(granted_mb), 1) if state == GRANTED else 0.0,
            "reason": str(reason or ""), "kernel_pid": os.getpid(), "emitted_at": time.time()})
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[OvWorkState] burst grant not written", exc_info=True)
        return False


def read_grant(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """The kernel's last answer, or None (none written, unreadable, not of
    the shape -- never half read). Blocking."""
    import json
    try:
        found = json.loads(Path(path if path is not None else grant_path()).read_text())
        fields = {k: found.get(k) for k in ("for_request_epoch", "state", "granted_mb", "reason",
                                             "kernel_pid", "emitted_at")}
        if not _whole(fields["for_request_epoch"]) or fields["state"] not in GRANT_STATES \
                or not _number(fields["granted_mb"]) or fields["granted_mb"] < 0 \
                or not isinstance(fields["reason"], str) or not _whole(fields["kernel_pid"], 1) \
                or not _number(fields["emitted_at"]):
            return None
        return fields
    except Exception:  # noqa: BLE001
        return None


LIFECYCLE_NAME = "ov_lifecycle.json"
#: The kernel's own O+V, as its sibling manager last said: the states of
#: ``core.ov_sibling`` (``starting``, ``adopted``, ``deferred``, ``yielded``,
#: ``not_started``). Free text is never trusted as a state.
LIFECYCLE_STATES = frozenset({"starting", "adopted", "deferred", "yielded", "not_started"})
#: The states in which the kernel means to run O+V itself: a cockpit then
#: waits for the kernel's O+V instead of starting a second one beside it.
KERNEL_MEANS_TO_RUN = frozenset({"starting", "adopted", "deferred", "yielded"})


def lifecycle_path() -> Path:
    """Beside the work state and the grant (StateDirs ``data``)."""
    return state_path().parent / LIFECYCLE_NAME


def write_lifecycle(state: str, reason: str = "", *, pid: Optional[int] = None,
                    path: Optional[Path] = None) -> bool:
    """The kernel says what its O+V is now (private, replaced atomically):
    *state*, why, the O+V's pid when one runs, and the kernel's own pid.
    Blocking. True when written. NEVER raises."""
    try:
        import os
        from backend.core.kernel_runtime_identity import write_private_json
        if state not in LIFECYCLE_STATES:
            raise ValueError(f"not a lifecycle state: {state!r}")
        write_private_json(path if path is not None else lifecycle_path(), {
            "state": state, "reason": str(reason or ""),
            "ov_pid": int(pid) if _whole(pid, 1) else None,
            "kernel_pid": os.getpid(), "emitted_at": time.time()})
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[OvWorkState] lifecycle not written", exc_info=True)
        return False


def read_lifecycle(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """What the kernel last said of its O+V, or None (nothing written,
    unreadable, or not of the shape -- never half read). Says nothing about
    whether that kernel still runs: :func:`kernel_lifecycle` does. Blocking."""
    import json
    try:
        found = json.loads(Path(path if path is not None else lifecycle_path()).read_text())
        fields = {k: found.get(k) for k in ("state", "reason", "ov_pid", "kernel_pid", "emitted_at")}
        if fields["state"] not in LIFECYCLE_STATES or not isinstance(fields["reason"], str) \
                or not _whole(fields["kernel_pid"], 1) or not _number(fields["emitted_at"]) \
                or not (fields["ov_pid"] is None or _whole(fields["ov_pid"], 1)):
            return None
        return fields
    except Exception:  # noqa: BLE001
        return None


def kernel_lifecycle(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """:func:`read_lifecycle`, only when it was said by the kernel that runs
    NOW (``kernel_runtime_identity.read_live``: the same pid, started when it
    was recorded, this boot) and said after that kernel started. None when no
    kernel runs, the record is another kernel's, or that cannot be told: a
    cockpit then decides as if no kernel had spoken. Blocking. NEVER raises."""
    try:
        from backend.core import kernel_runtime_identity as kri
        said = read_lifecycle(path)
        if said is None:
            return None
        live = kri.read_live()
        if live is None or int(live.pid) != int(said["kernel_pid"]) \
                or float(said["emitted_at"]) < float(live.started):
            return None
        return said
    except Exception:  # noqa: BLE001
        return None


class WorkState:
    """The operations working now, said when that goes between none and some.

    Each time it goes from none to some, the request is a NEW one: its
    ``request_epoch`` grows (from this process's start, in nanoseconds, so
    a later O+V's requests are never older than an earlier one's), and a
    grant is believed only for the epoch it names."""

    def __init__(self, phases: FrozenSet[str], *, path: Optional[Path] = None) -> None:
        self._phases = phases
        self._path = path
        self._working: Set[str] = set()                   # in a working phase and not held for a person
        self._in_phase: Set[str] = set()
        self._held: Set[str] = set()
        self._lock = threading.Lock()
        self._epoch = time.time_ns()

    @property
    def request_epoch(self) -> int:
        """The request now standing (the last time work went from none to some)."""
        with self._lock:
            return self._epoch

    def working(self) -> int:
        with self._lock:
            return len(self._working)

    def _write(self, count: int, epoch: int) -> None:
        try:
            from backend.core.kernel_runtime_identity import write_private_json
            write_private_json(self._path if self._path is not None else state_path(),
                               {"working": count > 0, "ops": count, "at": time.time(), "request_epoch": epoch})
        except Exception:  # noqa: BLE001 -- the kernel then keeps the grant it has; never a fault in O+V
            logger.debug("[OvWorkState] work state not written", exc_info=True)

    def _say(self, count: int, epoch: int) -> None:
        """Write *count* off the event loop when one runs here, else now."""
        _off_the_loop(self._write, count, epoch)

    def start(self) -> None:
        """Say that nothing works yet: a fresh O+V's first word."""
        self._say(0, self.request_epoch)

    def observe(self, op_id: str, phase: str) -> None:
        """``op_context``'s phase observer: *op_id* entered *phase*. NEVER raises."""
        def step() -> None:
            if str(phase).upper() in self._phases:
                self._in_phase.add(op_id)
            else:
                self._in_phase.discard(op_id)
                self._held.discard(op_id)                 # a hold ends with the phase it was in
        self._recount(step, "phase")

    def hold(self, op_id: str, held: bool) -> None:
        """``op_context``'s hold observer: *op_id* waits for a person (it does
        not work, whatever its phase) or stops waiting. NEVER raises."""
        def step() -> None:
            (self._held.add if held else self._held.discard)(op_id)
        self._recount(step, "hold")

    def _recount(self, step: Callable[[], None], what: str) -> None:
        """Apply *step*, then say the work state if it went between none and some."""
        try:
            with self._lock:
                before = len(self._working)
                step()
                self._working = self._in_phase - self._held
                now = len(self._working)
                if before == 0 and now > 0:
                    self._epoch += 1                      # a new request: an older answer is not its answer
                epoch = self._epoch
            if (before == 0) != (now == 0):
                self._say(now, epoch)
        except Exception:  # noqa: BLE001
            logger.debug("[OvWorkState] %s not observed", what, exc_info=True)


_INSTALLED: Optional[WorkState] = None


def _off_the_loop(write: Callable[..., Any], *args: Any) -> None:
    """Call *write* on a worker when an event loop runs here, else now."""
    try:
        asyncio.get_running_loop().run_in_executor(None, write, *args)
    except RuntimeError:
        write(*args)


def install(*, teardown_s: Optional[float] = None) -> Optional[WorkState]:
    """In O+V's process: observe every operation's phase and say the work
    state (module docstring), and how long its teardown may take
    (*teardown_s*, :func:`publish_teardown`). Once per process; None when the
    policy does not hold. NEVER raises."""
    global _INSTALLED
    if teardown_s is not None:
        _off_the_loop(publish_teardown, teardown_s)
    if _INSTALLED is not None:
        return _INSTALLED
    try:
        phases = working_phases()
        if phases is None:
            return None
        from backend.core.ouroboros.governance.op_context import (
            register_hold_observer, register_phase_transition_observer)
        state = WorkState(phases)
        state.start()
        register_phase_transition_observer(state.observe)
        register_hold_observer(state.hold)
        _INSTALLED = state
        logger.info("[OvWorkState] saying when operations work (%s)", ", ".join(sorted(phases)))
        return state
    except Exception:  # noqa: BLE001
        logger.debug("[OvWorkState] not installed", exc_info=True)
        return None


def reset_for_tests() -> None:
    global _INSTALLED
    if _INSTALLED is not None:
        try:
            from backend.core.ouroboros.governance.op_context import (
                unregister_hold_observer, unregister_phase_transition_observer)
            unregister_phase_transition_observer(_INSTALLED.observe)
            unregister_hold_observer(_INSTALLED.hold)
        except Exception:  # noqa: BLE001
            pass
    _INSTALLED = None


def installed() -> Optional[WorkState]:
    """This process's work state, when it says one."""
    return _INSTALLED


__all__ = ["GRANTED", "GRANT_NAME", "GRANT_STATES", "NAME", "NONE", "REFUSED", "WorkState", "grant_path",
           "install", "installed", "read", "read_grant", "reset_for_tests", "state_path", "working_phases",
           "write_grant"]
