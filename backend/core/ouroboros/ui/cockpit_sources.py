"""Where the cockpit view model's non-event facts come from: one source each
(cockpit spec §10-§11, slice 2).

* **Mode** (fix 1): the proactive-mode ladder's effective rung -- the one
  ``shift+tab`` cycles. Not ``operation_mode``, not the render mode, not
  the truth header: those are other things, or copies.
* **Spend** (fix 2): the CostGovernor's ``spend_by_op()``. The governor
  once forgot an op when it finished, so a total fell to $0.00 the moment an
  op ended (two surfaces showed $0.00 and $0.25 at once); it now keeps what
  finished ops spent, and every reader -- this cockpit, the predictive
  budget, the soak breaker -- reads the same growing total.

* **Backlog** (§9): ``backlog_store.view`` of the file intake reads -- the
  count ``/backlog`` lists. Read again only when the file changed.

Every reader here NEVER raises: a fact it cannot read is left as None, and
the view model keeps the value it had.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Mapping, Optional, Tuple

from backend.core.ouroboros.ui.cockpit_view_model import HintPriority, Limits, Money, Spend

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


def sense_stages() -> Optional[Dict[str, Tuple[str, ...]]]:
    """Each sense's own stages of a spoken turn, as ``sense_turns.senses``
    declares them (through its reader): what the timeline under a sense's
    line in a turn block is drawn from. A sense that reads a milestone has
    none. None when the section does not hold (its reader says so once):
    the view model keeps what it had."""
    try:
        from backend.core.ouroboros.governance import sense_turns
        found = sense_turns.policy()
        if found is None:
            return None
        return {sense: tuple(declared.stages) for sense, declared in found.senses.items() if declared.stages}
    except Exception as exc:  # noqa: BLE001
        logger.debug("[cockpit_sources] sense stages not read: %s", exc)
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


def session_spent() -> Optional[float]:
    """All this session spent, from its own book (the harness's CostTracker,
    which follows the spend ledger); None when no session runs here."""
    try:
        from backend.core.ouroboros.battle_test.harness import get_active_cost_tracker
        tracker = get_active_cost_tracker()
        return _usd(tracker.total_spent) if tracker is not None else None
    except Exception as exc:  # noqa: BLE001
        logger.debug("[cockpit_sources] session spend not read: %s", exc)
        return None


class SpendTally:
    """The spend: per op from one CostGovernor (which keeps what finished ops
    spent), and in all from the session's book -- calls made for no op (a
    provider check, a greeting) are spending too, and the governor never sees
    them. With no session book, the ops' sum."""

    def __init__(self, governor: Any, session: Any = session_spent) -> None:
        self._governor, self._session = governor, session

    def spend(self) -> Optional[Spend]:
        """The spend now, or None if the governor cannot be read."""
        try:
            by_op = {str(op): _usd(usd) for op, usd in dict(self._governor.spend_by_op()).items()}
            whole = self._session()
            return Spend(total_usd=round(sum(by_op.values()) if whole is None else whole, 6), by_op=by_op)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[cockpit_sources] spend not read: %s", exc)
            return None


def queue_facts() -> Dict[str, Any]:
    """How many jobs wait for the pool to start them, and whether it starts
    any now; nothing known when no pool runs here. NEVER raises."""
    try:
        from backend.core.ouroboros.governance import _governance_state
        pool = _governance_state.get_bound_bg_pool()
        return {} if pool is None else {"waiting": max(0, int(pool.queue_depth())), "paused": bool(pool.is_paused)}
    except Exception as exc:  # noqa: BLE001
        logger.debug("[cockpit_sources] job queue not read: %s", exc)
        return {}


def call_facts() -> Dict[str, Any]:
    """``cockpit.trouble`` and ``cockpit.provider_names``; none (said once)
    when they do not hold: nothing is then called quiet or not answering."""
    from backend.core import policy_file
    try:
        section = policy_file.section("cockpit")
        quiet, failed = section["trouble"]["quiet_s"], section["trouble"]["failed_calls"]
        if isinstance(quiet, bool) or not float(quiet) > 0 or isinstance(failed, bool) or int(failed) != failed or failed < 1:
            raise ValueError("quiet_s above 0, failed_calls a whole number of at least 1")
        names = {str(key): str(value) for key, value in dict(section["provider_names"]).items()}
        return {"limits": Limits(float(quiet), int(failed)), "provider_names": names}
    except Exception as exc:  # noqa: BLE001
        _say_once(f"cockpit.trouble / provider_names not read ({type(exc).__name__}: {exc}); no stall is said")
        return {}


def budget_hints() -> Optional[Dict[str, float]]:
    """``cockpit.budget``; None (said once) when it does not hold: no money state is shown."""
    from backend.core import policy_file
    try:
        raw = policy_file.section("cockpit")["budget"]
        found = {name: float(raw[name]) for name in ("near_fraction", "spent_left_usd", "read_s")}
        if not (0 < found["near_fraction"] < 1 and found["spent_left_usd"] > 0 and found["read_s"] > 0):
            raise ValueError("a fraction between 0 and 1, and amounts above 0")
        return found
    except Exception as exc:  # noqa: BLE001
        _say_once(f"cockpit.budget not read ({type(exc).__name__}: {exc}); no money state is shown")
        return None


def money_facts(reading: Any, rule: Optional[Mapping[str, float]]) -> Dict[str, Any]:
    """The hint line's money facts for a ``spend_view.Reading``: none for what is not so, or not known."""
    if reading is None or rule is None:
        return {}
    from backend.core import spend_view
    facts: Dict[str, Any] = {}
    share, left = reading.engine_limit_usd, reading.engine_left_usd
    facts["today"] = Money(reading.engine_usd, share)
    if left < rule["spent_left_usd"]:
        facts["autonomous_spent_resumes"] = spend_view.clock_time(reading.new_day_at)
    elif share - left >= rule["near_fraction"] * share:
        facts["near_cap"] = Money(share - left, share)
    if reading.used.month_usd > reading.allowed.month_soft_usd:
        facts["month_past_soft"] = Money(reading.used.month_usd, reading.allowed.month_hard_usd)
    return facts


class BudgetFacts:
    """The hint line's money facts now, from one reading of the ledger at a time. BLOCKS."""

    def __init__(self, watch: Any = None) -> None:
        self._watch = watch

    def __call__(self) -> Dict[str, Any]:
        rule = budget_hints()
        if rule is None:
            return {}
        if self._watch is None:
            from backend.core import spend_view
            self._watch = spend_view.Watch(rule["read_s"])
        return money_facts(self._watch(), rule)


class BacklogCount:
    """How many goals wait in the backlog, as ``/backlog`` lists them. The
    file is read again only when it changed (its time and size)."""

    def __init__(self, path: Optional[os.PathLike] = None) -> None:
        self._path, self._seen, self._count = path, None, None

    def pending(self) -> Optional[int]:
        """The count now, or None if it cannot be read. BLOCKS."""
        try:
            from backend.core.ouroboros.governance import backlog_store
            path = self._path if self._path is not None else backlog_store.default_path()
            try:
                found = os.stat(path)
                seen: Tuple[int, ...] = (found.st_mtime_ns, found.st_size)
            except OSError:
                seen = ()                           # no file: an empty backlog
            if seen != self._seen:
                self._count, self._seen = int(backlog_store.view(path)["pending"]), seen
            return self._count
        except Exception as exc:  # noqa: BLE001
            logger.debug("[cockpit_sources] backlog not read: %s", exc)
            return None


__all__ = ["BacklogCount", "BudgetFacts", "SpendTally", "agent_tree_min_ops", "budget_hints", "call_facts", "current_mode",
           "hint_priority", "money_facts", "queue_facts", "resting_mode",
           "session_spent",           "sense_stages"]
