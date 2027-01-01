"""cockpit_truth - what the running organism says of itself, for the cockpit's header.

Its health too (``ui.truth_header.HealthSnapshot``): judged here, where the
op counts, lanes and remote host are, never in the cockpit's process.

The organism is the one process that knows: its own switches (the Sentinel's
two flags as IT holds them), who owns its lifetime (JARVIS's kernel, when
``ov_sibling`` started it -- it then ends with the kernel), what happens to a
verified landing (held while the kernel runs from this checkout; how many
wait), and how it treats what JARVIS's senses show (``senses.mode``).

:func:`snapshot` reads all of it -- blocking (the landings' status asks git),
so the bridge reads it OFF the loop, holds the answer, and re-reads when one
of :func:`watched` changes (``core.file_watch``; nothing is polled). The
renderer is ``ui.truth_header``; the vocabulary is its.

Every field is read separately: one that cannot be read is absent, never
guessed, and the header leaves it out. NEVER raises.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from backend.core.ouroboros.ui.truth_header import DIRECT, HELD, JARVIS, STANDALONE, HealthSnapshot

logger = logging.getLogger(__name__)

#: Declared by whoever starts the organism for someone (``ov_sibling``:
#: ``jarvis``), beside the parent it is bound to (``owned_process.PARENT_ENV``).
OWNER_ENV = "JARVIS_OV_OWNER"


def _root() -> Path:
    from backend.core.ouroboros.cli import thin_client
    return thin_client.repo_root()


def _sense_mode() -> str:
    """The mode in force (a declared ``act`` is capped: ``sense_sensor.mode_in_force``)."""
    from backend.core.ouroboros.governance.intake.sensors import sense_sensor
    return sense_sensor.mode()


def _mode_capped() -> str:
    """Why the declared mode is not the one in force; "" when nothing caps it."""
    from backend.core.ouroboros.governance.intake.sensors import sense_sensor
    return sense_sensor.capped()


def _health() -> Dict[str, Any]:
    """Whether it can work, judged here -- the one process whose op counts,
    lanes and remote host these are (``ui.truth_header.HealthSnapshot``).
    Read fresh: this is read because something changed."""
    from backend.core.ouroboros.governance.capability_state import get_default_evaluator
    return HealthSnapshot.from_reading(get_default_evaluator().evaluate(fresh=True)).to_dict()


def _memory() -> Dict[str, Any]:
    """Who works with its burst and who waits for it, and why
    (``governance.burst_gate``); empty when this O+V has no gate."""
    from backend.core.ouroboros.governance import burst_gate
    return burst_gate.snapshot()


def _held_while_dormant() -> Dict[str, Any]:
    """Work held because the organism is dormant (``governance.owner_first``):
    how much, from which sources; empty when nothing is held."""
    from backend.core.ouroboros.governance import owner_first
    return owner_first.held()


def _sentinel_armed(env: Mapping[str, str]) -> bool:
    from backend.core.ouroboros.cli.ov import sentinel_is_armed
    return bool(sentinel_is_armed(env))


def _owner(env: Mapping[str, str]) -> Dict[str, Any]:
    """Bound to a living parent that declared itself JARVIS: JARVIS's. Else
    it stands alone (a declared parent that is gone owns nothing)."""
    from backend.core import owned_process
    from backend.core.process_identity import pid_alive
    try:
        parent = int(str(env.get(owned_process.PARENT_ENV) or "").strip() or 0)
    except ValueError:
        parent = 0
    declared = str(env.get(OWNER_ENV) or "").strip().lower()
    if declared == JARVIS and parent > 0 and pid_alive(parent):
        return {"managed_by": JARVIS, "owner_pid": parent}
    return {"managed_by": STANDALONE}


def _landings(root: Path) -> Dict[str, Any]:
    from backend.core import kernel_checkout
    from backend.core.ouroboros.governance import landing_apply
    from backend.core.ouroboros.governance.accumulation_promotion_gate import gate_enabled
    out: Dict[str, Any] = {}
    try:
        holder = kernel_checkout.running_from(root)
    except Exception:  # noqa: BLE001 -- the kernel's record is unreadable: a landing is held, not risked
        out.update(policy=HELD, why="JARVIS's state cannot be read")
    else:
        if holder is not None:
            out.update(policy=HELD, why="while JARVIS runs")
        elif not gate_enabled():
            out.update(policy=HELD, why="promotion is off")
        else:
            out.update(policy=DIRECT)
    report = landing_apply.status(root)
    if report.ok:
        out["ready"] = len(report.waiting)
    return out


def _quarantine() -> Dict[str, Any]:
    """How many unrollbackable leftovers sit in quarantine (said only when
    the quarantine is on or holds something), and whether there is a storm."""
    from backend.core.ouroboros.governance import boot_recovery_quarantine as quarantine
    held = quarantine.count()
    if not held and not quarantine.quarantine_enabled():
        return {}
    out: Dict[str, Any] = {"quarantined": held}
    if quarantine.storm():
        out["quarantine_storm"] = True
    return out


def _power() -> Dict[str, Any]:
    """Whether JARVIS keeps the Mac awake, from each live process's own
    state file (core.power_leases): the badge of each, by role."""
    from backend.core import power_leases
    states = power_leases.live_states()
    if not states:
        return {}
    return {"power": [{"role": str(s.get("role") or ""), "badge": str(s.get("badge") or "")} for s in states]}


def _sight() -> Dict[str, Any]:
    """Whether JARVIS watches the screen and who is sending pictures, from each live process's
    own state (core.sight_indicator): one state, the same the HUD is told. A state past its
    expiry is reported stale, never as current."""
    from backend.core import sight_indicator
    states = sight_indicator.live_states()
    if not states:
        return {}
    sends = [dict(s, stale=sight_indicator.stale(r)) for r in states for s in r.get("active_sends") or ()
             if isinstance(s, dict)]
    return {"sight": {"watching": any(r.get("watching") is True and not sight_indicator.stale(r) for r in states),
                      "sending": any(s["stale"] is False for s in sends),
                      "active_sends": sends,
                      "stale": any(sight_indicator.stale(r) for r in states),
                      "degraded": sorted({str(r.get("degraded")) for r in states if r.get("degraded")})}}


def _dial() -> Dict[str, Any]:
    """The trust dial as the organism holds it (``proactive_mode.dial_view``):
    the attach line draws THIS, never the client's own reading of the saved
    file, so a ``--session`` request cannot be seen differently there."""
    from backend.core.ouroboros.governance import proactive_mode
    from backend.core.ouroboros.governance.proactive_mode_store import SESSION_PREFIX
    view = proactive_mode.dial_view(SESSION_PREFIX)
    return {"dial": view} if view else {}


def _dial_path() -> Optional[Path]:
    """The saved dial: saved here or by another cockpit, it moves the clamp."""
    from backend.core.ouroboros.governance import proactive_mode_store
    where = proactive_mode_store.get_store().snapshot().get("path")
    return Path(where) if where else None


def snapshot(environ: Optional[Mapping[str, str]] = None, *, root: Optional[Any] = None) -> Dict[str, Any]:
    """What this organism reports of itself (module docstring). Blocking."""
    env = os.environ if environ is None else environ
    out: Dict[str, Any] = {}

    def take(read: Callable[[], Any], put: Callable[[Any], None], what: str) -> None:
        try:
            put(read())
        except Exception:  # noqa: BLE001 -- absent, never guessed
            logger.debug("[CockpitTruth] %s not read", what, exc_info=True)

    take(_health, lambda v: out.__setitem__("health", v), "health")
    take(_memory, lambda v: out.__setitem__("memory", v) if v else None, "memory")
    take(_sense_mode, lambda v: out.__setitem__("mode", str(v)), "senses mode")
    take(_mode_capped, lambda v: out.__setitem__("mode_capped", str(v)) if v else None, "senses mode cap")
    take(lambda: _sentinel_armed(env), lambda v: out.__setitem__("sentinel_armed", v), "sentinel")
    take(_held_while_dormant, lambda v: out.__setitem__("held_while_dormant", v) if v else None, "held work")
    take(lambda: _owner(env), out.update, "owner")
    take(lambda: _landings(Path(root) if root is not None else _root()),
         lambda v: out.__setitem__("landings", v), "landings")
    take(_quarantine, out.update, "quarantine")
    take(_power, out.update, "power")
    take(_sight, out.update, "sight")
    take(_dial, out.update, "trust dial")
    return out


def _sight_dir() -> Optional[Path]:
    """Where each live process says what sight is doing: its file is named by its
    pid, so the folder changes whenever any is written (core.sight_indicator)."""
    from backend.core import sight_indicator
    return sight_indicator.states_dir()


def watched(*, root: Optional[Any] = None) -> List[Path]:
    """The files whose change may change :func:`snapshot`: the policy (the
    senses' mode), the held landings' ledger, the kernel's own record."""
    found: List[Path] = []

    def add(read: Callable[[], Optional[Path]]) -> None:
        try:
            path = read()
            if path is not None:
                found.append(Path(path))
        except Exception:  # noqa: BLE001
            logger.debug("[CockpitTruth] a watched path is unknown", exc_info=True)

    def policy() -> Optional[Path]:
        from backend.core import policy_file
        return policy_file.location()

    def ledger() -> Path:
        from backend.core.ouroboros.governance import ready_landings
        return ready_landings.ledger_path(Path(root) if root is not None else _root())

    def quarantine() -> Path:
        from backend.core.ouroboros.governance import boot_recovery_quarantine
        return boot_recovery_quarantine.quarantine_dir().resolve()

    def kernel() -> Path:
        from backend.core import supervisor_singleton
        return Path(supervisor_singleton.SUPERVISOR_STATE_FILE)

    def power() -> List[Path]:
        from backend.core import power_leases
        where = power_leases.states_dir()
        return [] if where is None else [where / f"{role}.json" for role in ("kernel", "ov")]

    def liquidity() -> Path:
        # A lane running dry (or funded again) changes the health.
        from backend.core.ouroboros.governance import provider_liquidity_ledger
        return provider_liquidity_ledger.ledger_path()

    for read in (policy, ledger, kernel, quarantine, liquidity, _dial_path, _sight_dir):
        add(read)
    try:
        found.extend(power())
    except Exception:  # noqa: BLE001
        logger.debug("[CockpitTruth] the power state files are unknown", exc_info=True)
    return found


__all__ = ["OWNER_ENV", "snapshot", "watched"]
