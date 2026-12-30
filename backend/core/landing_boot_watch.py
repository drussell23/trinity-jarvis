"""landing_boot_watch - the witness of a boot on newly applied code, and its way back.

At a restart, verified work that was held while JARVIS ran is applied to the
checkout and the kernel starts over on it (``core.restart_landings``). If
that code cannot boot, the kernel that would notice is the one that is
broken. So the witness is ANOTHER process, started before the kernel starts
over, and it must not depend on the code it is judging: this file imports
the standard library only, and is run by its path
(``python -I landing_boot_watch.py <record>``).

WHAT IT WAITS FOR (:func:`wait`), on the operating system's own events --
the kernel's exit and a change to the record's folder; nothing is polled:

* the kernel says it SETTLED (it writes ``settled`` into the record at the
  point its boot has brought its components up), and is still running
  ``hold_s`` later                                    -> ``settled``;
* the kernel's process is GONE before that, unasked   -> the code is put
  back (:func:`roll_back_to`) and the record says ``rolled_back`` -- or why
  it could not be (``rollback_refused``);
* it is gone because it was ASKED to stop (it writes ``asked`` when a
  shutdown begins): that says nothing against the code. Once settled, it
  stays ``settled``. Before, the code is put back but not blamed
  (``stopped``), so the next restart applies it again, witnessed;
* neither within the window                           -> ``not_settled``:
  said, and NOTHING is moved. A kernel that is still running is never
  killed and its code is never changed under it.

THE WAY BACK (:func:`roll_back_to`) is one ``git reset --keep`` to the
commit recorded before anything was applied, and only when all of this
holds: the target is still exactly where the apply left it (anything
committed since is not thrown away), and this checkout is on the target.
``--keep`` itself refuses, changing nothing, if a file the operator has
edited would be lost. What was applied stays on its branch. ``landing_apply.roll_back`` uses this same function.

The record (``VERSION``) is private (0600) and replaced atomically.
"""
from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

VERSION = 1
SETTLED, EXITED, TIMED_OUT = "settled", "exited", "not_settled"
ROLLED_BACK, REFUSED, STOPPED = "rolled_back", "rollback_refused", "stopped"
#: What becomes of landings a boot broke (``governance.landing_quarantine``).
SET_ASIDE = "set aside until /landings approve"


# -- the record ------------------------------------------------------------------------------------------

def write_record(where: Any, payload: Dict[str, Any]) -> Path:
    """Write *payload* (private, whole). Raises ``OSError``."""
    target = Path(where)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(target.parent), prefix=target.name + ".", suffix=".part")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump({"v": VERSION, **payload}, out)
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


def read_record(where: Any) -> Optional[Dict[str, Any]]:
    """The record, or None: none there, another version, or not one."""
    try:
        found = json.loads(Path(where).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(found, dict) or found.get("v") != VERSION or isinstance(found.get("v"), bool):
        return None
    return found


def amend(where: Any, **changes: Any) -> Optional[Dict[str, Any]]:
    """The record with *changes* written into it; None when there is none."""
    found = read_record(where)
    if found is None:
        return None
    found.update(changes)
    write_record(where, {k: v for k, v in found.items() if k != "v"})
    return found


# -- the way back ----------------------------------------------------------------------------------------

def _git(root: Path, *args: str) -> Tuple[int, str]:
    done = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)
    return done.returncode, (done.stdout if done.returncode == 0 else done.stderr).strip()


def roll_back_to(root: Any, *, target: str, good: str, tip: str,
                 git: Callable[..., Tuple[int, str]] = _git) -> Tuple[bool, str]:
    """Return *target* to *good* (module docstring, THE WAY BACK).
    ``(done, what was done or why not)``. NEVER raises."""
    try:
        where = Path(os.path.realpath(str(root)))
        code, now = git(where, "rev-parse", "--verify", f"refs/heads/{target}")
        if code != 0:
            return False, f"the target {target!r} cannot be read"
        if now == good:
            return True, f"{target} is already at its last known good {good[:12]}"
        if now != tip:
            return False, (f"{target} has moved since the apply (it is at {now[:12]}, the apply left it at "
                           f"{tip[:12]}); what was committed since is not thrown away")
        code, head = git(where, "symbolic-ref", "--short", "HEAD")
        if code != 0 or head != target:
            return False, f"this checkout is on {head if code == 0 and head else 'no branch'}, not {target}"
        code, out = git(where, "reset", "--keep", good)
        if code != 0:
            return False, f"git would not move {target} ({out[:200]})"
        return True, (f"{target} is back at its last known good {good[:12]}; what was applied is still on its "
                      "branch")
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


# -- waiting ---------------------------------------------------------------------------------------------

def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _settled(where: Any) -> bool:
    found = read_record(where)
    return bool(found and found.get("settled") is True)


def _never(_where: Any) -> bool:
    return False


def wait(pid: int, where: Any, window_s: float, *, clock: Callable[[], float] = time.monotonic,
         settled: Callable[[Any], bool] = _settled) -> str:
    """Wait for the kernel *pid* to say it settled (in the record *where*),
    to be gone, or for *window_s* to pass: ``settled`` | ``exited`` |
    ``not_settled`` (module docstring). Woken by the system (kqueue: the
    process's exit, the record's folder changing); where there is no kqueue,
    by ``select`` on a pidfd, else at the window's end and once per second
    as the last resort."""
    deadline = clock() + float(window_s)
    folder = Path(where).parent
    if settled(where):
        return SETTLED
    if not _alive(pid):
        return EXITED
    queue: Any = None
    watched: List[int] = []
    pidfd = -1
    try:
        if hasattr(select, "kqueue"):
            queue = select.kqueue()
            events = [select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                    fflags=select.KQ_NOTE_EXIT)]
            try:
                fd = os.open(str(folder), os.O_RDONLY)
                watched.append(fd)
                events.append(select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                            fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_ATTRIB))
            except OSError:
                pass
            try:
                queue.control(events, 0, 0)
            except ProcessLookupError:
                return SETTLED if settled(where) else EXITED
        elif hasattr(os, "pidfd_open"):
            try:
                pidfd = os.pidfd_open(pid)
            except OSError:
                pidfd = -1
        while True:
            if settled(where):
                return SETTLED
            if not _alive(pid):
                return SETTLED if settled(where) else EXITED
            left = deadline - clock()
            if left <= 0:
                return TIMED_OUT
            if queue is not None:
                # The exit EVENT is the fact. A process that has exited and
                # not yet been collected by its parent still answers a signal
                # probe (it is a zombie), so asking "is it alive?" afterwards
                # would wait out the whole window on a kernel that is gone.
                for event in queue.control(None, 8, left):
                    if event.filter == select.KQ_FILTER_PROC and event.fflags & select.KQ_NOTE_EXIT:
                        return SETTLED if settled(where) else EXITED
            elif pidfd >= 0:
                readable, _, _ = select.select([pidfd], [], [], left)
                if readable:                                  # a pidfd becomes readable when its process exits
                    return SETTLED if settled(where) else EXITED
            else:
                time.sleep(min(left, 1.0))
    finally:
        for fd in watched:
            try:
                os.close(fd)
            except OSError:
                pass
        if pidfd >= 0:
            try:
                os.close(pidfd)
            except OSError:
                pass
        if queue is not None:
            queue.close()


# -- the witness -----------------------------------------------------------------------------------------

def _asked(where: Any) -> bool:
    found = read_record(where)
    return bool(found and found.get("asked") is True)


def _gone(asked: bool, when: str, done: bool, how: str) -> Tuple[str, str]:
    """The verdict on a kernel that is gone, and what is said of it."""
    if asked:
        return STOPPED, (f"the kernel was asked to stop {when}; "
                         + (f"{how}, and is applied again at the next restart" if done else f"it was not put back: {how}"))
    if done:
        return ROLLED_BACK, f"the kernel stopped {when}; {how}, {SET_ASIDE}"
    return REFUSED, f"the kernel stopped {when}; it was NOT put back: {how}"


def judge(where: Any, *, wait_for: Callable[..., str] = wait,
          back: Callable[..., Tuple[bool, str]] = roll_back_to, wall: Callable[[], float] = time.time) -> str:
    """Watch the boot the record *where* describes, and write the verdict
    into it. Returns the verdict ("" when there is no record to judge)."""
    found = read_record(where)
    if found is None:
        return ""
    try:
        pid, window = int(found["pid"]), float(found["window_s"])
        root, target, good, tip = str(found["root"]), str(found["target"]), str(found["good"]), str(found["tip"])
    except (KeyError, TypeError, ValueError):
        return ""
    outcome, when = wait_for(pid, where, window), "before it had come up on the applied code"
    held = float(found.get("hold_s") or 0.0)
    if outcome == SETTLED and held > 0 and wait_for(pid, where, held, settled=_never) == EXITED and not _asked(where):
        outcome, when = EXITED, f"by itself within {held:g} s of coming up on the applied code"
    if outcome == SETTLED:
        verdict, said = SETTLED, "the kernel came up on the applied code"
    elif outcome == EXITED:
        done, how = back(root, target=target, good=good, tip=tip)
        verdict, said = _gone(_asked(where), when, done, how)
    else:
        verdict = TIMED_OUT
        said = (f"the kernel had not come up on the applied code after {window:g} s; it is still running, so "
                "nothing was changed under it (stop JARVIS and run `landing_apply rollback` to go back)")
    amend(where, verdict=verdict, said=said, judged_at=round(wall(), 3))
    return verdict


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        sys.stderr.write("usage: landing_boot_watch.py <record>\n")
        return 2
    return 0 if judge(args[0]) else 1


if __name__ == "__main__":
    sys.exit(main())
