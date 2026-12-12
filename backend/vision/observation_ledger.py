"""
observation_ledger - what was observed of JARVIS's display, as structure only, for a reader in another process.

Ferrari PR2-5b (the Senses -> O+V design of 2026-11-28, section 4 "Sight" and
safeguard 1). The kernel observes (``observation_service`` driving
``ghost_observation.Observer``); O+V's vision sensor reads, in its own
process. There is no channel between them: the kernel keeps this ledger and
the observer's retention folder, and the sensor is woken by the file
changing. A dead or absent O+V costs the kernel nothing.

One record per observation (:func:`entry_of`), and NOTHING of what was seen:

* the screen gate's verdict as its closed vocabulary -- allowed or not, the
  reason, the caller and its profile (``frame_gate``);
* the window's app (its bundle id) and the window's id, the display, and
  the frame's place in its stream (generation, sequence);
* the run of JARVIS it was observed in (``run_id.RUN``, the id every sense
  ledger of one run stamps): what recurs "across runs" is counted by it;
* whether the text held a secret, and how long the redacted text is;
* the NAMES of the kept frame and its redacted text in the retention
  folder (0700, files 0600: ``ghost_observation.RetentionRing``), never a
  path outside it and never their contents;
* the spoken turn it was observed for (``turn``: its ``v-N`` on the event
  spine, ``turn_spine.stamp``), or none -- JARVIS's own watching is for no
  turn. An entry kept before turns were named has no ``turn``.

The file is the runtime's own ledger shape (``bounded_ledger.BoundedLedger``:
written whole and atomically, owner-only and synced, bounded by the policy's
``vision_egress.observation.ledger``). Not declared, or malformed: nothing
is kept, said once.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set

from backend.core import turn_spine
from backend.core.bounded_ledger import BoundedLedger

logger = logging.getLogger(__name__)

SCHEMA = "ghost_observations.1"
_SAID: Set[str] = set()
_PENDING: Set["asyncio.Task[Any]"] = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _SAID:
        _SAID.add(key)
        logger.warning(message, *args)


def bounds() -> Optional[Dict[str, Any]]:
    """``vision_egress.observation.ledger``, validated: ``{"max_records",
    "max_age_s"}``; None when it does not hold (nothing is kept, said once)."""
    try:
        from backend.core import policy_file
        declared = ((policy_file.section("vision_egress") or {}).get("observation") or {}).get("ledger")
        if not isinstance(declared, Mapping):
            raise ValueError("vision_egress.observation.ledger is not in the policy")
        found: Dict[str, float] = {}
        for name in ("max_records", "max_age_s"):
            value = declared.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"{name} is not a positive number")
            found[name] = float(value)
        if int(found["max_records"]) != found["max_records"]:
            raise ValueError("max_records is not a whole number")
        return {"max_records": int(found["max_records"]), "max_age_s": found["max_age_s"]}
    except Exception as exc:  # noqa: BLE001
        _say_once("bounds", "[ObservationLedger] %s: no observation is kept", exc)
        return None


def ledger_path() -> Path:
    """Beside the retention folder it names files in (StateDirs ``data_dir``)."""
    from backend.vision.ghost_observation import default_retention_root
    root = default_retention_root()
    return root.parent / f"{root.name}.json"


_LEDGER = BoundedLedger(SCHEMA, lambda: ledger_path(), bounds)


def _kept_name(path: Optional[str], root: Path) -> Optional[str]:
    """*path*'s name when it is a file directly in the retention folder
    *root*; None otherwise -- never a path outside it."""
    if not path:
        return None
    try:
        found = Path(path)
        return found.name if found.parent.resolve() == root.resolve() else None
    except (OSError, ValueError):
        return None


def entry_of(observation: Any, *, root: Optional[Path] = None, turn: Any = turn_spine.AMBIENT) -> Dict[str, Any]:
    """One observation (``ghost_observation.VisualObservation``) as the
    ledger keeps it: structure only. Never its text or pixels. *turn*: the
    spoken turn's ``v-N`` it was made for (default: the one running in this
    context, ``turn_spine.stamp``)."""
    from backend.core.run_id import RUN
    from backend.vision.ghost_observation import default_retention_root
    root = default_retention_root() if root is None else Path(root)
    verdict = observation.verdict
    return {
        "at": float(observation.at),
        "session": RUN,
        "trust_level": str(observation.trust_level),
        "display_id": int(observation.display_id),
        "stream_generation": int(observation.stream_generation),
        "content_seq": int(observation.content_seq),
        "window_id": None if observation.window_id is None else int(observation.window_id),
        "bundle_id": observation.bundle_id or None,
        "allowed": bool(verdict.allowed),
        "reason": verdict.reason.value,
        "caller": str(verdict.caller),
        "profile": str(verdict.profile),
        "text_redacted": bool(observation.text_redacted),
        "text_chars": len(observation.text or ""),
        "frame_file": _kept_name(observation.retained_frame_path, root),
        "text_file": _kept_name(observation.retained_text_path, root),
        "tier2_eligible": bool(observation.tier2_eligible),
        "turn": turn_spine.stamp(turn),
    }


def keep_now(observation: Any, *, turn: Any = turn_spine.AMBIENT) -> bool:
    """Keep *observation*'s entry (*turn*: :func:`entry_of`'s). BLOCKS (the
    file is written): call it off the loop, or use :func:`keep`. NEVER raises."""
    try:
        return _LEDGER.keep(entry_of(observation, turn=turn))
    except Exception:  # noqa: BLE001
        logger.debug("[ObservationLedger] an observation was not kept", exc_info=True)
        return False


async def keep(observation: Any) -> bool:
    """Keep *observation*'s entry, written off the loop. The write is held
    until done even if the caller is cancelled (a half-told ledger is never
    left by a stop). The turn it was made for is taken here, in the caller's
    context. NEVER raises."""
    try:
        task = asyncio.ensure_future(asyncio.to_thread(keep_now, observation, turn=turn_spine.stamp()))
    except Exception:  # noqa: BLE001
        return False
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)
    try:
        return bool(await asyncio.shield(task))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        return False


def records(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """The kept observations inside the policy's bounds, oldest first. Read
    again whenever the file changed (a reader in another process sees each
    new record: ``bounded_ledger``)."""
    return _LEDGER.records(now)


def reasons() -> List[str]:
    """Every reason a record may carry (the screen gate's closed vocabulary)."""
    from backend.core.frame_gate import Reason
    return [reason.value for reason in Reason]


def text_of(entry: Mapping[str, Any]) -> Optional[str]:
    """The redacted text kept beside an observation's frame, read by its NAME
    in the retention folder (never a path), at most the policy's
    ``text_max_chars``; None when there is none, it is gone (the folder is
    bounded), or the record does not name one. The text is private: a
    reader may derive structure from it, never carry it on. NEVER raises."""
    try:
        name = entry.get("text_file") if isinstance(entry, Mapping) else None
        if not isinstance(name, str) or not name or Path(name).name != name or name.startswith("."):
            return None
        from backend.vision.ghost_observation import default_retention_root, settings
        limit = settings().text_max_chars
        with open(default_retention_root() / name, encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except Exception:  # noqa: BLE001 -- gone, unreadable, or no policy: no text
        return None


def reset_for_tests() -> None:
    _LEDGER.reset()
    _SAID.clear()


__all__ = ["SCHEMA", "bounds", "entry_of", "keep", "keep_now", "ledger_path", "reasons", "records",
           "reset_for_tests", "text_of"]
