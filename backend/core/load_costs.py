"""What loading a module costs this process: measured, then learned (K1).

The memory authority answers one question for every boot loader -- "may this
module be loaded into this process now?" (``memory_budget_broker.may_load``)
-- and the answer turns on one number: what loading it costs.

* Until this Mac has measured a module itself, the number is the policy's
  ``memory_sovereign.loads.measured_mb`` (each taken in a fresh process, so an
  upper bound: in a running process some of what it pulls is already there).
* Each load made through :func:`load` measures what it really added to this
  process's resident memory, and the cost becomes a weighted mean of what was
  seen (``learn_weight`` for the newest), kept in a private file so the next
  boot starts from what this one learned. A module already loaded is not
  measured (loading it again adds nothing), and a reading at or below
  ``min_learned_mb`` is refused, the earlier estimate kept: memory others
  freed meanwhile must never make a heavy module look free.
* Every change of the file is one locked read-modify-write
  (``state_dirs.atomic_update_json``): two loads finishing together both count.
* A module measured nowhere costs ``unknown_cost_mb``: unknown is priced, never free.

Python 3.9+, ``from __future__ import annotations``. Nothing here raises to a
caller except :func:`load` (the import's own failure).
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

logger = logging.getLogger("Jarvis.LoadCosts")

SECTION = "memory_sovereign"
_MB = 1024 * 1024
_NUMBERS = ("margin", "authority_wait_s", "unknown_cost_mb", "learn_weight", "min_learned_mb")


@dataclass(frozen=True)
class Loads:
    """``memory_sovereign.loads``, validated."""
    priority: str
    margin: float
    authority_wait_s: float
    unknown_cost_mb: float
    learn_weight: float
    min_learned_mb: float
    measured_mb: Mapping[str, float]


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse(section: Mapping[str, Any]) -> Optional[Loads]:
    """``section["loads"]`` as :class:`Loads`; None when a bound is missing or
    out of range, the priority is not one the authority knows, or a measured
    cost is not a number of at least zero."""
    from backend.core.memory_types import BudgetPriority
    loads = section.get("loads") if isinstance(section, Mapping) else None
    if not isinstance(loads, Mapping) or loads.get("priority") not in BudgetPriority.__members__:
        return None
    values = [_number(loads.get(key)) for key in _NUMBERS]
    measured = loads.get("measured_mb")
    if None in values or not isinstance(measured, Mapping):
        return None
    margin, wait_s, unknown, weight, floor = values
    costs = {str(name): _number(mb) for name, mb in measured.items()}
    if margin < 0 or wait_s < 0 or unknown <= 0 or not 0 < weight <= 1 or floor < 0:
        return None
    if any(mb is None or mb < 0 for mb in costs.values()):
        return None
    return Loads(loads["priority"], margin, wait_s, unknown, weight, floor, costs)


def settings() -> Optional[Loads]:
    """The policy's :class:`Loads`; None when absent or malformed."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception:  # noqa: BLE001 -- unreadable policy: no load is admitted
        return None


def _path() -> Path:
    return state_dirs.get().data_dir / "memory" / "load_costs.json"


def _floor(s: Optional[Loads]) -> float:
    return s.min_learned_mb if s is not None else 0.0


def _kept(raw: Any, floor: float) -> Dict[str, float]:
    """The valid entries of a kept file's value: a number above *floor*."""
    if not isinstance(raw, dict):
        return {}
    costs = {str(name): _number(mb) for name, mb in raw.items()}
    return {name: mb for name, mb in costs.items() if mb is not None and mb > floor}


def learned(s: Optional[Loads] = None) -> Dict[str, float]:
    """What this Mac has measured: module -> MB, entries at or below the
    floor left out. {} when nothing (or nothing readable) is kept."""
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return _kept(raw, _floor(s if s is not None else settings()))


def cost_bytes(name: str, s: Loads) -> int:
    """What loading *name* is expected to cost: learned here, else measured
    in the policy, else the unknown price."""
    mb = learned(s).get(name, s.measured_mb.get(name, s.unknown_cost_mb))
    return int(mb * _MB)


def record(name: str, added_bytes: int, s: Loads) -> Optional[float]:
    """Learn that loading *name* added *added_bytes*. Returns the new cost in
    MB; None when the reading is at or below ``min_learned_mb`` (refused:
    the earlier estimate stands). BLOCKS (file lock and sync)."""
    seen = int(added_bytes) / _MB
    if seen <= s.min_learned_mb:
        logger.info("[LoadCosts] %s: a reading of %.1f MB is not learned (at or below %.1f MB)",
                    name, seen, s.min_learned_mb)
        return None

    def learn(raw: Any) -> Dict[str, float]:
        costs = _kept(raw, s.min_learned_mb)
        before = costs.get(name)
        costs[name] = round(seen if before is None else before + s.learn_weight * (seen - before), 1)
        return costs

    return state_dirs.atomic_update_json(_path(), learn)[name]


def resident_bytes() -> Optional[int]:
    """This process's resident memory now; None when it cannot be read."""
    try:
        import psutil
        return int(psutil.Process().memory_info().rss)
    except Exception:  # noqa: BLE001
        return None


async def load(name: str) -> Any:
    """Import *name* off the loop (the one import worker) and learn what it
    cost; a module already loaded is returned unmeasured. The import's own
    failure is raised; a failed measurement is said and the import kept."""
    from backend.core.async_offload import call_off_loop, import_off_loop
    if name in sys.modules:                     # loaded already: nothing is added, nothing to learn
        return await import_off_loop(name)
    before = await call_off_loop(resident_bytes)
    module = await import_off_loop(name)
    after = await call_off_loop(resident_bytes)
    s = settings()
    if before is not None and after is not None and s is not None:
        try:
            mb = await call_off_loop(record, name, after - before, s)
            if mb is not None:
                logger.debug("[LoadCosts] %s: %.1f MB now expected", name, mb)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[LoadCosts] what loading %s cost was not kept: %s", name, exc)
    return module


__all__ = ["Loads", "SECTION", "cost_bytes", "learned", "load", "parse", "record", "resident_bytes", "settings"]
