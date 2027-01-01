"""What the engine may land without a person: documents, tests and JARVIS's own code (operator, 2026-12-31).

At rest nothing the engine writes lands unseen (``autonomy_defaults.resting_floor``).
``landing_promotion.by_itself`` names the exception, asked at two places:

* **the gate** (``risk_tier_floor``): the resting floor becomes "shown, then
  applied" for an operation whose every file qualifies;
* **the landing** (``main_promoter``): the change git holds is asked again, so
  a file nobody declared is not carried along.

Every file must be one of ``documents``, ``tests`` or ``code`` (what a test
run is made of, a conftest or a helper, is never "code"), hold none of
``guard_words`` anywhere in its path, lie in no protected zone and declare no
dependency; none of them may have stopped JARVIS from starting too often in a
row (``boot_repair.gave_up``); and the risk engine must not want a person for
the change as a whole: the engine's own body and too many files at once stay a
person's.

``startup`` names the files JARVIS starts with that the engine may change
(operator, 2026-12-31): only while a start on them is watched, put back and
started again (:func:`startup_open`), and only at a restart, where that watch
is (``main_promoter``). Any other file of the kernel stays closed.

A rung a person asked for on the dial is theirs and is not eased. A
policy that does not hold eases nothing.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Tuple

logger = logging.getLogger("Ouroboros.SelfLanding")

#: The resting floor this may ease, and what it becomes.
_AT_REST, _EASED = "approval_required", "notify_apply"


@dataclass(frozen=True)
class Rule:
    documents: Tuple[str, ...]
    tests: Tuple[str, ...]
    code: Tuple[str, ...]
    guard_words: Tuple[str, ...]
    startup: Tuple[str, ...]


def _words(found: Any) -> Tuple[str, ...]:
    if not isinstance(found, list) or not found or not all(isinstance(w, str) and w.strip() for w in found):
        raise ValueError("a list of words")
    return tuple(word.strip().lower() for word in found)


def rule() -> Optional[Rule]:
    """``landing_promotion.by_itself``, or None when it does not hold: everything waits for a person."""
    from backend.core import policy_file
    try:
        raw = policy_file.section("landing_promotion")["by_itself"]
        return Rule(*(_words(raw[key]) for key in ("documents", "tests", "code", "guard_words")),
                    startup=_words(raw["startup"]) if raw["startup"] != [] else ())
    except Exception as exc:  # noqa: BLE001 -- fail closed
        logger.warning("[SelfLanding] landing_promotion.by_itself does not hold (%s: %s): a person approves everything",
                       type(exc).__name__, exc)
        return None


def _matches(name: str, patterns: Iterable[str]) -> bool:
    from backend.core.ouroboros.governance import protected_zones as zones
    return any(zones._glob(pattern).match(name.casefold()) for pattern in patterns)


def _ordinary(name: str, found: Rule) -> bool:
    """Whether the file *name*, alone, is one the engine may land by itself."""
    from backend.core.ouroboros.governance import protected_zones as zones
    from backend.core.ouroboros.governance.dependency_file_gate import is_dependency_manifest
    folded = name.casefold()
    if folded.startswith("/") or ".." in folded.split("/") or any(word in folded for word in found.guard_words):
        return False
    if zones.zone_of_name(name) is not None or is_dependency_manifest(name):
        return False
    return _matches(name, found.documents + found.tests) or (
        bool(zones.is_production_code([name])) and _matches(name, found.code))


def startup_files(paths: Iterable[Any]) -> Tuple[str, ...]:
    """Which of *paths* are the files JARVIS starts with that the policy lets
    the engine change: exactly as named there, never another spelling."""
    found = rule()
    return tuple(str(p) for p in paths if found and str(p) in found.startup)


def startup_open(paths: Iterable[Any]) -> bool:
    """Whether the engine may change *paths* (at least one), every one a file
    JARVIS starts with that the policy names, or a test: a start on them that
    breaks is put back and started again. NEVER raises; not known is no."""
    try:
        from backend.core import restart_landings
        names = [str(p) for p in paths]
        named, found = set(startup_files(names)), rule()
        if not names or not all(n in named or found and _matches(n, found.tests) and _ordinary(n, found) for n in names):
            return False
        net = restart_landings.policy()
        return bool(net and net["apply_at_restart"] and net["start_again_when_put_back"])
    except Exception as exc:  # noqa: BLE001 -- fail closed
        logger.warning("[SelfLanding] the files JARVIS starts with stay closed (%s: %s)", type(exc).__name__, exc)
        return False


def _engine_wants_a_person(names: Tuple[str, ...]) -> bool:
    """The risk engine's word on the change as a whole (the kernel, the engine's own body, how many files)."""
    from backend.core.ouroboros.governance.risk_engine import ChangeType, OperationProfile, RiskEngine, RiskTier
    tier = RiskEngine().classify(OperationProfile(
        files_affected=[Path(name) for name in names], change_type=ChangeType.MODIFY, blast_radius=1,
        crosses_repo_boundary=False, touches_security_surface=False, touches_supervisor=False,
        test_scope_confidence=1.0)).tier
    return tier.value >= RiskTier.APPROVAL_REQUIRED.value


def needs_a_person(paths: Iterable[Any]) -> Tuple[str, ...]:
    """Which of *paths* the engine may not land by itself (all of them when
    that cannot be told, or when it is the change as a whole)."""
    from backend.core.ouroboros.governance import boot_repair
    names = tuple(str(p).replace("\\", "/") for p in paths)
    found = rule()
    if found is None or boot_repair.gave_up(names):
        return names
    held = tuple(name for name in names if not _ordinary(name, found))
    return held or (names if names and _engine_wants_a_person(names) else ())


def changes_code(paths: Iterable[Any]) -> bool:
    """Whether any of *paths* is production code: neither a test nor a document."""
    from backend.core.ouroboros.governance import protected_zones as zones
    found = rule()
    documents = found.documents if found else ()
    return any(not _matches(name, documents) for name in zones.is_production_code([str(p) for p in paths]))


def lands_by_itself(paths: Iterable[Any]) -> bool:
    """Whether the engine may land a change of *paths* (at least one) without a person. NEVER raises."""
    try:
        names = [str(p) for p in paths or () if str(p).strip()]
        return bool(names) and not needs_a_person(names)
    except Exception as exc:  # noqa: BLE001 -- fail closed
        logger.warning("[SelfLanding] not known (%s: %s): a person approves", type(exc).__name__, exc)
        return False


def _asked_for_by_a_person() -> bool:
    from backend.core.ouroboros.governance import proactive_mode
    return bool(proactive_mode.get_controller().voters())


def eased(floor: str, paths: Optional[Iterable[Any]]) -> str:
    """The resting *floor* for an operation over *paths*. NEVER raises; what is not known is not eased."""
    try:
        if floor != _AT_REST or not paths or not lands_by_itself(paths) or _asked_for_by_a_person():
            return floor
        return _EASED
    except Exception as exc:  # noqa: BLE001 -- fail closed
        logger.warning("[SelfLanding] the floor is not eased (%s: %s)", type(exc).__name__, exc)
        return floor
