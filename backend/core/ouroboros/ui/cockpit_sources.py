"""Where the cockpit view model's non-event facts come from: one source each
(cockpit spec §10-§11, slice 2).

* **Mode** (fix 1): the proactive-mode ladder's effective rung -- the one
  ``shift+tab`` cycles. Not ``operation_mode``, not the render mode, not
  the truth header: those are other things, or copies.
* **Spend** (fix 2): the CostGovernor. ``session_total_cumulative_usd()``
  sums only the ops still open, because ``finish()`` removes an op's entry;
  read alone it falls back to $0.00 the moment an op ends, which is how two
  surfaces came to show $0.00 and $0.25 at once. :class:`SpendTally` keeps
  what each finished op spent, from the governor's own finalize summaries,
  and adds the open ops' running totals, so the total only ever grows.

Every reader here NEVER raises: a fact it cannot read is left as None, and
the view model keeps the value it had.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from backend.core.ouroboros.ui.cockpit_view_model import HintPriority, Spend

logger = logging.getLogger(__name__)


_PRIORITY_KEYS = ("left", "right", "left_alerts", "right_alerts")
_said_priority: set = set()


def _names(value: Any) -> Tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"not a list of state names: {value!r}")
    return tuple(str(name).strip() for name in value if str(name).strip())


def _say_once(message: str) -> None:
    if message not in _said_priority:
        _said_priority.add(message)
        logger.warning("[cockpit_sources] %s", message)


def hint_priority() -> Optional[HintPriority]:
    """``cockpit.hint_priority`` from the policy file. A name no hint state
    has is said once (it is ignored where the line is drawn). None when the
    file or the section cannot be read: the view model keeps what it had,
    and with nothing it ranks states in the hint rules' own order."""
    from backend.core import policy_file
    from backend.core.ouroboros.ui.cockpit_hints import LEFT_RULES, RIGHT_RULES
    try:
        raw = policy_file.section("cockpit").get("hint_priority") or {}
        found = HintPriority(**{key: _names(raw.get(key, [])) for key in _PRIORITY_KEYS})
    except Exception as exc:  # noqa: BLE001
        _say_once(f"cockpit.hint_priority not read ({exc}); hint states keep their own order")
        return None
    for key, rules in zip(_PRIORITY_KEYS, (LEFT_RULES, RIGHT_RULES, LEFT_RULES, RIGHT_RULES)):
        unknown = [name for name in getattr(found, key) if name not in rules]
        if unknown:
            _say_once(f"cockpit.hint_priority.{key} names no hint state: {unknown}")
    return found


def agent_tree_min_ops() -> Optional[int]:
    """``cockpit.agent_tree_min_ops``: how many running ops show the agent
    tree. None (said once) when it cannot be read or is not a whole number of
    at least 1: the tree then shows only for an op with parallel workers."""
    from backend.core import policy_file
    try:
        raw = policy_file.section("cockpit").get("agent_tree_min_ops")
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
            raise ValueError(f"not a whole number of at least 1: {raw!r}")
        return raw
    except Exception as exc:  # noqa: BLE001
        _say_once(f"cockpit.agent_tree_min_ops not read ({exc}); the tree shows only for parallel workers")
        return None


def current_mode() -> Optional[str]:
    """The effective rung's name, or None if it cannot be read."""
    try:
        from backend.core.ouroboros.governance import proactive_mode
        return str(proactive_mode.get_controller().effective().name)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[cockpit_sources] mode not read: %s", exc)
        return None


def resting_mode() -> Optional[str]:
    """The rung the ladder rests at when no one has asked for another."""
    try:
        from backend.core.ouroboros.governance import proactive_mode
        return str(proactive_mode.position(None).name)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[cockpit_sources] resting mode not read: %s", exc)
        return None


def _usd(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if number > 0 else 0.0


class SpendTally:
    """Spend per op, finished ops included, from one CostGovernor."""

    def __init__(self, governor: Any) -> None:
        self._governor = governor
        self._finished: Dict[str, float] = {}
        self._lock = threading.Lock()
        self._unsubscribe: Optional[Callable[[], Any]] = None

    def attach(self) -> bool:
        """Listen for finished ops. True when listening."""
        try:
            from backend.core.ouroboros.governance.cost_governor import register_finalize_observer
            self._unsubscribe = register_finalize_observer(self.on_finished)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug("[cockpit_sources] spend not attached: %s", exc)
            return False

    def detach(self) -> None:
        unsubscribe, self._unsubscribe = self._unsubscribe, None
        if callable(unsubscribe):
            try:
                unsubscribe()
            except Exception:  # noqa: BLE001
                logger.debug("[cockpit_sources] detach failed", exc_info=True)

    def on_finished(self, op_id: str, summary: Mapping[str, Any]) -> None:
        """A finalize observer: *op_id* has finished, spending what its
        summary says. NEVER raises."""
        try:
            spent = _usd(summary.get("cumulative_usd"))
            with self._lock:
                self._finished[str(op_id)] = spent
        except Exception:  # noqa: BLE001
            logger.debug("[cockpit_sources] summary not read", exc_info=True)

    def _open(self) -> Dict[str, float]:
        """Each open op's running total, from the governor's public reads."""
        out: Dict[str, float] = {}
        for op_id in list(self._governor.snapshot_all_phase_breakdowns()):
            summary = self._governor.summary(op_id) or {}
            out[str(op_id)] = _usd(summary.get("cumulative_usd"))
        return out

    def spend(self) -> Optional[Spend]:
        """The spend now, or None if the governor cannot be read. Open ops
        are read first and a finished op's own total wins, so an op that
        finishes between the two reads is counted once."""
        try:
            by_op = self._open()
            with self._lock:
                by_op.update(self._finished)
            return Spend(total_usd=round(sum(by_op.values()), 6), by_op=by_op)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[cockpit_sources] spend not read: %s", exc)
            return None


__all__ = ["SpendTally", "agent_tree_min_ops", "current_mode", "hint_priority", "resting_mode"]
