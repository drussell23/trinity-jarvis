"""kernel_runtime_identity - which kernel is running, and the code it runs.

A kernel's code is the checkout it started from, AT THE COMMIT it started
on. Modules it imports later come from whatever the checkout holds then, so
a ``git pull`` under a running kernel leaves one process running two
commits, and a command-line tool started afterwards (``enroll_voiceprint``)
runs a third against it. Nothing said so: 2026-11-29 the operator pulled
#71176 under a live kernel and only a person noticed.

This module is the ONE record of that fact (:func:`path`, private, replaced
atomically), written by the kernel once it holds the kernel lock
(:func:`boot`) and read by everything that must know:

* the git hook (``live_checkout_guard``) refuses to move the checkout a live
  kernel runs from;
* the kernel's own drift monitor (``code_drift``) says when the checkout
  moved anyway, or a loaded module changed on disk;
* a command-line tool (:func:`check_kernel_code_parity`) warns, or refuses
  to write, when its code is not the kernel's;
* ``kernel_checkout.running_from`` -- the landing path (``main_promoter``,
  ``landing_apply``) -- answers from it.

WHO IS LIVE. A record names its kernel by pid AND start time
(``process_identity.is_same_process``) and the machine's boot time: a pid a
crashed kernel left, now reused by another program, is not the kernel. A
record whose kernel is gone is simply not live (no clean-up is needed for a
correct answer). A record that cannot be understood, or a kernel whose
start time cannot be read, is UNKNOWN (:class:`IdentityUnknown`): each
caller decides what unknown costs it -- a landing holds, the git hook lets
git work and says why.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import json
import logging
import os
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

logger = logging.getLogger(__name__)

NAME = "kernel_runtime_identity.json"
#: The record's schema. A reader refuses any other.
VERSION = 1
#: Machine boot times read twice differ by rounding, never by this much.
_BOOT_TOLERANCE_S = 1.0
#: How long the one boot-time ``git status`` may take.
_STATUS_TIMEOUT_S = 10.0

READ = "read"
WRITE = "write"


class IdentityUnknown(RuntimeError):
    """There is a record, and whether its kernel is live cannot be told."""


def path() -> Path:
    return _sd.get().runtime_dir / NAME


@dataclass(frozen=True)
class Identity:
    """A kernel and the code it runs (module docstring)."""
    run: str                       # backend.core.run_id.RUN of that kernel
    pid: int
    started: float                 # the process's start time (the OS's)
    boot: float                    # the machine's boot time when it was recorded
    exe: str                       # the interpreter it runs on
    checkout_root: str             # realpath of the checkout its code runs from
    git_dir: str                   # realpath of that checkout's git dir
    boot_sha: Optional[str]        # the commit it started on
    boot_branch_ref: Optional[str]  # refs/heads/<branch>, or None: detached
    boot_dirty: Optional[bool]     # tracked files differed from that commit; None: not told
    preparation_hash: Optional[str]  # voice_preparation.current().hash at boot
    written_at: float

    def said(self) -> str:
        from backend.core.git_head import Head
        code = Head(self.boot_sha, self.boot_branch_ref).said()
        dirty = " with uncommitted changes" if self.boot_dirty else ""
        return f"JARVIS kernel PID {self.pid} runs {code}{dirty} from {self.checkout_root}"


# -- the kernel's side ----------------------------------------------------------------------------------

def _boot_time() -> Optional[float]:
    from backend.core.process_identity import machine_boot_time
    return machine_boot_time()


def _dirty(root: Path) -> Optional[bool]:
    """Do the checkout's TRACKED files differ from its commit? None when git
    cannot say. Spawns ``git`` once: at boot, off the event loop."""
    try:
        done = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                              capture_output=True, text=True, timeout=_STATUS_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(done.stdout.strip()) if done.returncode == 0 else None


def _preparation_hash() -> Optional[str]:
    try:
        from backend.voice_unlock import voice_preparation
        return voice_preparation.current().hash
    except Exception:  # noqa: BLE001 -- a build without the voice stack has no preparation
        return None


def observe(root: Any, *, pid: Optional[int] = None) -> Identity:
    """This process as the kernel running from the checkout *root*. Blocking
    (reads git's files, runs one ``git status``): call it off the loop."""
    from backend.core import git_head, process_identity
    from backend.core.run_id import RUN
    import sys

    pid = os.getpid() if pid is None else pid
    started = process_identity.process_started_at(pid)
    if started is None:
        raise IdentityUnknown(f"the start time of PID {pid} cannot be read")
    checkout = Path(os.path.realpath(str(root)))
    git_dir = git_head.git_dir_of(checkout)
    try:
        at = git_head.head(git_dir)
    except git_head.GitHeadError as exc:
        logger.warning("[KernelIdentity] the commit this kernel runs cannot be read: %s", exc)
        at = git_head.Head(None, None)
    return Identity(run=RUN, pid=pid, started=started, boot=_boot_time() or 0.0,
                    exe=os.path.realpath(sys.executable), checkout_root=str(checkout), git_dir=str(git_dir),
                    boot_sha=at.sha, boot_branch_ref=at.ref, boot_dirty=_dirty(checkout),
                    preparation_hash=_preparation_hash(), written_at=time.time())


def write_private_json(where: Path, payload: Mapping[str, Any]) -> Path:
    """Write *payload* to *where*: private (0600 from its creation --
    ``mkstemp`` creates it so, whatever the umask), on disk before it is
    named (``fsync``), and replaced atomically, so a reader sees the old
    record or the new, never half -- not even after a crash. Raises OSError."""
    where.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(where.parent), prefix=where.name + ".")
    try:
        with os.fdopen(handle, "w") as out:
            json.dump(dict(payload), out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, where)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return where


def write(identity: Identity, target: Optional[Any] = None) -> Path:
    """Record *identity* (:func:`write_private_json`). Raises OSError."""
    return write_private_json(Path(target) if target is not None else path(), {"v": VERSION, **asdict(identity)})


async def boot(root: Any, log: Optional[logging.Logger] = None) -> Optional[Identity]:
    """At kernel boot, with the kernel lock held: record what this kernel
    runs, then watch for its checkout moving under it (``code_drift``).
    Returns the identity, or None when it could not be recorded (logged;
    never a boot blocker). NEVER raises but for a cancellation."""
    from backend.core.async_offload import call_off_loop
    log = log or logger
    try:
        identity = await call_off_loop(observe, root)
        where = await call_off_loop(write, identity)
    except Exception as exc:  # noqa: BLE001 -- protection, never a boot blocker
        log.warning(f"[KernelIdentity] not recorded ({type(exc).__name__}: {exc}): git will not "
                    "refuse to move this checkout, and CLIs cannot check their code against this kernel")
        return None
    log.info(f"[KernelIdentity] {identity.said()} (recorded in {where})")
    try:
        from backend.core import code_drift
        code_drift.start(identity)
    except Exception as exc:  # noqa: BLE001
        log.warning(f"[KernelIdentity] drift monitor not started ({type(exc).__name__}: {exc})")
    return identity


# -- everyone else's side ---------------------------------------------------------------------------------

_FIELDS = tuple(f.name for f in fields(Identity))


def read(target: Optional[Any] = None) -> Optional[Identity]:
    """The record, live or not; None when there is none. Raises
    :class:`IdentityUnknown` when there is one and it cannot be understood."""
    where = Path(target) if target is not None else path()
    try:
        raw = where.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise IdentityUnknown(f"the kernel's record {where} cannot be read ({exc.strerror or exc})") from exc
    try:
        found: Mapping[str, Any] = json.loads(raw)
        version = found["v"]
        if version != VERSION or isinstance(version, bool):
            raise ValueError(f"version {version!r}; this reader knows {VERSION}")
        values: Dict[str, Any] = {name: found[name] for name in _FIELDS}
        values.update(pid=int(values["pid"]), started=float(values["started"]), boot=float(values["boot"]))
        return Identity(**values)
    except Exception as exc:  # noqa: BLE001
        raise IdentityUnknown(f"the kernel's record {where} cannot be understood ({exc})") from exc


def is_live(identity: Identity) -> bool:
    """Is the kernel *identity* names still running? Raises
    :class:`IdentityUnknown` when that cannot be told."""
    from backend.core import process_identity
    same = process_identity.is_same_process(int(identity.pid), float(identity.started))
    if same is None:
        raise IdentityUnknown(f"whether PID {identity.pid} is still the recorded kernel cannot be told")
    if not same:
        return False
    now_boot = _boot_time()
    if identity.boot and now_boot is not None and abs(now_boot - float(identity.boot)) > _BOOT_TOLERANCE_S:
        return False
    return True


def read_live(target: Optional[Any] = None) -> Optional[Identity]:
    """The record of the kernel running now, or None when no kernel is
    recorded or the recorded one is gone. Raises :class:`IdentityUnknown`
    when that cannot be told (module docstring, WHO IS LIVE)."""
    identity = read(target)
    if identity is None:
        return None
    return identity if is_live(identity) else None


# -- a command-line tool against the kernel ------------------------------------------------------------

@dataclass(frozen=True)
class Parity:
    """Whether a tool's code is the running kernel's."""
    ok: bool        # may the tool go on?
    said: str       # what to tell the person ("" when the code is the kernel's)


def _code_root() -> Path:
    """The checkout THIS process's code comes from."""
    return Path(__file__).resolve().parents[2]


def check_kernel_code_parity(mode: str = READ, *, allow_skew: bool = False,
                             target: Optional[Any] = None, code_root: Optional[Any] = None,
                             preparation_hash: Optional[Callable[[], Optional[str]]] = None) -> Parity:
    """Is this tool running the code the live kernel runs?

    Compared: the commit (the kernel's boot commit against what this tool's
    checkout has now) and the voice preparation (``voice_preparation``: a
    print prepared one way and scored another is wrong). *mode* ``read``
    warns; ``write`` refuses unless *allow_skew*. No live kernel: nothing to
    compare, ok. NEVER raises."""
    from backend.core import git_head
    if mode not in (READ, WRITE):
        raise ValueError(f"mode must be {READ!r} or {WRITE!r}, not {mode!r}")
    restart = "Restart JARVIS so it runs this checkout's code"
    override = " (or pass --allow-skew to do it anyway)" if mode == WRITE else ""
    try:
        live = read_live(target)
    except IdentityUnknown as exc:
        said = f"Cannot tell whether this tool's code is the running kernel's: {exc}."
        return Parity(mode == READ or allow_skew, said + (f" {restart}{override}." if mode == WRITE else ""))
    if live is None:
        return Parity(True, "")
    differences = []
    root = Path(code_root) if code_root is not None else _code_root()
    try:
        mine = git_head.head(git_head.git_dir_of(root))
        if live.boot_sha and mine.sha != live.boot_sha:
            differences.append(f"the kernel runs {git_head.Head(live.boot_sha, live.boot_branch_ref).said()}, "
                               f"this tool {mine.said()}")
    except git_head.GitHeadError as exc:
        differences.append(f"this tool's commit cannot be read ({exc})")
    prepared = (preparation_hash or _preparation_hash)()
    if live.preparation_hash and prepared and prepared != live.preparation_hash:
        differences.append(f"the kernel prepares voices as {live.preparation_hash}, this tool as {prepared}")
    if not differences:
        return Parity(True, "")
    said = "This tool's code is not the running kernel's: " + "; ".join(differences) + "."
    if mode == READ:
        return Parity(True, said + f" What it shows may not match what the kernel does. {restart}.")
    if allow_skew:
        return Parity(True, said + " Going on anyway (--allow-skew).")
    return Parity(False, said + f" Nothing was changed. {restart}{override}.")


__all__ = ["Identity", "IdentityUnknown", "NAME", "Parity", "READ", "VERSION", "WRITE", "boot",
           "check_kernel_code_parity", "is_live", "observe", "path", "read", "read_live", "write",
           "write_private_json"]
