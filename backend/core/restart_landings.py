"""restart_landings - held work is applied at a restart, and the boot on it is witnessed.

While JARVIS runs from its checkout, work O+V verified is HELD: applying it
would change the code of a running kernel (``governance.ready_landings``).
It was then applied only when the operator ran ``landing_apply apply`` by
hand between a stop and a start -- which nobody does, so held work stayed
held.

A restart is the moment it can be applied: the old kernel has just exited
and the new one has not started. :func:`before_boot` runs exactly there
(``unified_supervisor``'s ``--restart``, after the handover):

1. nothing ready, or ``landing_promotion.apply_at_restart`` is false, or
   this invocation has already applied once -> the boot simply goes on;
2. else the ready landings are applied by the one applier
   (``landing_apply.apply_ready``: it records the last known good commit
   first, promotes each through the promoter, and refuses while any kernel
   holds the checkout);
3. when anything was applied, the code on disk is no longer the code this
   process has loaded. So a witness is started
   (``core.landing_boot_watch``: another process, standard library only),
   and this process STARTS OVER -- the same command, the same environment,
   the same PID (``exec``) -- so the kernel that boots has loaded nothing
   but the new code.

The witness waits for the kernel's own word (:func:`settled`, called where
the boot has brought its components up). A kernel that dies before saying
it, or within ``landing_promotion.boot_hold_s`` after, has the code put back
-- unless it was asked to stop (:func:`asked_to_stop`); one that is alive but silent past
``landing_promotion.boot_settle_window_s`` is reported and left alone.
Either way the next boot says what happened, once (:func:`said_once`).

Nothing here can fail a restart: every fault is said and the boot goes on,
on the code that is there.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from backend.core import landing_boot_watch as watch

logger = logging.getLogger(__name__)

#: Set on the process that starts over, so an invocation applies at most once.
APPLIED_ENV = "JARVIS_LANDINGS_APPLIED_AT"
NAME = "landing_boot.json"
_WORD = threading.Lock()


def record_path() -> Path:
    return _sd.get().runtime_dir / NAME


def policy() -> Optional[Dict[str, Any]]:
    """``landing_promotion``'s restart keys, checked; None when they are
    absent or do not hold (said): nothing is applied at a restart."""
    try:
        from backend.core import policy_file
        found = policy_file.section("landing_promotion") or {}
        apply, window, hold = found["apply_at_restart"], float(found["boot_settle_window_s"]), float(found["boot_hold_s"])
        if not isinstance(apply, bool):
            raise ValueError("apply_at_restart is true or false")
        if window <= 0:
            raise ValueError("boot_settle_window_s is above zero")
        if hold < 0:
            raise ValueError("boot_hold_s is zero or more")
        return {"apply_at_restart": apply, "boot_settle_window_s": window, "boot_hold_s": hold}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[RestartLandings] landing_promotion's restart keys do not hold (%s: %s): nothing is "
                       "applied at a restart", type(exc).__name__, exc)
        return None


def _root() -> Path:
    from backend.core.ouroboros.cli import thin_client
    return thin_client.repo_root()


def _witness(record: Path) -> Any:
    """Start the witness, detached, on this interpreter, isolated from the
    checkout's own imports (``-I``: it is run by its path)."""
    from backend.core.process_identity import spawn_detached
    import subprocess
    return spawn_detached([sys.executable, "-I", str(Path(watch.__file__).resolve()), str(record)],
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def before_boot(argv: Sequence[str], *, env: Optional[Dict[str, str]] = None, root: Optional[Any] = None,
                      record: Optional[Any] = None, witness: Callable[[Path], Any] = _witness,
                      execv: Callable[[str, List[str]], Any] = os.execv,
                      say: Callable[[str], None] = print) -> str:
    """Apply what was held and start over on it (module docstring). Returns
    why the boot simply goes on -- it does not return when the process
    starts over. NEVER raises but for a cancellation."""
    environment = os.environ if env is None else env
    try:
        found = policy()
        if found is None:
            return "landing_promotion's restart keys are not in the policy"
        if not found["apply_at_restart"]:
            return "switched off (landing_promotion.apply_at_restart)"
        if str(environment.get(APPLIED_ENV) or "").strip():
            return "this invocation has already applied its landings"
        from backend.core.ouroboros.governance import landing_apply
        where = Path(root) if root is not None else _root()
        report = await asyncio.to_thread(landing_apply.apply_ready, where)
        if not report.ok:
            say(f"[Restart] held landings were not applied: {report.said}")
            return f"not applied: {report.said}"
        if not report.applied:
            return report.said or "no landing is waiting"
        good = await asyncio.to_thread(landing_apply.last_known_good, where) or {}
        tip, target = str(good.get("tip") or ""), str(good.get("target") or "")
        say(f"[Restart] {report.said}. Starting over on the new code; a witness will put it back if the "
            f"kernel cannot come up on it.")
        target_record = Path(record) if record is not None else record_path()
        try:
            await asyncio.to_thread(watch.write_record, target_record, {
                "root": str(where), "target": target, "good": str(good.get("sha") or ""), "tip": tip,
                "applied": list(report.applied), "pid": os.getpid(),
                "window_s": found["boot_settle_window_s"], "hold_s": found["boot_hold_s"], "settled": False})
            await asyncio.to_thread(witness, target_record)
        except Exception as exc:  # noqa: BLE001 -- unwitnessed is said, not hidden; the boot still starts over
            say(f"[Restart] the boot on the new code is NOT witnessed ({type(exc).__name__}: {exc}); "
                "`landing_apply rollback` puts it back by hand")
        environment[APPLIED_ENV] = tip or "applied"
        execv(sys.executable, [sys.executable, *argv])
        return "started over"                                # (only a stand-in for exec returns)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("[RestartLandings] the restart goes on without applying", exc_info=True)
        return f"not applied: {type(exc).__name__}: {exc}"


def _tell(word: str, record: Optional[Any]) -> bool:
    """Write *word* into the witness's record: only the kernel the record is
    about, only once, only before a verdict. One word at a time, so neither
    erases the other. NEVER raises."""
    try:
        where = Path(record) if record is not None else record_path()
        with _WORD:
            found = watch.read_record(where)
            if found is None or int(found.get("pid") or 0) != os.getpid() or found.get("verdict") or found.get(word):
                return False
            watch.amend(where, **{word: True})
        return True
    except Exception:  # noqa: BLE001
        return False


def settled(record: Optional[Any] = None) -> bool:
    """The kernel's word to its witness: this boot has brought its
    components up. True when it was written. NEVER raises."""
    return _tell("settled", record)


def asked_to_stop(record: Optional[Any] = None) -> bool:
    """The kernel's word that this stop was asked for (a signal, a closed
    terminal, the stop command), so its exit says nothing against the code
    it runs. Called when a shutdown begins (``core.shutdown_deadline``), off
    the main thread: it reads and writes a file. True when it was written.
    NEVER raises."""
    return _tell("asked", record)


def said_once(log: Optional[logging.Logger] = None, record: Optional[Any] = None) -> str:
    """Say the witness's verdict on the last boot on applied code, once
    (a warning unless the kernel came up). Returns what was said ("" when
    there is nothing, or it was said already). NEVER raises."""
    try:
        where = Path(record) if record is not None else record_path()
        found = watch.read_record(where)
        if found is None or not found.get("verdict") or found.get("said_at_boot"):
            return ""
        said = f"[RestartLandings] {found.get('said') or found['verdict']}"
        out = log or logger
        (out.info if found["verdict"] in (watch.SETTLED, watch.STOPPED) else out.warning)("%s", said)
        watch.amend(where, said_at_boot=True)
        return said
    except Exception:  # noqa: BLE001
        logger.debug("[RestartLandings] verdict not said", exc_info=True)
        return ""


__all__ = ["APPLIED_ENV", "asked_to_stop", "before_boot", "policy", "record_path", "said_once", "settled"]
