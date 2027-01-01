"""Whose money a paid call spends: named pools over the ONE spend ledger.

Every paid call is held in ``spend_ledger`` against its provider's cap for
the day. That cap alone made all spending one pot: a benchmark, or the
self-development engine working through the night, could use up the day
before the user said a word. A pool is a named share of it, declared in the
policy file (``spend_pools``) and enforced in the ledger's own transaction
(``spend_ledger.reserve``) -- there is no second ledger and no second cap
table:

* a job belongs to the pool that claims it (``jobs``: the job itself, or
  what its name starts with -- ``ouroboros`` claims ``ouroboros:generation``);
  the longest claim wins; a job nobody claims is the default pool's (the
  user's own turns);
* ``daily_cap_usd`` -- the most the pool may spend and hold in a day, over
  every provider;
* ``keeps_for_live_usd`` -- the protected runway: a call of this pool is
  refused when it would leave less than this of its provider's cap for the
  day unspent, or of the whole day's allowance (``spend_allowance``). Spending that waits never takes the last of what a spoken
  turn needs;
* ``yields_to_live_s`` -- the pool spends only while the user is not being
  served: not while a live session says it is under way (:func:`live_now`),
  and not within this long of the default pool's last call (read from the
  ledger, so it holds across processes);
* ``task_profile`` -- the ``task_budget`` profile one unit of the pool's work
  (one goal) is held to.

A pool the policy does not declare does not exist: its job is the default
pool's. A policy that cannot be read: every job is the default pool's, with
no limits of its own -- the provider's cap still stands.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Pool:
    name: str
    #: The jobs it claims: a job's own name, or the part before a ``:``.
    jobs: Tuple[str, ...] = ()
    daily_cap_usd: Optional[float] = None
    keeps_for_live_usd: float = 0.0
    yields_to_live_s: float = 0.0
    task_profile: str = ""
    default: bool = False
    #: How many times one operation of this pool may be stopped mid-way for the
    #: user (live_preemption) before it is let finish: 0 -- never stopped mid-way
    #: (it still never STARTS while the user is served).
    live_preemptions_max: int = 0

    def claims(self, job: str) -> int:
        """How much of *job*'s name this pool claims (0: none of it)."""
        return max((len(j) for j in self.jobs if job == j or job.startswith(j + ":")), default=0)


@dataclass(frozen=True)
class PoolCaps:
    """What the ledger checks for one call, inside its own transaction."""

    pool: Pool
    #: Every job claimed by a pool other than the default one: what tells a
    #: live call's row from any other's.
    claimed: Tuple[str, ...] = ()


def _number(value: Any, least: float = 0.0) -> Optional[float]:
    try:
        return max(least, float(value))
    except (TypeError, ValueError):
        return None


def pools() -> Dict[str, Pool]:
    """The pools the policy declares, by name; ``{}`` when it declares none
    or cannot be read (every job is then the provider cap's alone)."""
    try:
        from backend.core import policy_file

        raw = policy_file.section("spend_pools") or {}
        declared = raw.get("pools") or {}
        default = str(raw.get("default") or "")
    except Exception:  # noqa: BLE001 -- unread: no pools
        logger.debug("[SpendPools] the policy could not be read: no pools", exc_info=True)
        return {}
    found: Dict[str, Pool] = {}
    for name, spec in declared.items():
        spec = spec if isinstance(spec, dict) else {}
        found[str(name)] = Pool(
            str(name), tuple(str(j) for j in spec.get("jobs") or () if str(j)),
            _number(spec.get("daily_cap_usd")) if spec.get("daily_cap_usd") is not None else None,
            _number(spec.get("keeps_for_live_usd")) or 0.0, _number(spec.get("yields_to_live_s")) or 0.0,
            str(spec.get("task_profile") or ""), default=str(name) == default,
            live_preemptions_max=int(_number(spec.get("live_preemptions_max")) or 0))
    return found


def pool_of(job: str, declared: Optional[Dict[str, Pool]] = None) -> Optional[Pool]:
    """The pool *job* belongs to: the one that claims the most of its name,
    else the default pool; None when no pool is declared at all."""
    declared = pools() if declared is None else declared
    if not declared:
        return None
    best = max(declared.values(), key=lambda p: p.claims(str(job or "")))
    if best.claims(str(job or "")):
        return best
    return next((p for p in declared.values() if p.default), None)


def caps_for(job: str) -> Optional[PoolCaps]:
    """What the ledger must check for a call of *job* (None: nothing beyond its provider's cap)."""
    declared = pools()
    pool = pool_of(job, declared)
    if pool is None:
        return None
    claimed = tuple(sorted({j for p in declared.values() if not p.default for j in p.jobs}))
    return PoolCaps(pool, claimed)


# -- is the user being served now? ---------------------------------------------------------------
_signals: List[Callable[[], str]] = []
_signals_lock = threading.Lock()


def live_signal(why_live: Callable[[], str]) -> None:
    """Register what says a live session is under way in THIS process (the
    voice loop's ``session_active``): "" when none is, else why."""
    with _signals_lock:
        if why_live not in _signals:
            _signals.append(why_live)


def live_now() -> str:
    """Why the user is being served in this process right now, or "". A
    signal that cannot be read says a session IS under way: spending that
    can wait, waits."""
    with _signals_lock:
        signals = list(_signals)
    for why_live in signals:
        try:
            said = str(why_live() or "")
        except Exception as exc:  # noqa: BLE001 -- unread: taken to be live
            said = f"a live session could not be ruled out ({type(exc).__name__})"
        if said:
            return said
    return ""


def asked_by_a_person(source: str) -> bool:
    """Is work from intake *source* something a person asked for now
    (``spend_pools.asked_by_a_person``)? Unread: no -- it then waits like
    any other work that can."""
    try:
        from backend.core import policy_file

        named = (policy_file.section("spend_pools") or {}).get("asked_by_a_person") or ()
        return str(source or "") in {str(s) for s in named}
    except Exception:  # noqa: BLE001
        return False


async def waiting(pool_name: str, *, now: Optional[float] = None) -> Tuple[str, float]:
    """Whether work of *pool_name* that yields to live use must wait now:
    ``(why, for how long at most)`` -- ``("", 0.0)`` when it may go on. The
    same two signals the ledger checks before it holds a call (a live
    session in this process; the user served within ``yields_to_live_s``,
    read from the ledger, so across processes) -- asked here BEFORE the work
    starts, so a scheduler does not spend CPU, memory or any provider's
    calls while the user is being served. A ledger that cannot be read
    says wait (fail closed). A pool that does not yield never waits."""
    import time

    declared = pools()
    pool = declared.get(pool_name)
    if pool is None or pool.yields_to_live_s <= 0:
        return "", 0.0
    live = live_now()
    if live:
        return live, pool.yields_to_live_s
    try:
        from backend.core import spend_ledger

        claimed = tuple(sorted({j for p in declared.values() if not p.default for j in p.jobs}))
        last = await spend_ledger.last_served(claimed)
    except Exception as exc:  # noqa: BLE001 -- unread: wait
        return f"the ledger could not be read ({type(exc).__name__})", pool.yields_to_live_s
    if last is None:
        return "", 0.0
    left = pool.yields_to_live_s - ((time.time() if now is None else float(now)) - last)
    if left > 0:
        return f"the user was served {pool.yields_to_live_s - left:.0f}s ago", left
    return "", 0.0


def policy_provider_cap_usd(provider: str) -> Optional[float]:
    """The daily provider cap declared in ``spend_pools`` (per-provider
    ``provider_daily_caps_usd`` else ``provider_daily_cap_usd``), or None when
    undeclared/unreadable (the ledger then uses its own fallback)."""
    try:
        from backend.core import policy_file

        raw = policy_file.section("spend_pools") or {}
        if not isinstance(raw, dict):
            return None
        by_prov = raw.get("provider_daily_caps_usd")
        key = str(provider or "").strip().lower()
        if isinstance(by_prov, dict) and key in by_prov and by_prov[key] is not None:
            val = _number(by_prov[key])
            if val is not None:
                return val
        if raw.get("provider_daily_cap_usd") is not None:
            return _number(raw.get("provider_daily_cap_usd"))
    except Exception:  # noqa: BLE001
        return None
    return None


_headroom_warned: set = set()


def diagnose_pool_headroom(
    provider_cap_fn: Optional[Callable[[str], float]] = None,
    *,
    providers: Sequence[str] = ("claude", "doubleword"),
) -> List[str]:
    """Detect zero-headroom configuration lockouts where ``daily_cap_usd <= keeps_for_live_usd``.

    Emits a one-time WARNING per lockout condition so a silent ``$0.00``
    autonomous runway is immediately visible at startup and in diagnostics.
    Returns all zero-headroom diagnostic messages found. NEVER raises.
    """
    issues: List[str] = []
    try:
        declared = pools()
        if not declared:
            return issues
        if provider_cap_fn is None:
            from backend.core.spend_ledger import daily_cap_usd as provider_cap_fn
        for pool in declared.values():
            if pool.default or pool.keeps_for_live_usd <= 0:
                continue
            for prov in providers:
                cap = float(provider_cap_fn(prov))
                headroom = cap - pool.keeps_for_live_usd
                if headroom <= 0.0:
                    msg = (
                        f"[SpendPools] ZERO HEADROOM LOCKOUT: pool {pool.name!r} "
                        f"reserves keeps_for_live_usd=${pool.keeps_for_live_usd:.2f} on {prov}, "
                        f"leaving $0.00 usable runway under daily_cap_usd=${cap:.2f}"
                    )
                    issues.append(msg)
                    if msg not in _headroom_warned:
                        _headroom_warned.add(msg)
                        logger.warning(msg)
    except Exception:  # noqa: BLE001
        logger.debug("[SpendPools] headroom diagnostic skipped", exc_info=True)
    return issues


def reset_for_tests() -> None:
    with _signals_lock:
        _signals.clear()
    _headroom_warned.clear()


__all__ = [
    "Pool",
    "PoolCaps",
    "asked_by_a_person",
    "caps_for",
    "diagnose_pool_headroom",
    "live_now",
    "live_signal",
    "policy_provider_cap_usd",
    "pool_of",
    "pools",
    "reset_for_tests",
    "waiting",
]
