"""owner_first - the owner's work first: who that is, how much runs beside it, what waits while dormant.

Three questions were each answered in several places, and the places disagreed
(live session 2026-12-03):

* WHO ASKED. The pool ranked an op by ``intent_envelope.is_sovereign``; the
  spend ledger billed it by ``spend_pools.asked_by_a_person``, and only from
  the moment its GENERATE began. An operator's own goal therefore made its
  earlier paid calls as the engine's unattended work -- which waits while the
  user is served -- and was preempted "for the user" it was. :func:`is_owner_direct`
  is the ONE answer; the pool, the ledger's job name, the preemption shield,
  the burst gate's rank and the dormancy seam all ask it. (Item 6a replaces
  its body with the signed principal; no caller changes.)

* HOW MANY LANES. The lane count followed the local serving mesh; with no
  local model that was one lane, whatever the cloud lanes and memory could
  carry. :func:`autonomous_lanes` is the ONE count: a serving mesh's own
  slots when there is one, else the least of the policy's ceiling, what the
  allowed providers take at once, and what memory was granted
  (``burst_gate.lane_capacity``: the burst gate's own figure, not a second one).
  Beside those lanes the pool keeps ``owner_express_slots`` lanes that run
  only the owner's work, so a goal never waits for a lane.

* WHAT RUNS WHILE DORMANT. A dormant Sentinel "finds no work of its own and
  runs what a person files", but every source checked nothing and kept
  filing. :func:`hold_if_dormant` is the ONE seam (called by the intake
  router): work that is not the owner's is HELD -- kept, counted, shown --
  and handed back when the dormancy ends (:func:`release_held`).

Every bound is ``ov_scheduling`` in the policy file. A policy that does not
hold: lanes stay as configured, no express lane, and a dormant organism still
holds (counted only -- it fails closed).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Set

logger = logging.getLogger("Ouroboros.OwnerFirst")

SECTION = "ov_scheduling"
#: What the intake router answers for work held while dormant.
HELD_STATUS = "held_dormant"

_said: Set[str] = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _said:
        _said.add(key)
        logger.warning(message, *args)


def _whole(value: Any, least: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError(f"{SECTION}.{name} is a whole number of at least {least}")
    return value


def policy() -> Optional[Dict[str, Any]]:
    """``ov_scheduling``, checked whole. None when it does not hold (said once)."""
    try:
        from backend.core import policy_file
        found = policy_file.section(SECTION)
        lanes, dormancy = found["lanes"], found["dormancy"]
        takes = lanes["provider_concurrency"]
        if not isinstance(takes, Mapping) or not takes:
            raise ValueError(f"{SECTION}.lanes.provider_concurrency names each provider's calls at once")
        if not isinstance(dormancy["hold"], bool):
            raise ValueError(f"{SECTION}.dormancy.hold is true or false")
        return {
            "max_autonomous": _whole(lanes["max_autonomous"], 1, "lanes.max_autonomous"),
            "provider_concurrency": {str(name).strip().lower(): _whole(n, 1, f"lanes.provider_concurrency.{name}")
                                     for name, n in takes.items()},
            "owner_express_slots": _whole(found["owner_express_slots"], 0, "owner_express_slots"),
            "dormancy_hold": dormancy["hold"],
            "held_max": _whole(dormancy["held_max"], 1, "dormancy.held_max"),
        }
    except Exception as exc:  # noqa: BLE001
        _say_once("policy", "[OwnerFirst] %s does not hold (%s): lanes stay as configured, no express lane, "
                            "a dormant organism holds without keeping", SECTION, exc)
        return None


# -- who asked ---------------------------------------------------------------------------------------


def is_owner_direct(source: Any, evidence: Any = None) -> bool:
    """THE predicate: did the owner ask for this work, directly? A source the
    policy says a person speaks through (``spend_pools.asked_by_a_person``),
    a human-origin source, or a goal an operator sanctioned
    (``intent_envelope.is_sovereign``). NEVER raises."""
    name = str(source or "")
    try:
        from backend.core import spend_pools
        if spend_pools.asked_by_a_person(name):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        from backend.core.ouroboros.governance.intake.intent_envelope import is_sovereign
        return bool(is_sovereign(name, evidence if isinstance(evidence, Mapping) else None))
    except Exception:  # noqa: BLE001
        return False


def _evidence_of(ctx: Any) -> Any:
    try:
        raw = getattr(ctx, "intake_evidence_json", "") or ""
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


def ctx_is_owner_direct(ctx: Any) -> bool:
    """:func:`is_owner_direct` for an OperationContext. NEVER raises."""
    return is_owner_direct(getattr(ctx, "signal_source", ""), _evidence_of(ctx))


def envelope_is_owner_direct(envelope: Any) -> bool:
    """:func:`is_owner_direct` for an intake envelope -- by its source, or, for
    an op resumed from a checkpoint, by the source it first came from (its
    lineage). NEVER raises."""
    evidence = getattr(envelope, "evidence", None)
    if is_owner_direct(getattr(envelope, "source", ""), evidence):
        return True
    try:
        origin = str(((evidence or {}).get("trace_lineage") or {}).get("origin_source") or "").strip()
    except Exception:  # noqa: BLE001
        origin = ""
    return bool(origin) and is_owner_direct(origin, evidence)


# -- how many lanes ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class LanePlan:
    """How many lanes run work that can wait, whether hardware fixed it, and why."""

    lanes: int
    locked: bool
    basis: str


def _providers_take(found: Dict[str, Any]) -> Optional[int]:
    """Calls the allowed paid providers take at once; None when it cannot be asked."""
    try:
        from backend.core import paid_lanes
        return sum(n for name, n in found["provider_concurrency"].items() if paid_lanes.paid_lane_allowed(name))
    except Exception:  # noqa: BLE001
        return None


def _memory_takes() -> Optional[int]:
    """How many operations the memory granted lets work at once (the burst
    gate's own figure); None when memory says nothing."""
    try:
        from backend.core.ouroboros.governance import burst_gate
        return burst_gate.lane_capacity()
    except Exception:  # noqa: BLE001
        return None


def autonomous_lanes(serving: Sequence[str], configured: int) -> LanePlan:
    """THE lane count for work that can wait. *serving*: the endpoints that
    serve a model here (a mesh node, the local lane) -- their own slots are
    then the count, and hardware's word is locked. With none (cloud lanes
    only): the least of the policy's ceiling, what the allowed providers take
    at once, and what memory was granted. Never below one. NEVER raises."""
    try:
        endpoints = [e for e in (str(s or "").strip() for s in serving) if e]
        if endpoints:
            from backend.core.ouroboros.governance.autonomy.engine_slots import lanes_for
            return LanePlan(max(1, int(lanes_for(endpoints))), True, f"{len(endpoints)} serving node(s)")
        found = policy()
        if found is None:
            return LanePlan(max(1, int(configured)), False, "the configured size")
        bounds: Dict[str, int] = {"the policy's ceiling": found["max_autonomous"]}
        for name, limit in (("what the allowed providers take at once", _providers_take(found)),
                            ("the memory granted", _memory_takes())):
            if limit is not None:
                bounds[name] = int(limit)
        by = min(bounds, key=lambda name: bounds[name])
        return LanePlan(max(1, bounds[by]), False, by)
    except Exception:  # noqa: BLE001
        logger.debug("[OwnerFirst] lane count degraded", exc_info=True)
        return LanePlan(max(1, int(configured or 1)), False, "the configured size")


def memory_squeezed(owners: int) -> bool:
    """Can the memory granted carry NO other work beside the owner's *owners*
    operations (a grant always carries one, so never with none of the
    owner's here)? Then other work makes room and does not start (the pool).
    False when memory says nothing: nothing is stopped on a guess."""
    room = _memory_takes()
    return room is not None and room <= owners


def express_slots() -> int:
    """Lanes kept for the owner's work alone; 0 when the policy does not hold."""
    found = policy()
    return found["owner_express_slots"] if found is not None else 0


# -- what waits while dormant ------------------------------------------------------------------------


def dormant(env: Optional[Mapping[str, str]] = None) -> bool:
    """Was this organism DECLARED dormant (``cli.ov.sentinel_is_dormant``: every
    Sentinel switch refused outright, as the kernel's ``observe`` posture
    writes them, or an operator exports them)? Switches nobody set declare
    nothing (a bare engine run, ``ov --no-sentinel``): that run is as it was.
    NEVER raises: unknown is not dormant."""
    try:
        from backend.core.ouroboros.cli import ov
        return bool(ov.sentinel_is_dormant(env))
    except Exception:  # noqa: BLE001
        return False


@dataclass
class Held:
    """One piece of work held while dormant."""

    key: str
    source: str
    what: str
    since: float
    times: int = 1
    release: Optional[Callable[[], Awaitable[Any]]] = None


class HeldWork:
    """What is held, oldest first: kept up to the policy's bound, counted beyond it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: "OrderedDict[str, Held]" = OrderedDict()
        self._uncounted = 0

    def hold(self, item: Held, keep: int) -> bool:
        """Keep *item* (a key already held is held once, counted again).
        Returns whether it is newly held."""
        with self._lock:
            known = self._held.get(item.key)
            if known is not None:
                known.times += 1
                known.release = item.release or known.release
                return False
            if len(self._held) >= keep:
                self._uncounted += 1
                return True
            self._held[item.key] = item
            return True

    def take(self) -> List[Held]:
        with self._lock:
            items = list(self._held.values())
            self._held.clear()
            self._uncounted = 0
            return items

    def count(self) -> int:
        with self._lock:
            return len(self._held) + self._uncounted

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            by_source: Dict[str, int] = {}
            for item in self._held.values():
                by_source[item.source] = by_source.get(item.source, 0) + 1
            return {"held": len(self._held) + self._uncounted, "not_kept": self._uncounted,
                    "by_source": by_source,
                    "oldest_s": round(time.time() - next(iter(self._held.values())).since, 1) if self._held else 0.0}


_HELD = HeldWork()


def hold_if_dormant(source: Any, evidence: Any = None, *, key: str, what: str = "", owner: Optional[bool] = None,
                    release: Optional[Callable[[], Awaitable[Any]]] = None,
                    env: Optional[Mapping[str, str]] = None) -> bool:
    """THE dormancy seam. While the organism is declared dormant, work that
    is not the owner's (*owner*: the caller's own reading of it, else
    :func:`is_owner_direct`) is HELD -- kept with how to hand it back
    (*release*), counted and said -- and True is returned: the caller stops
    there. False: it goes on as ever. NEVER raises."""
    try:
        if not dormant(env):
            return False
        found = policy()
        if found is not None and not found["dormancy_hold"]:
            return False
        if owner if owner is not None else is_owner_direct(source, evidence):
            return False
        item = Held(str(key or ""), str(source or "unknown"), " ".join(str(what or "").split())[:160],
                    time.time(), release=release)
        if _HELD.hold(item, found["held_max"] if found is not None else 0):
            logger.info("[Dormant] held, not run: source=%s %s (%d held) -- the Sentinel is dormant: only what a "
                        "person files runs; held work is handed back when it is armed again",
                        item.source, item.what or item.key, _HELD.count())
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[Dormant] the hold degraded", exc_info=True)
        return False


def held() -> Dict[str, Any]:
    """What is held, for whoever shows it; ``{}`` when nothing is."""
    found = _HELD.snapshot()
    return found if found["held"] else {}


async def release_held(env: Optional[Mapping[str, str]] = None) -> int:
    """The dormancy ended: hand back what was held, oldest first. Returns how
    many were handed back (0 while still dormant). NEVER raises."""
    if not _HELD.count() or dormant(env):
        return 0
    items = _HELD.take()
    logger.info("[Dormant] the Sentinel is armed again: handing back %d held piece(s) of work", len(items))
    for item in items:
        if item.release is None:
            continue
        try:
            await item.release()
        except Exception:  # noqa: BLE001 -- one that cannot be handed back does not strand the rest
            logger.warning("[Dormant] held work %s (%s) could not be handed back", item.key, item.source,
                           exc_info=True)
    return len(items)


def reset_for_tests() -> None:
    _HELD.take()
    _said.clear()


__all__ = ["HELD_STATUS", "Held", "HeldWork", "LanePlan", "SECTION", "autonomous_lanes", "ctx_is_owner_direct",
           "dormant", "envelope_is_owner_direct", "express_slots", "held", "hold_if_dormant", "is_owner_direct", "memory_squeezed",
           "policy", "release_held", "reset_for_tests"]
