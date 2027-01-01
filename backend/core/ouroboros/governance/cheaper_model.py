"""A step the money does not cover, done by a cheaper model -- where that is allowed.

The paid seam (``metered_claude``) asks here when a spending limit refuses a
call. The order is: a cheaper model, else wait, else ask the owner
(``budget_desk``). What may drop how far is the policy's
(``budget.downgrade``), by the job's effective risk:

* **The highest risk wins**: the operation's own tier and that of every file
  it touches (``risk_engine``), one by one. A protected file, or one whose
  name says it guards something (``guard_words``), counts as needing
  approval. Anything that needs approval, or is not known, never drops.
* **"Safe" is documents and tests** (``safe_files``). The risk engine calls
  every small one-file change safe; code among them drops as normal work does.
* **Only at the start of a step.** The calls of one conversation go to one model.
* **One strike.** A step done by a cheaper model that fails its check ends the
  dropping for that operation (``max_failed_attempts_before_halt``): it goes on
  with its own model, or waits.

Models are named by role (``model_roles``). A policy that does not hold means
nothing drops.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from backend.core.ouroboros.governance.risk_engine import ChangeType, OperationProfile, RiskEngine, RiskTier, tier_name

logger = logging.getLogger("Ouroboros.CheaperModel")

#: The tiers a policy may let drop, and no other.
MAY_DROP = (RiskTier.SAFE_AUTO, RiskTier.NOTIFY_APPLY)
_APPLIED = frozenset({"APPLY", "VERIFY", "VISUAL_VERIFY"})
_KEPT = 256


@dataclass(frozen=True)
class Rule:
    #: Risk tier -> the models it may use, dearest first.
    ladders: Mapping[RiskTier, Tuple[str, ...]]
    safe_files: Tuple[str, ...]
    guard_words: Tuple[str, ...]
    max_failed: int


@dataclass
class _Work:
    """What is known of one operation."""

    risk: RiskTier
    applied: bool = False
    #: Ledger job -> the cheaper model its conversation is held with.
    lowered: Dict[str, str] = field(default_factory=dict)
    unproven: bool = False               # a cheaper model did a step no check has passed yet
    failed: int = 0


_work: Dict[str, _Work] = {}


def _words(found: Any) -> Tuple[str, ...]:
    if not isinstance(found, list) or not found or not all(isinstance(w, str) and w.strip() for w in found):
        raise ValueError("a list of words")
    return tuple(found)


def _parse(roles: Mapping[str, Any], raw: Mapping[str, Any]) -> Rule:
    named = {tier_name(tier): tier for tier in MAY_DROP}
    ladders = {named[name]: tuple(str(roles[role]) for role in _words(ladder)) for name, ladder in raw["allowed"].items()}
    most = raw["max_failed_attempts_before_halt"]
    if isinstance(most, bool) or not isinstance(most, int) or most < 1:
        raise ValueError("max_failed_attempts_before_halt is a count of at least 1")
    if any(len(set(ladder)) != len(ladder) for ladder in ladders.values()):
        raise ValueError("a ladder names a model twice")
    return Rule(ladders, _words(raw["safe_files"]), tuple(w.lower() for w in _words(raw["guard_words"])), most)


def rule() -> Optional[Rule]:
    """``budget.downgrade``, or None when it does not hold: nothing drops."""
    from backend.core import policy_file
    try:
        return _parse(policy_file.section("model_roles"), policy_file.section("budget")["downgrade"])
    except Exception as exc:  # noqa: BLE001 -- fail closed
        logger.warning("[CheaperModel] budget.downgrade does not hold (%s: %s): no model is replaced", type(exc).__name__, exc)
        return None


# -- how risky ---------------------------------------------------------------------------------------------------------


def _risk_of_file(engine: RiskEngine, path: str, found: Rule) -> RiskTier:
    from backend.core.ouroboros.governance import protected_zones, self_landing
    name = PurePosixPath(path.replace("\\", "/"))
    # What JARVIS starts with may be the engine's to land, never a cheaper model's to write.
    if self_landing.startup_files([name.as_posix()]):
        return RiskTier.BLOCKED
    if protected_zones.zone_of_name(path) is not None or any(word in name.name.lower() for word in found.guard_words):
        return RiskTier.APPROVAL_REQUIRED
    tier = engine.classify(OperationProfile(
        files_affected=[Path(path)], change_type=ChangeType.MODIFY, blast_radius=1, crosses_repo_boundary=False,
        touches_security_surface=False, touches_supervisor=False, test_scope_confidence=1.0)).tier
    if tier is RiskTier.SAFE_AUTO and not any(fnmatchcase(name.as_posix(), pattern) for pattern in found.safe_files):
        return RiskTier.NOTIFY_APPLY
    return tier


def effective_risk(own: Any, files: Iterable[Any], found: Rule) -> RiskTier:
    """The highest of the operation's *own* tier and each file's; what is not known counts as needing approval."""
    paths = [str(f) for f in files if str(f)]
    if not paths:
        return RiskTier.APPROVAL_REQUIRED
    try:
        engine = RiskEngine()
        return max([own, *(_risk_of_file(engine, path, found) for path in paths)], key=lambda tier: tier.value)
    except Exception as exc:  # noqa: BLE001 -- fail closed
        logger.warning("[CheaperModel] the risk is not known (%s: %s)", type(exc).__name__, exc)
        return RiskTier.APPROVAL_REQUIRED


# -- one operation -----------------------------------------------------------------------------------------------------


def _op() -> str:
    from backend.core.ouroboros.governance import live_preemption
    return live_preemption.current_op()


def _known(op_id: str, risk: RiskTier) -> _Work:
    work = _work.pop(op_id, None) or _Work(risk)
    _work[op_id] = work                                  # the newest last
    while len(_work) > _KEPT:
        _work.pop(next(iter(_work)))
    return work


def working_on(ctx: Any, touched: Any = "") -> None:
    """The operation under way works on *ctx*, and on the file *touched*. Its
    risk only rises. Outside an operation of the pool: nothing. NEVER raises."""
    op_id, found = _op(), rule()
    if not op_id or found is None:
        return
    files = [*(getattr(ctx, "target_files", None) or ()), touched]
    risk = effective_risk(getattr(ctx, "risk_tier", None), files, found)
    work = _known(op_id, risk)
    work.risk = max(work.risk, risk, key=lambda tier: tier.value)
    work.applied = str(getattr(getattr(ctx, "phase", None), "name", "")) in _APPLIED


def check_failed() -> None:
    """The last step of the operation under way did not pass its check."""
    work = _work.get(_op())
    if work is not None and work.unproven:
        work.unproven, work.failed = False, work.failed + 1


def halted(op_id: str) -> bool:
    """Whether a cheaper model has failed *op_id* as often as the policy allows."""
    work, found = _work.get(op_id), rule()
    return work is not None and found is not None and work.failed >= found.max_failed


def halt(op_id: str, failed: int) -> None:
    """*op_id* comes back after a restart: a cheaper model had failed it *failed* times."""
    if failed > 0:
        _known(op_id, RiskTier.APPROVAL_REQUIRED if op_id not in _work else _work[op_id].risk).failed = failed


def failures(op_id: str) -> int:
    work = _work.get(op_id)
    return work.failed if work is not None else 0


def forget(op_id: str) -> None:
    _work.pop(op_id, None)


# -- one request -------------------------------------------------------------------------------------------------------


def _begins(request: Mapping[str, Any]) -> bool:
    """Whether *request* starts a conversation: no turn of a model's is in it."""
    return not any((m.get("role") if isinstance(m, Mapping) else "") == "assistant" for m in request.get("messages") or ())


def _asked_of(request: Mapping[str, Any], model: str, job: str) -> Dict[str, Any]:
    from backend.core import model_profile
    return model_profile.normalized({**request, "model": model}, job=job)[0]


def same_model(request: Dict[str, Any], job: str) -> Dict[str, Any]:
    """*request*, to the cheaper model its conversation began with if it did."""
    work = _work.get(_op())
    if work is None:
        return request
    if _begins(request):
        work.lowered.pop(job, None)
    model = work.lowered.get(job)
    return _asked_of(request, model, job) if model else request


def instead(request: Dict[str, Any], fault: Any, job: str) -> Optional[Dict[str, Any]]:
    """*request*, refused with *fault*, for the next cheaper model that may do
    it; None when none may, or money was not the reason."""
    op_id = _op()
    work, found = _work.get(op_id), rule()
    if work is None or found is None or getattr(fault, "wanted", None) is None or not _begins(request) or halted(op_id):
        return None
    ladder, model = found.ladders.get(work.risk, ()), str(request.get("model") or "")
    if model not in ladder[:-1]:
        return None
    lower = ladder[ladder.index(model) + 1]
    logger.info("[CheaperModel] op=%s %s: %s instead of %s (%s work; %s)", op_id, job, lower, model, tier_name(work.risk), fault)
    work.lowered[job] = lower
    return _asked_of(request, lower, job)


def used(job: str) -> None:
    """The call of *job* is paid for: when a cheaper model does it, its work is still to be checked."""
    work = _work.get(_op())
    if work is not None and job in work.lowered:
        work.unproven = True


async def wait_if_halted(fault: Any) -> None:
    """A step that may not drop any more, refused: the operation waits, or the
    owner is asked (raises ``budget_desk.WaitForBudget``), wherever it is --
    unless its change is applied already, which its own failure path must undo."""
    from backend.core.ouroboros.governance import budget_desk, preemption
    op_id = _op()
    work = _work.get(op_id)
    if work is not None and halted(op_id) and not work.applied and not preemption.is_shielded(op_id):
        await budget_desk.instead_of_ending(fault)


__all__ = ["MAY_DROP", "Rule", "check_failed", "effective_risk", "failures", "forget", "halt", "halted", "instead", "rule",
           "same_model", "used", "wait_if_halted", "working_on"]
