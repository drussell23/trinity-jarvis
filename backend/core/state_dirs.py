"""state_dirs - where everything JARVIS keeps lives: one answer, per machine, every time.

WHY
---
On 2026-11-19, 819 lines across the repo built ``~/.jarvis`` themselves.
Three variables each claimed to name the state folder (``JARVIS_HOME``,
``JARVIS_DATA_DIR``, ``JARVIS_STATE_DIR``), and the last meant six different
folders across its 19 readers:
- O+V's checkout ``.jarvis``
- ``~/.jarvis``
- ``~/.jarvis/state``
- ``~/.jarvis/hub_state``
- ``~/.jarvis/coordination``
- ``/tmp/jarvis``

O+V wrote it into the process environment when ``~/.jarvis`` was not
writable, and every reader started after that inherited O+V's meaning
(``docs/architecture/desktop_distribution.md`` §3, §6.1). A downloadable
JARVIS cannot ship like that: the product, the user's data and the
developer's workspace were one folder.

WHAT
----
:class:`StateDirs` -- frozen, validated -- names the six folders JARVIS writes
to, by their meaning:

    config_dir   settings and the layout record below
    data_dir     the user's own state: voice memory, voiceprint, learning
    cache_dir    anything that can be made again
    models_dir   downloaded models (re-downloadable, but large and costly)
    log_dir      exactly ``host_platform.log_dir()``
    runtime_dir  locks, sockets, PID records (``runtime_dir / "locks"`` is
                 the lock folder)

LAYOUTS
-------
Each layout has a kind, which also says why it was chosen:

    explicit   ``JARVIS_HOME`` names a single-folder root
    adopted    an existing ``~/.jarvis`` that holds real JARVIS state is used
               IN PLACE: nothing is moved or copied
    standard   this OS's conventions (``host_platform.os_dirs``)

A single-folder root R keeps today's shape exactly: config ``R/config``,
data ``R``, cache ``R/cache``, models ``R/models``, runtime ``R`` (so locks
stay in ``R/locks``). Logs are ``host_platform.log_dir()`` in every layout.

Each folder can also be named on its own, and that name beats the layout:
``JARVIS_CONFIG_DIR``, ``JARVIS_DATA_DIR``, ``JARVIS_CACHE_DIR``,
``JARVIS_MODELS_DIR``, ``JARVIS_RUNTIME_DIR``, ``JARVIS_LOG_DIR``.
Every variable has exactly one meaning:
- ``JARVIS_HOME`` is the root of a single-folder layout.
- ``JARVIS_OV_STATE_DIR`` names the developer workspace: O+V's own
  (developer-profile) checkout state, never the user's. It is not one of the
  roles; :func:`workspace_dir` is the one place it is read.
- ``JARVIS_STATE_DIR`` is RETIRED: it meant six things. Set, it is reported,
  never followed.

ONE ROOT PER MACHINE, ACROSS REBOOTS
------------------------------------
The first decision is PINNED in a layout record
(``<os config>/layout.json``, or ``JARVIS_LAYOUT_FILE``), and every later
process -- the kernel, its children, a CLI -- reads the same answer.
Without the pin, a fresh machine would split its state:
1. It starts "standard".
2. Code not yet moved onto this module writes ``~/.jarvis/voice_memory``.
3. The next process finds that state and adopts ``~/.jarvis`` instead.

So:
- **Adoption needs evidence.** A folder that merely exists is not state:
  legacy code ``mkdir``s ``~/.jarvis`` on import. Adoption requires at least
  one of :data:`ADOPTION_MARKERS` as a non-empty regular file.
- **A pin is followed, not re-decided.** A pinned root that has vanished is
  recreated where it was pinned (and said). State that later appears in
  ``~/.jarvis`` on a machine pinned "standard" is reported once, never
  silently adopted.
- **A corrupt record** is set aside (``layout.json.corrupt-<time>``), never
  overwritten; the layout is decided again and pinned.
- **An explicit layout** (``JARVIS_HOME``) is never pinned: it is the
  caller's, every time.
- **The record is written atomically and exclusively.** Two first-boot
  processes racing each create the record with ``os.link`` (create-if-absent);
  the loser reads the winner's record.

SAFETY
------
Folders this module creates are owner-only (0700), every component it makes.
A folder that already exists is never re-moded: it is the user's. Each
folder is resolved through its symlinks once (``Path.resolve``). It is
refused, and a per-user temporary folder used instead (and said), when:
- it is a symlink loop,
- it is owned by another user,
- it cannot be written.

Resolving never creates a folder; only :meth:`StateDirs.ensure` does. The
one write at resolve time is the first pin, which is the point of it.

Standard library only (plus ``host_platform``, also stdlib), so the
supervisor can use it before any third-party import. NEVER raises at
resolve time.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger("JARVIS.StateDirs")

SCHEMA = "jarvis.state_layout.1"
ROLES = ("config", "data", "cache", "models", "log", "runtime")
#: The variable that names each folder on its own (``log``: host_platform's).
ROLE_ENV = {"config": "JARVIS_CONFIG_DIR", "data": "JARVIS_DATA_DIR", "cache": "JARVIS_CACHE_DIR",
            "models": "JARVIS_MODELS_DIR", "runtime": "JARVIS_RUNTIME_DIR", "log": "JARVIS_LOG_DIR"}
HOME_ENV = "JARVIS_HOME"
LAYOUT_FILE_ENV = "JARVIS_LAYOUT_FILE"
RETIRED_ENV = {"JARVIS_LOCKS_DIR": "the kernel config alone read it, so it split the kernel's lock folder from "
                                   "everyone else's; the lock folder is runtime/locks, set JARVIS_RUNTIME_DIR",
               "JARVIS_STATE_DIR": "it named six different folders; set JARVIS_DATA_DIR (the user's state), "
                                   "JARVIS_RUNTIME_DIR, or JARVIS_OV_STATE_DIR (O+V's checkout state)"}

EXPLICIT, ADOPTED, STANDARD = "explicit", "adopted", "standard"

#: What counts as real JARVIS state in a ``~/.jarvis`` (any one). A file
#: marker is a non-empty regular file. A folder marker (ending ``/``) is a
#: folder holding at least one non-empty regular file anywhere beneath it:
#: O+V's state, which on a host that runs only O+V (the WSL soak host) is
#: the only state there is. A folder that merely exists, or holds only
#: empty folders and files, is not state.
ADOPTION_MARKERS = (
    "voice_memory/memory.db",
    "voiceprint/voiceprint_ledger.jsonl",
    "learning/jarvis_learning.db",
    "jarvis_learning.db",
    "venv/pyvenv.cfg",
    "models/audiod/audiod_models.lock.json",
    "experiences.db",
    "test_execution_ledger.jsonl",
    "ouroboros/",
    "commit_authority/",
)
#: How many entries a folder marker's search may look at before it gives up
#: on that marker (``JARVIS_ADOPTION_SCAN_LIMIT``): evidence is one file, and
#: a huge folder of empty ones must not stall a boot.
SCAN_LIMIT_ENV = "JARVIS_ADOPTION_SCAN_LIMIT"
_DEFAULT_SCAN_LIMIT = 20000


class StateDirError(RuntimeError):
    """A folder could not be made safely: what and why."""


def _host_platform() -> Any:
    """``backend.core.host_platform``, under whichever name this process can
    import it (only ``backend/`` on ``sys.path`` makes it ``core.host_platform``)."""
    try:
        from backend.core import host_platform
    except ModuleNotFoundError:
        from core import host_platform  # type: ignore[no-redef]
    return host_platform


def _legacy_root(home: Path) -> Path:
    """The single-folder root JARVIS has always used. The one place it is
    named: every other module asks :func:`get`."""
    return home / ".jarvis"


def _uid() -> Optional[int]:
    return os.geteuid() if hasattr(os, "geteuid") else None


def _fallback_root() -> Path:
    _per_user_temp = _host_platform()._per_user_temp

    return _per_user_temp()


# -- path safety --------------------------------------------------------------------------------

def _resolved(path: Path) -> Tuple[Optional[Path], str]:
    """*path* made absolute and resolved through its symlinks, or None with
    why (a loop, an unreadable component)."""
    try:
        return Path(os.path.expanduser(str(path))).resolve(), ""
    except RuntimeError as exc:                 # "Symlink loop from ..."
        return None, f"symlink loop ({exc})"
    except OSError as exc:
        return None, f"cannot be resolved ({exc})"


def _nearest_existing(path: Path) -> Path:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return probe


def _unsafe(path: Path) -> str:
    """Why *path* (resolved) must not hold JARVIS's state, or ''. Read-only:
    the path or its nearest existing ancestor must be a folder this user owns
    and may write."""
    existing = _nearest_existing(path)
    try:
        info = existing.stat()
    except OSError as exc:
        return f"cannot be inspected ({exc})"
    if not stat.S_ISDIR(info.st_mode):
        return f"{existing} is not a folder"
    uid = _uid()
    if existing == path and uid is not None and info.st_uid != uid:
        return f"it is owned by another user (uid {info.st_uid})"
    if not os.access(str(existing), os.W_OK | os.X_OK):
        return f"{existing} cannot be written by this user"
    return ""


# -- the layout record (the pin) -----------------------------------------------------------------

def _record_path(env: Mapping[str, str], platform: Optional[str]) -> Path:
    explicit = (env.get(LAYOUT_FILE_ENV) or "").strip()
    if explicit:
        return Path(os.path.expanduser(explicit))
    os_dirs = _host_platform().os_dirs

    return os_dirs(platform).config / "layout.json"


def _read_record(path: Path) -> Tuple[Optional[Dict[str, Any]], str]:
    """(record, problem): (None, '') when there is none; (None, why) when it
    is unreadable or invalid."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, ""
    except OSError as exc:
        return None, f"unreadable ({exc})"
    try:
        record = json.loads(text)
    except ValueError as exc:
        return None, f"not valid JSON ({exc})"
    if not isinstance(record, dict) or record.get("schema") != SCHEMA:
        return None, "not a layout record of this schema"
    if record.get("layout") not in (ADOPTED, STANDARD):
        return None, f"unknown layout {record.get('layout')!r}"
    if record["layout"] == ADOPTED and not os.path.isabs(str(record.get("root") or "")):
        return None, "an adopted layout without an absolute root"
    return record, ""


def _make_private_dirs(path: Path) -> None:
    """Create *path* and every missing parent, each 0700. Existing folders
    are left as they are."""
    missing: List[Path] = []
    probe = path
    while not probe.exists():
        missing.append(probe)
        if probe.parent == probe:
            break
        probe = probe.parent
    for folder in reversed(missing):
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            pass
        if hasattr(os, "chmod"):
            os.chmod(folder, 0o700)             # mkdir's mode is masked by the umask


def private_dir(path: Path) -> Path:
    """*path* as a folder only its owner can enter: created 0700 with every
    missing parent (:func:`_make_private_dirs`), and an existing one narrowed
    to 0700. Returns *path*."""
    path = Path(path)
    _make_private_dirs(path)
    if hasattr(os, "chmod"):
        os.chmod(path, 0o700)
    return path


def private_file(path: Path) -> Path:
    """*path* as a file only its owner can read: created empty at 0600 from
    its first byte when absent (an exclusive create, never a world-readable
    moment), an existing one narrowed to 0600. Returns *path*."""
    path = Path(path)
    try:
        os.close(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        pass
    if hasattr(os, "chmod"):
        os.chmod(path, 0o600)
    return path


def owned_privately(st: os.stat_result) -> bool:
    """Whether a file's ``stat`` shows what :func:`private_file` makes: a
    regular file of this user that no one else can read or write. Windows
    keeps no such bits, so there an existing regular file passes."""
    if not stat.S_ISREG(st.st_mode):
        return False
    if os.name == "nt":
        return True
    return st.st_uid == os.getuid() and not st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)


def _json_or_none(path: Path) -> Any:
    """*path*'s JSON value; None when the file is absent or is not JSON."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def atomic_update_json(path: Path, mutate: Callable[[Any], Any], *,
                       timeout_s: Optional[float] = None) -> Any:
    """Change the JSON file *path* as one step for every thread and process.

    Under one lock (in-process, then ``flock`` on a sibling ``.lock``) the
    latest value is read (None when absent or not JSON), ``mutate`` returns
    the new one, and it is written whole: a unique 0600 temporary file,
    synced, then put in place (``durable_io.atomic_write_text``). Two
    writers never lose each other's change. The folder is made private.
    Returns the new value. A lock not had within *timeout_s* raises
    :class:`StateDirError` and nothing is written; ``mutate``'s own
    exception is raised as it is, with nothing written. BLOCKS: never on
    the event loop."""
    from backend.core.ouroboros.governance import durable_io
    from backend.core.ouroboros.governance.cross_process_jsonl import flock_critical_section
    path = Path(path)
    private_dir(path.parent)
    with flock_critical_section(path, timeout_s=timeout_s) as held:
        if not held:
            raise StateDirError(f"{path} is locked by another writer; nothing was written")
        value = mutate(_json_or_none(path))
        durable_io.atomic_write_text(path, json.dumps(value, sort_keys=True, indent=1))
    return value


def _write_record(path: Path, record: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    """Create the record if none exists (atomically: written whole to a
    private temporary file, then linked into place, which fails if another
    process got there first). (the record in force, problem)."""
    try:
        _make_private_dirs(path.parent)
        fd, tmp = tempfile.mkstemp(prefix=".layout-", suffix=".tmp", dir=str(path.parent))
    except OSError as exc:
        return None, f"cannot be written ({exc})"
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        try:
            os.link(tmp, path)                  # create-if-absent, whole
        except FileExistsError:
            winner, problem = _read_record(path)
            return winner, problem or ""
        except (AttributeError, NotImplementedError, PermissionError, OSError):
            # A filesystem without hard links: exclusive create instead.
            try:
                exclusive = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                winner, problem = _read_record(path)
                return winner, problem or ""
            with os.fdopen(exclusive, "w", encoding="utf-8") as fh:
                fh.write(Path(tmp).read_text(encoding="utf-8"))
                fh.flush()
                os.fsync(fh.fileno())
        return record, ""
    except OSError as exc:
        return None, f"cannot be written ({exc})"
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _set_aside(path: Path, now: float) -> str:
    aside = path.with_name(f"{path.name}.corrupt-{int(now)}")
    try:
        os.replace(path, aside)
        return str(aside)
    except OSError:
        return ""


# -- evidence ----------------------------------------------------------------------------------

def _scan_limit() -> int:
    try:
        return max(1, int(os.environ.get(SCAN_LIMIT_ENV) or _DEFAULT_SCAN_LIMIT))
    except ValueError:
        return _DEFAULT_SCAN_LIMIT


def _holds_a_file(folder: Path, limit: int) -> bool:
    """Is there a non-empty regular file anywhere beneath *folder*? Stops at
    the first, or after *limit* entries. Symlinks are not followed."""
    seen = 0
    try:
        for current, dirs, files in os.walk(folder, followlinks=False):
            for name in files:
                seen += 1
                try:
                    info = os.lstat(os.path.join(current, name))
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_size > 0:
                    return True
            seen += len(dirs)
            if seen >= limit:
                return False
    except OSError:
        return False
    return False


def adoption_evidence(root: Path) -> List[str]:
    """The :data:`ADOPTION_MARKERS` present in *root*: a file marker as a
    non-empty regular file, a folder marker as a folder holding one."""
    found: List[str] = []
    limit = _scan_limit()
    for marker in ADOPTION_MARKERS:
        candidate = root / marker
        if marker.endswith("/"):
            if candidate.is_dir() and not candidate.is_symlink() and _holds_a_file(candidate, limit):
                found.append(marker)
            continue
        try:
            info = candidate.stat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_size > 0:
            found.append(marker)
    return found


# -- the layout --------------------------------------------------------------------------------

def _single_folder(root: Path) -> Dict[str, Path]:
    return {"config": root / "config", "data": root, "cache": root / "cache",
            "models": root / "models", "runtime": root}


def _standard(platform: Optional[str]) -> Dict[str, Path]:
    os_dirs = _host_platform().os_dirs

    d = os_dirs(platform)
    return {"config": d.config, "data": d.data, "cache": d.cache, "models": d.models, "runtime": d.runtime}


@dataclass(frozen=True)
class StateDirs:
    """Where JARVIS keeps everything on this machine (module docstring)."""

    config_dir: Path
    data_dir: Path
    cache_dir: Path
    models_dir: Path
    log_dir: Path
    runtime_dir: Path
    layout: str
    root: Optional[Path]
    why: str
    record: Optional[Path] = None
    notes: Tuple[str, ...] = field(default_factory=tuple)
    #: The roles whose folder could not be used and fell back to a per-user
    #: temporary folder for this process.
    fallbacks: Tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.layout not in (EXPLICIT, ADOPTED, STANDARD):
            raise ValueError(f"unknown layout {self.layout!r}")
        for role in ROLES:
            value = getattr(self, f"{role}_dir")
            if not isinstance(value, Path) or not value.is_absolute():
                raise ValueError(f"{role}_dir must be an absolute path, not {value!r}")
            if "\x00" in str(value):
                raise ValueError(f"{role}_dir contains a NUL byte")
            if value == Path(value.anchor):
                raise ValueError(f"{role}_dir must not be a filesystem root ({value})")

    def path(self, role: str) -> Path:
        if role not in ROLES:
            raise KeyError(f"unknown role {role!r}; one of {', '.join(ROLES)}")
        return getattr(self, f"{role}_dir")

    @property
    def locks_dir(self) -> Path:
        return self.runtime_dir / "locks"

    def ensure(self, role: str, *parts: str) -> Path:
        """``<role>/<parts...>``, made if missing (every component created
        0700) and checked: a folder, owned by this user. Returns it. Raises
        :class:`StateDirError` saying why when it cannot be made safely."""
        target = self.path(role).joinpath(*parts) if parts else self.path(role)
        if any(part in ("..", "") or os.path.isabs(part) for part in parts):
            raise StateDirError(f"{target}: a part may not be absolute, empty or '..'")
        try:
            _make_private_dirs(target)
        except OSError as exc:
            raise StateDirError(f"{target} could not be made ({exc})") from exc
        problem = _unsafe(target)
        if problem:
            raise StateDirError(f"{target}: {problem}")
        return target

    def describe(self) -> Dict[str, Any]:
        """For status: every folder, the layout and why."""
        out: Dict[str, Any] = {f"{role}_dir": str(self.path(role)) for role in ROLES}
        out.update(layout=self.layout, root=str(self.root) if self.root else None, why=self.why,
                   record=str(self.record) if self.record else None, notes=list(self.notes),
                   fallbacks=list(self.fallbacks))
        return out


def resolve(env: Optional[Mapping[str, str]] = None, *, home: Optional[Path] = None,
            platform: Optional[str] = None, clock: Callable[[], float] = time.time) -> StateDirs:
    """Decide the layout (module docstring). Pure apart from reading the
    filesystem and writing the first pin. NEVER raises."""
    env = os.environ if env is None else env
    home = home or Path.home()
    notes: List[str] = []
    for name, why in RETIRED_ENV.items():
        if (env.get(name) or "").strip():
            notes.append(f"{name} is set and is not followed: {why}")

    record_path: Optional[Path] = None
    explicit_home = (env.get(HOME_ENV) or "").strip()
    if explicit_home:
        layout, root, why = EXPLICIT, Path(os.path.expanduser(explicit_home)), f"{HOME_ENV} names it"
        roles = _single_folder(root)
    else:
        record_path = _record_path(env, platform)
        record, problem = _read_record(record_path)
        if problem and record_path.exists() and "unreadable" not in problem:
            aside = _set_aside(record_path, clock())
            notes.append(f"the layout record {record_path} was {problem}; set aside"
                         + (f" as {aside}" if aside else "") + " and decided again")
        elif problem:
            notes.append(f"the layout record {record_path} is {problem}: decided for this process only")
        legacy = _legacy_root(home)
        if record is None:
            evidence = adoption_evidence(legacy)
            if evidence:
                decided = {"schema": SCHEMA, "layout": ADOPTED, "root": str(legacy), "evidence": evidence}
            else:
                decided = {"schema": SCHEMA, "layout": STANDARD, "root": None, "evidence": []}
            decided["decided_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(clock()))
            # Create-if-absent: an existing record (unreadable, or another
            # process's first) is never replaced.
            pinned, write_problem = _write_record(record_path, decided)
            if write_problem and not problem:
                notes.append(f"the layout could not be pinned at {record_path}: {write_problem}")
            record = pinned or decided
        if record["layout"] == ADOPTED:
            root = Path(str(record["root"]))
            layout, roles = ADOPTED, _single_folder(root)
            why = (f"{root} holds this machine's JARVIS state "
                   f"({', '.join(record.get('evidence') or []) or 'pinned'}) and is used where it is")
            if not root.exists():
                notes.append(f"the pinned data root {root} is missing: it is used where it was pinned "
                             "(any state it held is not there)")
        else:
            layout, root, roles = STANDARD, None, _standard(platform)
            why = "this OS's conventions (no existing JARVIS state was found when this machine was set up)"
            stray = adoption_evidence(legacy)
            if stray:
                notes.append(f"{legacy} holds JARVIS state ({', '.join(stray)}) but this machine's layout is "
                             f"pinned standard: that state is not used (pinned in {record_path})")

    log_dir = _host_platform().log_dir

    roles["log"] = log_dir()
    for role, name in ROLE_ENV.items():
        named = (env.get(name) or "").strip()
        if named and role != "log":
            roles[role] = Path(os.path.expanduser(named))

    final: Dict[str, Path] = {}
    fell_back: List[str] = []
    for role in ROLES:
        candidate, loop = _resolved(roles[role])
        problem = loop if candidate is None else _unsafe(candidate)
        if candidate is None or problem:
            fallback = _fallback_root() / role
            notes.append(f"the {role} folder {roles[role]} {problem or 'cannot be resolved'}: "
                         f"using {fallback} for this process")
            final[role] = fallback
            fell_back.append(role)
        else:
            final[role] = candidate
    try:
        return StateDirs(config_dir=final["config"], data_dir=final["data"], cache_dir=final["cache"],
                         models_dir=final["models"], log_dir=final["log"], runtime_dir=final["runtime"],
                         layout=layout, root=root.resolve() if root is not None and root.exists() else root,
                         why=why, record=record_path, notes=tuple(notes), fallbacks=tuple(fell_back))
    except ValueError as exc:                   # a value that cannot be a folder at all
        fallback = _fallback_root()
        notes.append(f"the layout was invalid ({exc}): every folder is under {fallback} for this process")
        return StateDirs(config_dir=fallback / "config", data_dir=fallback / "data", cache_dir=fallback / "cache",
                         models_dir=fallback / "models", log_dir=fallback / "logs", runtime_dir=fallback / "runtime",
                         layout=layout, root=None, why=why, record=record_path, notes=tuple(notes),
                         fallbacks=ROLES)


_current: Optional[StateDirs] = None
_lock = threading.Lock()


def peek(env: Optional[Mapping[str, str]] = None, *, home: Optional[Path] = None,
         platform: Optional[str] = None) -> Optional[StateDirs]:
    """The layout this machine has ALREADY decided, read without writing
    anything: an explicit ``JARVIS_HOME`` (never pinned), else the pinned
    record when it exists and reads cleanly. None when deciding would mean
    writing the first pin (or setting a damaged record aside) -- for a caller
    that may only look, like a test session asking where this machine keeps
    its shared build cache. NEVER raises."""
    env = os.environ if env is None else env
    try:
        if not (env.get(HOME_ENV) or "").strip():
            record, problem = _read_record(_record_path(env, platform))
            if record is None or problem:
                return None
        return resolve(env, home=home, platform=platform)
    except Exception:  # noqa: BLE001 -- a look that cannot answer says so
        return None


def get() -> StateDirs:
    """This process's layout: decided once, then the same answer. Its notes
    are logged once, when it is decided."""
    global _current
    if _current is None:
        with _lock:
            if _current is None:
                _current = resolve()
                logger.info("[StateDirs] %s layout: data %s (%s)", _current.layout, _current.data_dir, _current.why)
                for note in _current.notes:
                    logger.warning("[StateDirs] %s", note)
    return _current


def reset_for_tests() -> None:
    global _current
    with _lock:
        _current = None


__all__ = ["peek", "atomic_update_json", "ADOPTED", "ADOPTION_MARKERS", "EXPLICIT", "ROLES", "STANDARD", "StateDirError", "StateDirs",
           "adoption_evidence", "get", "owned_privately", "private_dir", "private_file", "reset_for_tests", "resolve", "shell_exports", "env_lines", "publish", "published_path", "venv_dir", "workspace", "workspace_dir", "workspace_root", "checkout_path", "workspace_here", "WORKSPACE_ENV", "WORKSPACE_NAME", "WORKSPACE_REDIRECT_ENV", "main"]


# ---------------------------------------------------------------------------
# For programs that cannot import this module: shell scripts
# ---------------------------------------------------------------------------

#: What the layout is exported as, beside the folders.
LAYOUT_EXPORT = "JARVIS_STATE_LAYOUT"


def shell_exports(dirs: "StateDirs") -> str:
    """*dirs* as POSIX ``export`` lines, one per role under its own variable
    (:data:`ROLE_ENV`) plus the layout: every value ``shlex``-quoted, so a path
    with spaces, quotes or ``$`` reaches the shell exactly. Pure."""
    import shlex
    lines = [f"export {ROLE_ENV[role]}={shlex.quote(str(dirs.path(role)))}" for role in ROLES]
    lines.append(f"export {LAYOUT_EXPORT}={shlex.quote(dirs.layout)}")
    return "\n".join(lines) + "\n"


def env_lines(dirs: "StateDirs") -> str:
    """*dirs* as plain ``NAME=value`` lines -- the environment-file format a
    CI runner's ``$GITHUB_ENV``, systemd and dotenv readers take, with no
    quoting. Such a format cannot carry a line break, so a folder whose path
    holds one is refused (ValueError) rather than split. Pure."""
    pairs = [(ROLE_ENV[role], str(dirs.path(role))) for role in ROLES] + [(LAYOUT_EXPORT, dirs.layout)]
    bad = [name for name, value in pairs if "\n" in value or "\r" in value]
    if bad:
        raise ValueError(f"cannot write {', '.join(bad)} as an environment line: the path holds a line break")
    return "".join(f"{name}={value}\n" for name, value in pairs)


#: What a running JARVIS publishes for programs that cannot ask the resolver
#: and were not told (the HUD opened from Finder, jarvis-audiod run by hand):
#: its folders, beside the layout record (``<os config>/folders.json``, or the
#: folder of ``JARVIS_LAYOUT_FILE``) -- a place found by the OS's convention
#: alone, so a reader needs none of this module's rules to find it.
PUBLISHED_NAME = "folders.json"
PUBLISHED_SCHEMA = 1


def published_path(env: Optional[Mapping[str, str]] = None, platform: Optional[str] = None) -> Path:
    """Where :func:`publish` writes: beside the layout record."""
    return _record_path(os.environ if env is None else env, platform).with_name(PUBLISHED_NAME)


def publish(dirs: Optional["StateDirs"] = None, env: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    """Write *dirs* (this process's folders) where non-Python clients look for
    them (:func:`published_path`): every role, the layout, and who wrote it.
    Written whole (a temporary file renamed over the old), private to the
    user. Returns the path, or None when it could not be written -- a client
    then falls back as it would with no record. NEVER raises."""
    try:
        dirs = dirs or get()
        path = published_path(env)
        body = {"schema": PUBLISHED_SCHEMA, "layout": dirs.layout,
                "folders": {role: str(dirs.path(role)) for role in ROLES},
                "pid": os.getpid(), "written_at": time.time()}
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{PUBLISHED_NAME}.", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(body, fh, indent=2, sort_keys=True)
                fh.write("\n")
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return path
    except Exception as exc:  # noqa: BLE001 -- publishing is a courtesy to clients
        logger.warning("[StateDirs] could not publish the folders: %s", exc)
        return None


#: Names JARVIS's Python environment, overriding the default under the data folder.
VENV_ENV = "JARVIS_VENV_DIR"


def venv_dir(env: Optional[Mapping[str, str]] = None) -> Path:
    """Where JARVIS's Python environment lives: ``JARVIS_VENV_DIR`` (``~``
    expanded), else ``<data folder>/venv``. The one rule -- the CLI's
    ``trinity_env``, the shell helpers (``--venv``) and every launcher ask it,
    so a host whose venv lives elsewhere (O+V's WSL host) declares it once."""
    raw = ((os.environ if env is None else env).get(VENV_ENV) or "").strip()
    return Path(os.path.expanduser(raw)) if raw else get().data_dir / "venv"


#: The developer workspace: O+V's checkout-scoped state (the roadmap, posture,
#: backlog, sandboxes, the per-checkout mute), developer profile only and never
#: user data (docs/architecture/desktop_distribution.md D2). Unset, it is
#: ``WORKSPACE_NAME`` relative to the folder asked about (by default the
#: working folder), as it always was. Nothing the user owns goes here.
WORKSPACE_ENV = "JARVIS_OV_STATE_DIR"
#: The workspace folder's name inside a checkout. Code that only RECOGNISES the
#: folder (skip lists, process patterns) uses this, never its own literal.
WORKSPACE_NAME = ".jarvis"
#: ``<checkout><os.pathsep><folder>``: the state of the checkout at
#: ``<checkout>`` is kept under ``<folder>`` instead, for every reader that
#: asks for that checkout's workspace -- by naming it, or by naming none and
#: standing in it. Unset, nothing moves, as it always was. It is how a test
#: session keeps the checkout it runs from out of every reader's reach with
#: one declaration instead of a variable per module -- and it moves nothing
#: for any other checkout, nor for a program working in any other folder.
WORKSPACE_REDIRECT_ENV = "JARVIS_OV_WORKSPACE_REDIRECT"


def workspace(env: Optional[Mapping[str, str]] = None) -> str:
    """The workspace as declared: ``JARVIS_OV_STATE_DIR``, else
    ``WORKSPACE_NAME`` -- relative unless it was declared absolute. NEVER raises."""
    return ((os.environ if env is None else env).get(WORKSPACE_ENV) or "").strip() or WORKSPACE_NAME


def workspace_root(env: Optional[Mapping[str, str]] = None) -> Path:
    """The checkout of a program that names none: the working folder --
    or, when ``JARVIS_OV_WORKSPACE_REDIRECT`` names the working folder as its
    checkout, the folder it gives for it (``~`` expanded). NEVER raises."""
    return _kept_for(os.getcwd(), env)


def _kept_for(checkout: os.PathLike, env: Optional[Mapping[str, str]] = None) -> Path:
    """Where the state of the checkout at *checkout* is kept: there, unless
    ``JARVIS_OV_WORKSPACE_REDIRECT`` names that checkout."""
    raw = ((os.environ if env is None else env).get(WORKSPACE_REDIRECT_ENV) or "").strip()
    named, _, folder = (part.strip() for part in raw.partition(os.pathsep))
    if named and folder and os.path.realpath(os.path.expanduser(named)) == os.path.realpath(os.fspath(checkout)):
        return Path(os.path.expanduser(folder))
    return Path(checkout)


def workspace_here(env: Optional[Mapping[str, str]] = None) -> str:
    """The workspace as a program standing in its checkout names it: the
    declared name, relative as it always was -- or its full path when this
    checkout's state is kept elsewhere. NEVER raises."""
    declared = workspace(env)
    here = Path(os.getcwd())
    return declared if _kept_for(here, env) == here else str(workspace_dir(env=env))


def checkout_path(path: os.PathLike, env: Optional[Mapping[str, str]] = None, *,
                  root: Optional[os.PathLike] = None) -> Path:
    """*path* as a file of the checkout at *root* (default: the working
    folder): an absolute one as it is, a relative one (``.jarvis/x.jsonl``)
    under wherever that checkout's state is kept. For code that names its
    state relative to "the checkout". NEVER raises; nothing is made."""
    named = Path(os.path.expanduser(os.fspath(path)))
    return named if named.is_absolute() else _kept_for(root if root is not None else os.getcwd(), env) / named


def workspace_dir(root: Optional[os.PathLike] = None, env: Optional[Mapping[str, str]] = None) -> Path:
    """The workspace folder for the checkout at ``root`` (default: the
    working folder), wherever that checkout's state is kept
    (``JARVIS_OV_WORKSPACE_REDIRECT``). An absolute ``JARVIS_OV_STATE_DIR`` is
    used as it is. NEVER raises; nothing is made."""
    declared = Path(os.path.expanduser(workspace(env)))
    if declared.is_absolute():
        return declared
    return _kept_for(root if root is not None else os.getcwd(), env) / declared


def _parser() -> "argparse.ArgumentParser":
    """The command line of :func:`main`."""
    import argparse
    ap = argparse.ArgumentParser(description="This machine's JARVIS folders, for programs that cannot import them.")
    out = ap.add_mutually_exclusive_group(required=True)
    out.add_argument("--shell", action="store_true", help="POSIX export lines (eval them)")
    out.add_argument("--env", action="store_true", help="NAME=value lines (an environment file, e.g. $GITHUB_ENV)")
    out.add_argument("--json", action="store_true", help="one JSON object: role -> path, and the layout")
    out.add_argument("--role", choices=ROLES, help="one folder's path")
    out.add_argument("--venv", action="store_true", help="JARVIS's Python environment (JARVIS_VENV_DIR, else <data>/venv)")
    out.add_argument("--workspace", nargs="?", const="", metavar="CHECKOUT",
                     help="the workspace folder of CHECKOUT (default: the working folder), as workspace_dir() names it")
    out.add_argument("--publish", action="store_true",
                     help="write the folders where native clients look (folders.json); print its path")
    ap.add_argument("--ensure", action="store_true", help="create the folder(s) first (0700)")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    """``python3 backend/core/state_dirs.py --shell | --env | --json | --role ROLE``:
    this machine's folders for a program that cannot import the resolver
    (``scripts/lib/state_dirs.sh``; a CI step appends ``--env`` to
    ``$GITHUB_ENV``, so every later step names the same folders). Read as :func:`get` decides them --
    the same rule, the same pin; ``--ensure`` also creates each folder (0700)
    as :meth:`StateDirs.ensure` does. Exit 2 on bad arguments, 1 when a
    folder cannot be made or written as asked."""
    args = _parser().parse_args(argv)
    if args.workspace is not None:
        print(workspace_dir(args.workspace or None))
        return 0
    dirs = get()
    if args.ensure:
        try:
            for role in ([args.role] if args.role else ROLES):
                dirs.ensure(role)
        except StateDirError as exc:
            print(f"state_dirs: {exc}", file=sys.stderr)
            return 1
    if args.venv:
        print(venv_dir())
        return 0
    if args.publish:
        written = publish(dirs)
        if written is None:
            return 1
        print(written)
    elif args.role:
        print(dirs.path(args.role))
    elif args.env:
        try:
            sys.stdout.write(env_lines(dirs))
        except ValueError as exc:
            print(f"state_dirs: {exc}", file=sys.stderr)
            return 1
    elif args.json:
        print(json.dumps({**{role: str(dirs.path(role)) for role in ROLES}, "layout": dirs.layout}, sort_keys=True))
    else:
        sys.stdout.write(shell_exports(dirs))
    return 0

# One module under both of its names -- ``backend.core.state_dirs`` and, where
# only ``backend/`` is on ``sys.path``, ``core.state_dirs``: one layout and one
# cache, whichever spelling imported it first (a module loaded twice would
# decide twice).
for _name in ("backend.core.state_dirs", "core.state_dirs"):
    sys.modules.setdefault(_name, sys.modules[__name__])


if __name__ == "__main__":
    # Run as a file (the shell helper): only backend/ goes on the path, so
    # host_platform resolves as ``core.host_platform`` without importing the
    # ``backend`` package (its __init__ installs process-wide guards and needs
    # the venv's packages). Everything this resolver needs is the stdlib.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.exit(main())
