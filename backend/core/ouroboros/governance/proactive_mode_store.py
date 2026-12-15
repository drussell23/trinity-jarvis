"""proactive_mode_store — the dial remembers this checkout. PRD §30.11 Q4.

"This repository is one I let run" is a standing judgement about a
particular working tree, and it is exactly the shape ``UserPreferenceMemory``
already stores for other operator judgements. It does not belong in an
environment variable, which every process inherits and no operator can see,
and it does not belong in the branch, which would carry one person's trust
decision to everyone who checks it out.

THE WORKTREE ILLUSION
---------------------
``git worktree`` gives several directories one ``.git`` backend. Keying the
dial on the git directory would make every worktree share a single position,
so an operator running ``watch`` in a review checkout would silently loosen
the moment a colleague set ``safe_auto`` in a feature worktree — two
cockpits, two intentions, one clobbered file.

So the key is the **working tree**, resolved by ``git rev-parse
--show-toplevel``, which returns the worktree path rather than the common
dir. That is worktree-correct by construction rather than by special-casing:
there is no branch here that says "if a worktree, then…", because the
question was asked in the coordinate system where the answer is already
right.

WHY DEGRADATION IS ALWAYS TO ``watch``
--------------------------------------
Every failure path here — no repository, unreadable state, read-only mount,
a file held by a zombie — ends in ephemeral ``watch``. That is the only
direction that is safe to be wrong in. Degrading to the *last known* dial
would let a filesystem fault re-arm an organism the operator had stood down;
degrading to ``safe_auto`` would let a permissions error grant autonomy.
Failing toward "narrates, initiates nothing" costs an operator one keystroke
and cannot cost them a mutation they did not sanction.

This is the one place in the codebase that deliberately fails CLOSED rather
than open. ``local_model_admission`` fails open because a broken probe must
not disable Tier 2 for a session; the dial fails closed because a broken
disk must not grant authority. The difference is which way the error points.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import asyncio
import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional, Set

logger = logging.getLogger("Ouroboros.ProactiveModeStore")

PROACTIVE_MODE_STORE_SCHEMA_VERSION: str = "proactive_mode_store.1"

STATE_FILENAME = "proactive_mode.json"


def persistence_enabled() -> bool:
    """§30.11 Q4. Default TRUE — the dial remembers this checkout."""
    return (os.environ.get("JARVIS_PROACTIVE_MODE_PERSIST", "true")
            or "").strip().lower() not in ("0", "false", "no", "off")


def first_contact_default() -> str:
    """§30.11 Q1. The rung with nothing persisted: ``watch``.

    Deliberately NOT the same thing as :func:`proactive_mode.position`'s
    parse fallback. "I cannot read this name" and "nobody has chosen yet"
    are different states, and collapsing them would make an unparseable
    string mean the operator had asked for zero-touch observation.

    ``watch`` because first contact with an unfamiliar checkout is the case
    where the organism knows least and the operator has vouched for nothing.
    §27.4.1.1 bounds a countdown to read-only work, which makes ``explore``
    defensible — but a repository the operator has not looked at should not
    spend tokens before they do.
    """
    return (os.environ.get("JARVIS_PROACTIVE_MODE_FIRST_CONTACT", "watch")
            or "watch").strip().lower()


def resolve_timeout_s() -> float:
    try:
        raw = os.environ.get("JARVIS_PROACTIVE_MODE_RESOLVE_TIMEOUT_S", "")
        return max(0.1, float(raw)) if raw.strip() else 3.0
    except (TypeError, ValueError):
        return 3.0


@dataclass(frozen=True)
class StoreLocation:
    """Where this checkout's dial lives, and whether it can be written."""

    worktree: Optional[Path]
    path: Optional[Path]
    writable: bool
    reason: str

    @property
    def persistent(self) -> bool:
        return self.path is not None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": PROACTIVE_MODE_STORE_SCHEMA_VERSION,
            "worktree": str(self.worktree) if self.worktree else None,
            "path": str(self.path) if self.path else None,
            "writable": self.writable, "reason": self.reason,
        }


async def _git_toplevel(cwd: Path) -> Optional[Path]:
    """The WORKING TREE root, or None. Async and bounded. NEVER raises.

    ``--show-toplevel`` rather than ``--git-dir`` is the whole worktree fix:
    the former is per-worktree, the latter is shared. Run as a subprocess
    off the loop with an explicit wait bound, because a git call against a
    dead network mount can hang for as long as the mount's own timeout.
    """
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "rev-parse", "--show-toplevel",
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(
            proc.communicate(), timeout=resolve_timeout_s())
    except (asyncio.TimeoutError, OSError, ValueError):
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
        return None
    if proc.returncode != 0:
        return None
    text = (out or b"").decode(errors="replace").strip()
    return Path(text) if text else None


async def locate(cwd: Optional[Path] = None) -> StoreLocation:
    """Where the dial should persist for the current context. NEVER raises.

    Outside a tracked repository the location is non-persistent, and the
    caller degrades to in-memory ``watch``. That is not an error state — a
    scratch directory has no checkout to remember a judgement about.
    """
    if not persistence_enabled():
        return StoreLocation(None, None, False, "persistence disabled")
    base = Path(cwd) if cwd else Path(
        os.environ.get("JARVIS_PROJECT_ROOT", "") or os.getcwd())
    try:
        # DRY: the execution root is the canonical seam for "which tree is
        # authoritative for mutation", and the dial governs mutation. Asking
        # a second question here would let the two disagree about which tree
        # the operator is steering.
        from backend.core.ouroboros.governance.autonomous_workspace import (
            effective_execution_root,
        )
        base = Path(effective_execution_root(base))
    except Exception:  # noqa: BLE001 — the seam is advisory for locating
        pass
    top = await _git_toplevel(base)
    if top is None:
        return StoreLocation(None, None, False, "not a git working tree")
    path = state_dirs.workspace_dir(top) / STATE_FILENAME      # wherever that checkout's state is kept
    writable, reason = await asyncio.to_thread(_probe_writable, path)
    return StoreLocation(top, path if writable else path, writable, reason)


def _probe_writable(path: Path) -> Any:
    """(writable, reason). Probes by ACTING, never by inspecting.

    ``os.access`` answers a question about permission bits, and the failures
    that matter here are not permission bits: a read-only MOUNT, a full
    disk, an immutable flag, a directory held by a zombie. The only reliable
    test of "can I write here" is a write, so the probe creates and removes
    a temp beside the target.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        probe = path.parent / f".{STATE_FILENAME}.{os.getpid()}.probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True, "writable"
    except PermissionError as exc:
        return False, f"permission denied: {exc.strerror or exc}"
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc.strerror or exc}"


PERSISTED, SESSION = "persisted", "session"
#: A session request is a controller voter named for the actor who asked.
SESSION_PREFIX = "session:"


class ProactiveModeStore:
    """Loads and saves the dial for one working tree. Thread-safe.

    Holds no dial of its own — it reads and writes a name. The controller
    remains the only thing that decides a rung, so a store that could not
    reach disk degrades the PERSISTENCE and never the authority.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._location: Optional[StoreLocation] = None
        self._degraded: str = ""
        self._writes: Set["asyncio.Task[Any]"] = set()
        self._adopted: Optional[str] = ""          # the saved rung last taken from disk ("" = never read)
        self._boot_floor: Optional[str] = None      # the rung with no saved dial, fixed once at boot

    async def hydrate(self, cwd: Optional[Path] = None) -> str:
        """The rung this checkout last recorded, or the first-contact default.

        Every failure path returns :func:`first_contact_default` — see the
        module docstring for why that direction is the only safe one.
        """
        return await self._saved(cwd) or first_contact_default()

    async def _saved(self, cwd: Optional[Path] = None) -> Optional[str]:
        """The rung this checkout saved, or None: nothing saved, cleared,
        unreadable, off the ladder, or no persistent dial at all."""
        loc = await locate(cwd)
        with self._lock:
            self._location = loc
            self._degraded = "" if loc.writable else loc.reason
        if not loc.persistent:
            logger.info(
                "[ProactiveMode] no persistent dial (%s) — first-contact "
                "default %s", loc.reason, first_contact_default())
            return None
        try:
            data = json.loads(loc.path.read_text(encoding="utf-8")) if loc.path.exists() else {}
            name = str((data or {}).get("position") or "").strip().lower()
        except (OSError, ValueError) as exc:
            # Unreadable is NOT "no preference": a corrupt file means the
            # last judgement is unknown, and an unknown judgement must not
            # be resolved in the organism's favour.
            logger.warning(
                "[ProactiveMode] dial state unreadable (%s) — falling back "
                "to %s", exc, first_contact_default())
            return None
        if not name:                                # never saved, or cleared by /trust reset
            logger.info("[ProactiveMode] no saved dial for %s -- starting at %s",
                        loc.worktree, first_contact_default())
            return None
        from backend.core.ouroboros.governance.proactive_mode import _BY_NAME
        if name not in _BY_NAME:
            logger.warning(
                "[ProactiveMode] persisted rung %r is not on the ladder — "
                "falling back to %s", name, first_contact_default())
            return None
        logger.info("[ProactiveMode] restored dial %s for %s",
                    name, loc.worktree)
        return name

    async def remember(self, position_name: str) -> bool:
        """Record the dial for this checkout. True when it reached disk.

        A failure is logged ONCE per degradation and then held, because a
        read-only mount does not heal between keystrokes and an operator
        cycling the dial should not receive one warning per press.
        """
        with self._lock:
            loc = self._location
        if loc is None:
            loc = await locate()
            with self._lock:
                self._location = loc
        if not loc.persistent or not loc.writable:
            self._note_degraded(loc.reason)
            return False
        payload = {
            "schema_version": PROACTIVE_MODE_STORE_SCHEMA_VERSION,
            "position": str(position_name),
            "worktree": str(loc.worktree),
        }
        try:
            await asyncio.to_thread(_write_atomic, loc.path, payload)
            with self._lock:
                self._degraded = ""
            return True
        except (PermissionError, OSError) as exc:
            self._note_degraded(f"{type(exc).__name__}: {exc}")
            return False

    # -- the one seam every dial change goes through -------------------------

    def set_rung(self, rung: str, *, scope: str = PERSISTED, actor: str, reason: str = "") -> Any:
        """Move the dial: ``/trust <rung>``, Shift+Tab (``/trust cycle``) and
        any later surface call this and nothing else. *scope* ``persisted``
        replaces this checkout's saved dial (and *actor*'s session request);
        ``session`` asks for *rung* in this process only, which under
        strictest-wins can tighten but never loosen a saved dial. Takes
        effect at once (the controller, then its effects); the save is
        written off the loop. Returns the EFFECTIVE rung. ValueError for a
        rung this host cannot occupy or an unknown scope."""
        from backend.core.ouroboros.governance import proactive_mode as pm
        name = str(rung or "").strip().lower()
        if name not in {p.name for p in pm.reachable()}:
            raise ValueError(f"{rung!r} is not a rung this host can occupy")
        ctl = pm.get_controller()
        if scope == SESSION:
            ctl.request(SESSION_PREFIX + actor, name)
        elif scope == PERSISTED:
            ctl.request(pm.PERSISTED_DIAL_VOTER_ID, name)
            ctl.release(SESSION_PREFIX + actor)
            self._save({"position": name, "actor": actor, "reason": reason})
        else:
            raise ValueError(f"scope is {PERSISTED!r} or {SESSION!r}, not {scope!r}")
        ctl.apply_effects()
        return ctl.effective()

    def reset(self, *, actor: str, reason: str = "") -> Any:
        """Clear the saved dial and *actor*'s session request: the dial goes
        back to where it stood at boot with nothing saved (the first-contact
        rung), the same rung a restart after this reset reads; in a process
        that never booted, to where the policy rests it. Returns the
        effective rung."""
        ctl = self._vote(None)
        ctl.release(SESSION_PREFIX + actor)
        self._save({"position": None, "actor": actor, "reason": reason or "reset"})
        ctl.apply_effects()
        return ctl.effective()

    def _save(self, fields: Dict[str, Any]) -> None:
        """Write the saved dial where :meth:`hydrate` found it. A process
        that never hydrated (no daemon boot: a test, a tool) has no saved
        dial to write, and says so rather than locating one on demand."""
        with self._lock:
            loc = self._location
        if loc is None or not loc.persistent or not loc.writable:
            self._note_degraded(loc.reason if loc is not None else "no saved dial in this process")
            return
        payload = {"schema_version": PROACTIVE_MODE_STORE_SCHEMA_VERSION, "worktree": str(loc.worktree),
                   "set_at": _now_iso(), **fields}
        with self._lock:
            self._adopted = payload["position"]     # our own write is not news when it is read back
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._write(loc.path, payload)
            return
        task = loop.create_task(asyncio.to_thread(self._write, loc.path, payload))
        self._writes.add(task)
        task.add_done_callback(self._writes.discard)

    def _write(self, path: Path, payload: Dict[str, Any]) -> bool:
        """Through ``state_dirs.atomic_update_json`` (one writer at a time
        across processes: flock; 0600; synced; put in place whole). BLOCKS."""
        try:
            state_dirs.atomic_update_json(path, lambda _old: payload, timeout_s=write_timeout_s())
            with self._lock:
                self._degraded = ""
            return True
        except Exception as exc:  # noqa: BLE001 -- the effect already holds in memory
            self._note_degraded(f"{type(exc).__name__}: {exc}")
            return False

    async def settled(self) -> None:
        """Wait for every save still being written (shutdown, tests)."""
        while self._writes:
            await asyncio.gather(*tuple(self._writes), return_exceptions=True)

    async def boot(self) -> Any:
        """At the daemon's start: fix the resting rung (the policy's floor,
        before any effect overwrites it), read the saved dial, make it a
        voter, make the effective rung true. Returns it."""
        from backend.core.ouroboros.governance import proactive_mode as pm
        ctl = pm.get_controller()
        ctl.set_resting(pm._env_position())
        saved = await self._saved()
        with self._lock:
            self._boot_floor = first_contact_default()
            self._adopted = saved
        self._vote(saved).apply_effects()
        return ctl.effective()

    def _vote(self, saved: Optional[str]) -> Any:
        """The persisted voter asks for the saved rung, else the boot floor;
        with neither (never booted) it stands down. Returns the controller."""
        from backend.core.ouroboros.governance import proactive_mode as pm
        ctl = pm.get_controller()
        with self._lock:
            rung = saved or self._boot_floor
        if rung:
            ctl.request(pm.PERSISTED_DIAL_VOTER_ID, rung)
        else:
            ctl.release(pm.PERSISTED_DIAL_VOTER_ID)
        return ctl

    async def follow(self) -> None:
        """Take a change of the saved dial made by another process (another
        cockpit, ``ov`` beside the O+V JARVIS starts) as it happens, without
        a restart: told by the kernel (``file_watch``), else by an adaptive
        look (``proactive_mode.poll_s``). Ends when cancelled. NEVER raises."""
        with self._lock:
            loc = self._location
        if loc is None or loc.path is None:
            return
        try:
            async for _ in _changes(loc.path):
                await self._adopt(loc.path)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("[ProactiveMode] the saved dial is no longer followed", exc_info=True)

    async def _adopt(self, path: Path) -> None:
        """Read the saved dial and make it the persisted voter (or none)."""
        from backend.core.ouroboros.governance import proactive_mode as pm
        raw = await asyncio.to_thread(_read_position, path)
        if raw is None:
            return                                  # absent or unreadable: nothing new to take
        name = raw or None
        with self._lock:
            if name == (self._adopted or None):
                return
            self._adopted = name
        if name is not None and name not in {p.name for p in pm.LADDER}:
            logger.warning("[ProactiveMode] saved dial %r is not on the ladder -- not taken", name)
            return
        ctl = self._vote(name)
        ctl.apply_effects()
        logger.info("[ProactiveMode] saved dial changed elsewhere: %s -- effective %s",
                    name or "cleared", ctl.effective().name)

    def _note_degraded(self, reason: str) -> None:
        with self._lock:
            first = self._degraded != reason
            self._degraded = reason
        if first:
            logger.warning(
                "[ProactiveMode] dial cannot persist (%s) — the position "
                "holds for this session and will not survive a restart",
                reason)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            loc = self._location
            degraded = self._degraded
        out = loc.to_dict() if loc else {"path": None, "writable": False}
        out["degraded"] = degraded
        out["first_contact_default"] = first_contact_default()
        return out


def _write_atomic(path: Path, payload: Dict[str, Any]) -> None:
    """Publish the dial durably. Raises for the caller to classify.

    Through ``durable_io.atomic_replace`` so a crash mid-write cannot leave
    a half-written file that the next hydrate reads as corrupt — which
    would silently reset the operator's standing judgement to ``watch``
    and look like the dial forgetting.
    """
    from backend.core.ouroboros.governance.durable_io import atomic_replace

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True),
                   encoding="utf-8")
    atomic_replace(tmp, path)



def write_timeout_s() -> float:
    """How long a save waits for another writer's lock (``proactive_mode.write_timeout_s``)."""
    return _seconds("write_timeout_s")


def shutdown_flush_timeout_s() -> float:
    """How long the daemon's stop waits for a save still being written
    (``proactive_mode.shutdown_flush_timeout_s``)."""
    return _seconds("shutdown_flush_timeout_s")


def _seconds(key: str) -> float:
    """A positive number from the policy, or ValueError: a missing tuning is
    said (the save is refused and reported), never guessed."""
    value = _dial_policy().get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"proactive_mode.{key} is not a number > 0 in the policy ({value!r})")
    return float(value)


def _dial_policy() -> Dict[str, Any]:
    try:
        from backend.core import policy_file
        return dict(policy_file.section("proactive_mode") or {})
    except Exception:  # noqa: BLE001 -- unreadable policy: every tuning is then missing, and says so
        return {}


def _now_iso() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _read_position(path: Path) -> Optional[str]:
    """The saved rung ("" when cleared), or None when absent/unreadable. BLOCKS."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return str((data or {}).get("position") or "").strip().lower()


async def _changes(path: Path) -> AsyncIterator[bool]:
    """Yield after each change of *path*: the kernel's word where it has one
    (``file_watch.follow``), else an adaptive look off the loop -- from
    ``poll_s[0]`` doubling to ``poll_s[1]`` while nothing changes. With
    neither (no kqueue and no ``proactive_mode.poll_s``) it says once that a
    dial changed elsewhere is taken at the next start, and ends."""
    from backend.core import file_watch
    if file_watch.available():
        async for changed in file_watch.follow([path]):
            yield changed
        return
    bounds = _dial_policy().get("poll_s")
    if not (isinstance(bounds, (list, tuple)) and len(bounds) == 2):
        logger.info("[ProactiveMode] no file watch here and no proactive_mode.poll_s: a dial "
                    "changed by another process is taken at the next start")
        return
    async for changed in _polled(path, float(bounds[0]), float(bounds[1])):
        yield changed


async def _polled(path: Path, low: float, high: float) -> AsyncIterator[bool]:
    seen, wait = object(), low                    # the first look always reports: a change between boot and follow is taken
    while True:
        mark = await asyncio.to_thread(_mark, path)
        if mark != seen:
            seen, wait = mark, low
            yield True
        else:
            wait = min(high, wait * 2)
        await asyncio.sleep(wait)


def _mark(path: Path) -> Any:
    try:
        st = path.stat()
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


_store: Optional[ProactiveModeStore] = None
_store_lock = threading.Lock()


def get_store() -> ProactiveModeStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = ProactiveModeStore()
        return _store


def reset_store() -> None:
    global _store
    with _store_lock:
        _store = None
