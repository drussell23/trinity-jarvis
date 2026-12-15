"""held_landings_notice - JARVIS says, once and at a quiet moment, that improvements wait for a restart.

Work O+V verified while JARVIS runs is HELD (``governance.ready_landings``):
applying it would change the code of a running kernel. It is applied at the
next ``--restart`` (``restart_landings``), or after the operator's stamp
(``/landings approve``). The cockpit showed it; nothing told the person at
the Mac, so held work stayed held until someone looked.

This is the telling, in the kernel (the one speaker):

* **what**: the held landings not yet on their target -- ready to apply,
  and waiting for the operator's stamp -- read through ``ready_landings``
  itself, at the moment of speaking;
* **when**: only once neither the user nor JARVIS has been audible for
  ``held_landings_notice.quiet_s`` (``voice_activity.quiet_since``), woken
  by the voice surface's own changes -- nothing polls;
* **how often**: a landing is said at most once, ever. The landings already
  said are kept in a private record (``0600``, the runtime folder), bounded
  to those still held, so a restart does not repeat them; a NEW landing is
  said, with the count of everything held;
* **where**: the one speech function (``safe_say``).

It looks at boot (started when the kernel's boot settles) and whenever the
ledger changes (``file_watch``). Off unless ``held_landings_notice.enabled``.
NEVER raises from the running loop but for a cancellation.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

NAME = "held_landings_notice.json"
SECTION = "held_landings_notice"


@dataclass(frozen=True)
class Policy:
    enabled: bool
    quiet_s: float


def policy() -> Optional[Policy]:
    """The notice's policy, checked; None when it does not hold (said)."""
    try:
        from backend.core import policy_file
        found = policy_file.section(SECTION)
        enabled, quiet = found["enabled"], float(found["quiet_s"])
        if not isinstance(enabled, bool):
            raise ValueError("enabled is true or false")
        if quiet <= 0:
            raise ValueError("quiet_s is above zero")
        return Policy(enabled, quiet)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[HeldLandings] %s does not hold (%s: %s): nothing is said", SECTION, type(exc).__name__, exc)
        return None


def record_path() -> Path:
    return _sd.get().runtime_dir / NAME


def said_before(where: Path) -> List[str]:
    """The landings already said (none when the record is missing or unreadable)."""
    try:
        found = json.loads(where.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(s) for s in found.get("said") or []] if isinstance(found, dict) else []


def held(root: Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(ready to apply, awaiting the operator's stamp)``, each not yet on its target. Blocking (git)."""
    from backend.core.ouroboros.governance import landing_apply, ready_landings
    reached = landing_apply._reached(root)
    return ready_landings.pending(root, reached), ready_landings.awaiting_stamp(root, reached)


def _count(n: int) -> str:
    return f"{n} improvement{'s' if n != 1 else ''} from my own work"


def words(ready: Sequence[Any], stamp: Sequence[Any]) -> str:
    """What is said: how many wait, and what each kind waits for ("" when nothing does)."""
    parts = []
    if ready:
        parts.append(f"{_count(len(ready))} {'is' if len(ready) == 1 else 'are'} ready; "
                     f"{'it applies' if len(ready) == 1 else 'they apply'} the next time I restart.")
    if stamp:
        more = f"{len(stamp)} more" if ready else _count(len(stamp))
        parts.append(f"{more[0].upper()}{more[1:]} {'is' if len(stamp) == 1 else 'are'} waiting for your "
                     f"approval, in landings.")
    return " ".join(parts)


async def quiet_moment(quiet_s: float, *, clock: Callable[[], float] = time.monotonic) -> None:
    """Return once neither the user nor JARVIS has been audible for *quiet_s*:
    woken by the voice surface's own changes, never by polling."""
    from backend.core import voice_activity
    loop = asyncio.get_running_loop()
    changed = asyncio.Event()
    stop = voice_activity.on_change(lambda _state: loop.call_soon_threadsafe(changed.set))
    try:
        while True:
            changed.clear()
            since = voice_activity.quiet_since()
            if since is None:
                await changed.wait()
                continue
            left = quiet_s - (clock() - since)
            if left <= 0:
                return
            try:
                await asyncio.wait_for(changed.wait(), timeout=left)
            except asyncio.TimeoutError:
                pass
    finally:
        stop()


async def _safe_say(text: str) -> Any:
    from backend.core.supervisor.unified_voice_orchestrator import safe_say
    return await safe_say(text, wait=False, source="held_landings")


async def notice_once(root: Path, found: Policy, *, record: Path,
                      say: Callable[[str], Awaitable[Any]] = _safe_say,
                      quiet: Callable[[float], Awaitable[None]] = quiet_moment) -> str:
    """Say the held landings once if any has not been said: at the next quiet
    moment, counted as they stand then. Returns what was said ("" for nothing)."""
    ready, stamp = await asyncio.to_thread(held, root)
    if not {str(r["sha"]) for r in [*ready, *stamp]} - set(said_before(record)):
        return ""
    await quiet(found.quiet_s)
    ready, stamp = await asyncio.to_thread(held, root)
    now_held = {str(r["sha"]) for r in [*ready, *stamp]}
    before = set(said_before(record))
    if not now_held - before:
        return ""
    text = words(ready, stamp)
    await say(text)
    from backend.core.kernel_runtime_identity import write_private_json
    await asyncio.to_thread(write_private_json, record, {"said": sorted(now_held), "at": round(time.time(), 3)})
    logger.info("[HeldLandings] said: %s", text)
    return text


async def _ledger_changed(path: Path) -> bool:
    """Wait for the ledger to change; False when it cannot be watched (``file_watch.changed``)."""
    from backend.core import file_watch
    return await file_watch.changed([path])


async def run(root: Optional[Path] = None, *, record: Optional[Path] = None,
              say: Callable[[str], Awaitable[Any]] = _safe_say,
              quiet: Callable[[float], Awaitable[None]] = quiet_moment,
              changed: Callable[[Path], Awaitable[bool]] = _ledger_changed) -> None:
    """Look at boot and at each change of the ledger (module docstring)."""
    found = policy()
    if found is None or not found.enabled:
        return
    try:
        from backend.core.ouroboros.governance import ready_landings
        if root is None:
            from backend.core.ouroboros.cli import thin_client
            base = Path(thin_client.repo_root())
        else:
            base = Path(root)
        where = record if record is not None else record_path()
        ledger = ready_landings.ledger_path(base)
    except Exception:  # noqa: BLE001
        logger.warning("[HeldLandings] the held landings cannot be found: nothing is said", exc_info=True)
        return
    while True:
        try:
            await notice_once(base, found, record=where, say=say, quiet=quiet)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- one failed look is not the last
            logger.warning("[HeldLandings] the held landings could not be said", exc_info=True)
        try:
            if not await changed(ledger):
                logger.info("[HeldLandings] the ledger cannot be watched here: held landings are said at boot only")
                return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("[HeldLandings] the ledger watch failed: held landings are said at boot only",
                           exc_info=True)
            return


__all__ = ["NAME", "Policy", "SECTION", "held", "notice_once", "policy", "quiet_moment", "record_path", "run",
           "said_before", "words"]
