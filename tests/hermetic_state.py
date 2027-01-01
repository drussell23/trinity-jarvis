"""No test changes live state: the repository's ``.jarvis`` and ``.ouroboros``, or ``~/.jarvis``.

Twice a test run left its fixtures in the operator's own state and JARVIS
then read them as facts:

* ``.jarvis/user_preferences/feedback_rejection_4b_parity.md`` and
  ``feedback_rejection_plan_plan_parity.md`` (Jul 8 and Jul 21 2026), written
  by the phase-runner parity tests' rejected approvals -- shown by ``/memory``
  as the operator's preferences on 2026-12-03;
* ``.jarvis/provider_response_cache/trajectories.jsonl`` (2026-12-03): a later
  run was served the cached ``claude-api+cache`` answer and failed.

``tests/conftest.py`` already gives every test folders of its own for what
``backend.core.state_dirs`` names and for every ``JARVIS_*`` variable whose
default is a ``.jarvis`` path. What it could not see is a path built from the
working folder or from the checkout's root with no variable to redirect it.
The old tripwire for that only REPORTED, saw only ``open()`` with a text mode
on an absolute path (so a relative ``Path(".jarvis/x")``, ``os.open``,
``mkdir``, ``os.replace``, ``unlink`` and ``sqlite3.connect`` all passed), and
was never switched to fail.

This module is that tripwire made real, in two halves:

* **In this process** (:class:`Guard`, a ``sys.audit`` hook): every call that
  would create, change or remove something under a live root is judged
  BEFORE it happens. Fail-closed (the default), it is refused there with
  :class:`RepoStatePollutionError` -- nothing is written -- and the test that
  made it fails, by name, even when the code under test swallowed the
  refusal. An audit hook sees only this interpreter, so the operator's own
  processes are never blamed on a test.
* **Outside this process** (:func:`snapshot` / :func:`changed`): a child a
  test starts is not seen by the hook, so the checkout's own live roots are
  compared before and after each test and across the session; a change is
  that test's (or the session's) failure. ``~/.jarvis`` is not compared -- the
  operator's own programs write it -- and children there are covered by the
  folders conftest hands them.

What may be written anyway is declared, each with its reason
(:class:`Allowed`): there is no pattern, and no way for a test to add one.
"""
from __future__ import annotations

import os
import re
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

STRICT, REPORT = "strict", "report"
#: ``JARVIS_TEST_STATE_TRIPWIRE``: ``strict`` (the default) refuses and fails;
#: ``report`` records and names, for surveying a tree that still has offenders.
MODE_ENV = "JARVIS_TEST_STATE_TRIPWIRE"
#: The folders inside a checkout that are live state.
REPO_STATE = (".jarvis", ".ouroboros")
#: The folder in the user's home that is live state.
HOME_STATE = ".jarvis"


class RepoStatePollutionError(PermissionError):
    """A test tried to change live state. A ``PermissionError`` on purpose:
    to the code under test the live location is simply not writable, which
    is the truth in a test run."""


@dataclass(frozen=True)
class Allowed:
    """One place under a live root that a test run may change, and why.
    ``external_only``: allowed only as a change made by ANOTHER process (the
    comparison half); this process is still refused there. ``by``: allowed
    only to calls that come through this source file, in this process (another
    process cannot be asked who is calling, so it is not allowed there)."""

    path: str
    why: str
    external_only: bool = False
    by: str = ""


@dataclass(frozen=True)
class Violation:
    path: str
    event: str
    test: str            # the test's node id, or "" outside any test
    where: str           # the nearest frames of the caller, for the fix

    def said(self) -> str:
        who = self.test or "outside any test (import or collection)"
        return f"{self.path} ({self.event}) by {who}"


def mode(env: Optional[Dict[str, str]] = None) -> str:
    """``report`` only when asked for by name; anything else is ``strict``."""
    raw = ((os.environ if env is None else env).get(MODE_ENV) or "").strip().lower()
    return REPORT if raw == REPORT else STRICT


def _real(path: Any) -> Optional[str]:
    """*path* as the file system resolves it now (relative to the working
    folder, through every link), or None for what names no path."""
    try:
        text = os.fsdecode(os.fspath(path))           # a descriptor is not a path: opened, and judged, already
        return os.path.realpath(text) if text else None
    except Exception:  # noqa: BLE001 -- what cannot be read as a path is not one
        return None


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + os.sep)


def _called_through(source: str) -> bool:
    """Whether the running call came through the file *source*."""
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_filename == source or os.path.realpath(frame.f_code.co_filename) == source:
            return True
        frame = frame.f_back
    return False


def live_roots(repo_root: Path, home: Optional[Path] = None,
               main_checkout: Optional[Path] = None) -> Tuple[str, ...]:
    """The live locations, resolved: this checkout's (a worktree is a
    checkout), the main checkout's when this is a worktree of it, and the
    home folder's."""
    found: List[str] = []
    for checkout in (repo_root, main_checkout):
        if checkout is None:
            continue
        for name in REPO_STATE:
            found.append(os.path.realpath(str(Path(checkout) / name)))
    found.append(os.path.realpath(str((home if home is not None else Path.home()) / HOME_STATE)))
    return tuple(dict.fromkeys(found))


def main_checkout_of(repo_root: Path) -> Optional[Path]:
    """The checkout this worktree belongs to, or None (not a worktree, or git
    cannot say). NEVER raises."""
    try:
        import subprocess
        out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             cwd=str(repo_root), capture_output=True, text=True, timeout=30)
        common = Path(out.stdout.strip())
        if common.name != ".git":                     # git said nothing (not a checkout), or something else
            return None
        main = common.parent.resolve()
        return None if main == Path(repo_root).resolve() else main
    except Exception:  # noqa: BLE001
        return None


#: Flags of ``os.open`` that change what is on disk.
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC

#: Audit event -> the paths it changes, each as (which argument is the path,
#: which is the open folder a relative path is taken from, or None).
_CHANGES: Dict[str, Tuple[Tuple[int, Optional[int]], ...]] = {
    "os.mkdir": ((0, 2),), "os.rmdir": ((0, 1),), "os.remove": ((0, 1),), "os.truncate": ((0, None),),
    "os.chmod": ((0, 2),), "os.chown": ((0, 3),), "os.utime": ((0, 3),),
    "os.rename": ((0, 2), (1, 3)),       # os.replace raises this too
    "os.symlink": ((1, 2),), "os.link": ((1, 3),),
    "shutil.rmtree": ((0, None),), "shutil.copyfile": ((1, None),), "shutil.copytree": ((1, None),),
    "shutil.move": ((0, None), (1, None)),
}
#: Every event the guard hears; the rest return at once (there are thousands a second).
_HEARD = frozenset({"open", "sqlite3.connect", *_CHANGES})


def _folder_of(descriptor: int) -> Optional[str]:
    """The path of an open folder, or None where the system cannot say."""
    try:
        import fcntl
        if hasattr(fcntl, "F_GETPATH"):                               # macOS
            return os.fsdecode(fcntl.fcntl(descriptor, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0]) or None
        return os.readlink(f"/proc/self/fd/{descriptor}")             # Linux
    except Exception:  # noqa: BLE001
        return None


def _from_folder(path: Any, descriptor: Any) -> Any:
    """*path* as the call means it: taken from the open folder *descriptor*
    when it is relative and one was given (``shutil.rmtree`` removes every
    entry this way: a bare ``.jarvis`` inside a test's own folder is not the
    working folder's). None when that folder cannot be named."""
    if not isinstance(descriptor, int) or descriptor < 0:
        return path
    text = os.fsdecode(os.fspath(path))
    if os.path.isabs(text):
        return path
    folder = _folder_of(descriptor)
    return None if folder is None else os.path.join(folder, text)


def changed_paths(event: str, args: Sequence[Any]) -> Tuple[Any, ...]:
    """The paths *event* would create, change or remove; ``()`` for an event
    that only reads, or is not one of these."""
    try:
        if event == "open":
            path, how = args[0], args[1]
            if isinstance(how, str):
                return (path,) if any(c in how for c in "wax+") else ()
            flags = args[2] if len(args) > 2 else 0
            return (path,) if isinstance(flags, int) and flags & _WRITE_FLAGS else ()
        if event == "sqlite3.connect":
            database = args[0]
            text = os.fsdecode(database) if isinstance(database, (bytes, os.PathLike)) else str(database)
            if text == ":memory:" or (text.startswith("file:") and "mode=ro" in text):
                return ()
            return (text[5:].split("?", 1)[0],) if text.startswith("file:") else (text,)
        which = _CHANGES.get(event)
        if which is None:
            return ()
        named = (_from_folder(args[i], args[d] if d is not None and d < len(args) else None)
                 for i, d in which if i < len(args))
        return tuple(path for path in named if path is not None)
    except Exception:  # noqa: BLE001 -- an event that cannot be read changes nothing we can name
        return ()


class Guard:
    """The in-process half (module docstring). One per session: an audit hook
    cannot be removed, so it is installed once and switched with :attr:`armed`."""

    def __init__(self, roots: Iterable[str], allowed: Iterable[Allowed] = (), *, strict: bool = True) -> None:
        self.roots = tuple(roots)
        self.allowed = tuple(a for a in allowed if not a.external_only)
        # ``by`` is a file, or a name the interpreter gives code that has none ("<frozen ...>")
        self._allowed_real = tuple(
            (os.path.realpath(a.path), a.by if a.by.startswith("<") else os.path.realpath(a.by) if a.by else "")
            for a in self.allowed)
        self.strict = strict
        self.armed = True
        self.current = ""                      # the running test's node id
        self.violations: List[Violation] = []
        #: What this process wrote where only one source file may: the
        #: comparison half must not take it for another process's doing.
        self.permitted: List[str] = []
        self._installed = False

    def judge(self, event: str, args: Sequence[Any]) -> Optional[str]:
        """The live path *event* would change, or None: it changes nothing,
        or nothing live, or only what is allowed."""
        for raw in changed_paths(event, args):
            path = _real(raw)
            if path is None or not any(_under(path, root) for root in self.roots):
                continue
            if any(_under(path, ok) and not by for ok, by in self._allowed_real):
                continue
            if any(_under(path, ok) and by and _called_through(by) for ok, by in self._allowed_real):
                self.permitted.append(path)
                continue
            return path
        return None

    def audit(self, event: str, args: Any) -> None:
        """The audit hook itself (``sys.addaudithook``)."""
        if not self.armed or event not in _HEARD:
            return
        path = self.judge(event, args)
        if path is None:
            return
        frames = [f for f in traceback.extract_stack()[:-1] if f.filename != __file__][-4:]
        where = " <- ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(frames))
        self.violations.append(Violation(path, event, self.current, where))
        if self.strict:
            raise RepoStatePollutionError(
                f"a test may not change live state: {path} ({event}). Give the code a folder of the "
                f"test's own (tmp_path), or the variable that names this path.")

    def install(self) -> "Guard":
        if not self._installed:
            sys.addaudithook(self.audit)
            self._installed = True
        return self

    def since(self, mark: int) -> List[Violation]:
        return self.violations[mark:]


# -- what can be redirected: the variables the code itself declares ------------------------------

_NAME = r"_?[A-Z][A-Z0-9_]*"
_STATE = r"\.(?:jarvis|ouroboros)"
_READS = ("environ.get(", "getenv(")
_VARIABLE = re.compile(rf"""\s*(?:["'](?P<var>JARVIS_[A-Z0-9_]+)["']|(?P<name>{_NAME})\b)""")
#: A default as the code writes one: a literal or a module constant, inside
#: any calls (``str(Path(...))``, ``os.path.join(...)``), after ``Path.cwd() /``,
#: followed by any ``/ "part"``, ``, "part"``, ``.resolve()``, ``.expanduser()``.
_DEFAULT = (rf"""(?:[A-Za-z_][\w.]*\(\s*)*(?:Path\.cwd\(\)\s*/\s*)?"""
            rf"""(?:["'](?P<lit>{_STATE}(?:/[^"']+)?)["']|(?P<const>{_NAME})\b)"""
            rf"""(?P<steps>(?:\s*\)|\.resolve\(\)|\.expanduser\(\)|\s*[/,]\s*["'][^"']+["'])*)""")
_SECOND = re.compile(rf"\s*(?:,\s*|\)\s*or\s+){_DEFAULT}")
_HELD = re.compile(r"[ \t]*(?P<held>[a-z_][a-z0-9_]*)\s*(?::[^=\n]+)?=(?!=)")
_NEXT_BLOCK = re.compile(r"^[ \t]*(?:async[ \t]+def|def|class)[ \t]", re.M)
#: The few lines after a variable is read in which its fallback is looked for.
_FOLLOWING = re.compile(r"(?:[^\n]*\n?){0,8}")


def _constant(text: str, name: str, value: str) -> str:
    """The module constant *name* when it is a string of the shape *value*."""
    found = re.search(rf"""^{re.escape(name)}[ \t]*(?::[^=\n]+)?=[ \t]*["']({value})["']""", text, re.M)
    return found.group(1) if found else ""


def _default_of(found: "re.Match[str]", text: str) -> str:
    """The path a matched default names, or "" when it is not live state."""
    base = found.group("lit") or _constant(text, found.group("const"), rf"{_STATE}(?:/[^\"']+)?")
    if not base:
        return ""
    return "/".join([base, *re.findall(r"""["']([^"']+)["']""", found.group("steps"))])


def kept_tail(default: str) -> Path:
    """Where a redirected default sits inside the folder it is moved to: the
    path from its state folder (``.jarvis`` / ``.ouroboros``) down, so the
    moved path still says what the code's default says -- which state folder,
    which sub-folders -- and two defaults that share a file name stay apart.
    A default with no state folder in it keeps its name alone."""
    parts = Path(default).parts
    at = max((i for i, part in enumerate(parts) if part in REPO_STATE), default=None)
    return Path(*parts[at:]) if at is not None else Path(Path(default).name)


def _held_default(text: str, after: int, name: str) -> str:
    """The default tied to the name a read was assigned to, in the lines
    after the read (*after*: where the read ends), or "". A name the code
    JOINS more path onto names a folder ABOVE the path (:func:`_folder_above`),
    never the path: ``local_trajectory_sink`` branches on
    ``JARVIS_PROJECT_ROOT`` that way, and pairing it with the corpus default
    pointed every test's project root at a file (22830201f7)."""
    end = text.find("\n", after)
    rest = _FOLLOWING.match(text, len(text) if end == -1 else end + 1).group()
    rest = _NEXT_BLOCK.split(rest)[0]
    default = _tied_default(rest, name, text)
    if not re.search(rf"(?:\bPath\(\s*{name}\s*\)|\b{name})\s*/|\bjoin(?:path)?\(\s*{name}\s*,", rest):
        return default
    return _folder_above(default, _joined_parts(rest, name))


def _tied_default(rest: str, name: str, text: str) -> str:
    """The first live default *rest* ties to *name*: its ``or``, its
    ``if name else``, or what a branch on whether it is set returns."""
    for tie in (rf"\b{name}\s+or\s+{_DEFAULT}", rf"\bif\s+{name}\s+else\s+{_DEFAULT}",
                rf"\bif\s+(?:not\s+)?{name}(?:\.strip\(\))?\s*:[\s\S]*?\breturn\s+{_DEFAULT}"):
        default = next((d for d in (_default_of(m, text) for m in re.finditer(tie, rest)) if d), "")
        if default:
            return default
    return ""


def _joined_parts(rest: str, name: str) -> List[str]:
    """The path parts the code joins onto *name*, when every one of them is
    a literal (``Path(name) / "a" / "b.json"``, ``os.path.join(name, "a",
    "b.json")``); [] when any is not, since the path it builds is then unknown."""
    part = r"""["']([^"']+)["']"""
    found = (re.search(rf"(?:\bPath\(\s*{name}\s*\)|\b{name})((?:\s*/\s*{part})+)(?!\s*/)", rest)
             or re.search(rf"\bjoin(?:path)?\(\s*{name}((?:\s*,\s*{part})+)\s*\)", rest))
    if found is None:
        return []
    return [step for piece in re.findall(part, found.group(1)) for step in piece.split("/") if step]


def _folder_above(default: str, parts: List[str]) -> str:
    """What a variable the code joins *parts* onto itself defaults to: the
    fallback with those same parts taken off its end. ``Path(d) / "f.json"``
    beside ``.jarvis/x/f.json`` makes the variable's default ``.jarvis/x``,
    so the variable is redirected like any other state folder. "" (the
    variable is left alone) when the parts are not the fallback's own end,
    since the two then say nothing about each other, and when nothing is
    left: a variable every part of the fallback is joined onto names the
    checkout itself, and redirected it would hand every reader that finds
    the repository through it a folder with nothing in it."""
    tail = default.rstrip("/").split("/")
    if tail[-len(parts):] != parts:             # no parts at all: the whole tail, which is never nothing
        return ""
    return "/".join(tail[:-len(parts)])


def declared_state_paths(text: str) -> Dict[str, str]:
    """Every ``JARVIS_*`` variable this source reads whose fallback is a path
    under ``.jarvis`` or ``.ouroboros``: variable -> that default. Read from
    the source, never run. A variable and a default are paired only when the
    code itself ties them, so a switch read beside a path is never mistaken
    for one:

    * the default is the read's own second argument, or its ``or``;
    * the read is assigned to a name, and the default is that name's ``or``
      or ``if name else``;
    * the read is assigned to a name, the next lines branch on whether that
      name is set (``if name:`` / ``if not name:``, never ``if name in ...``),
      and one of them returns the default.

    The variable and the default may each be a literal or a module constant."""
    found: Dict[str, str] = {}
    if not any(marker in text for marker in (".jarvis", ".ouroboros")):
        return found
    for read in _READS:
        at = text.find(read)
        while at != -1:
            after = at + len(read)
            variable = _VARIABLE.match(text, after)
            at = text.find(read, after)
            if variable is None:
                continue
            var = variable.group("var") or _constant(text, variable.group("name"), r"JARVIS_[A-Z0-9_]+")
            if not var or var in found:
                continue
            default = ""
            second = _SECOND.match(text, variable.end())
            line = text.rfind("\n", 0, after) + 1
            held = _HELD.match(text, line)
            if second is not None:
                default = _default_of(second, text)
            elif held is not None and held.end() < after:
                default = _held_default(text, after, re.escape(held.group("held")))
            if default:
                found[var] = default
    return found



#: A literal default inside the read itself: ``environ.get("JARVIS_X", ".jarvis/x")``.
#: ``.jarvis`` as a FOLDER of the default (``.jarvis/x``, ``~/.jarvis``, ``/abs/.jarvis/x``), never a
#: name that only contains it: the launchd label ``com.jarvis.supervisor`` was taken for a path, set to
#: one in every test, and the installer wrote its plist outside the folder it was given. (A change here
#: changes this file's digest, which keys the kept scan: nothing derived by the old rule is served.)
_LITERAL_DEFAULT = re.compile(r"""environ\.get\(\s*["'](JARVIS_[A-Z0-9_]+)["']\s*,\s*["']((?:[^"']*/)?\.jarvis(?:/[^"']*)?)["']""")


def state_pairs(text: str) -> List[Tuple[str, str]]:
    """Every (variable, default) this source declares, in the order a scan keeps
    the first default it meets for a variable: literal defaults, then the ones
    the code ties to their variable (:func:`declared_state_paths`). A socket's
    path is left out: it has a length limit (104 bytes here) that a test's
    temporary folder passes."""
    pairs = [(var, default) for var, default in _LITERAL_DEFAULT.findall(text)]
    pairs += [(var, default) for var, default in declared_state_paths(text).items() if not default.endswith(".sock")]
    return pairs


def _scan_files(root: Path, rels: Sequence[str]) -> Iterable[Path]:
    for rel in rels:
        base = root / rel
        yield from ([base] if base.is_file() else base.rglob("*.py"))


def _kept_pairs(entry: Any, stamp: List[int]) -> Optional[List[Tuple[str, str]]]:
    """The pairs kept for a file, when they were read from the file as it is now."""
    try:
        was, pairs = entry
        if was != stamp or not all(isinstance(v, str) and isinstance(d, str) for v, d in pairs):
            return None
        return [(v, d) for v, d in pairs]
    except (TypeError, ValueError):
        return None


def scanned_state_defaults(root: Path, rels: Sequence[str], seed: Dict[str, str]) -> Dict[str, str]:
    """*seed* plus every state default the sources under *rels* declare. Read
    from the source, never run. A file is read again only when its size or
    modification time is not the one its pairs were kept under, or when this
    module (the reader) has changed; the answer is the one a full read gives."""
    from tests import derived_cache
    name = f"state_scan-{derived_cache.digest(str(root))}"
    key = ["state_scan", 1, derived_cache.content(Path(__file__)), sys.version_info[:2]]
    kept = derived_cache.load(name, key)
    kept = kept if isinstance(kept, dict) else {}
    seen: Dict[str, Any] = {}
    found = dict(seed)
    for path in _scan_files(root, rels):
        try:
            rel, stamp = path.relative_to(root).as_posix(), derived_cache.stamp(path)
            pairs = _kept_pairs(kept.get(rel), stamp)
            if pairs is None:
                pairs = state_pairs(path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        seen[rel] = [stamp, [list(pair) for pair in pairs]]
        for var, default in pairs:
            found.setdefault(var, default)
    if seen != kept:
        derived_cache.store(name, key, seen)
    return found


# -- the other half: what another process changed ------------------------------------------------

@dataclass(frozen=True)
class Snapshot:
    """What was under some roots at one moment. ``entries``: path ->
    (modified, size, is a folder, levels below its root). ``covered``: how
    many levels are complete -- a level that would pass the limit is left out
    WHOLE, so two snapshots are compared only where both are complete and a
    cut-off listing can never read as a change."""

    entries: Dict[str, Tuple[int, int, bool, int]]
    covered: int


def snapshot(roots: Iterable[str], *, depth: int, limit: int) -> Snapshot:
    """What is under *roots* now, to *depth* levels below them and at most
    *limit* entries, level by level. A root that is absent is recorded by its
    absence. NEVER raises."""
    entries: Dict[str, Tuple[int, int, bool, int]] = {}
    covered = -1
    here: List[str] = list(roots)
    for level in range(depth + 1):
        found: Dict[str, Tuple[int, int, bool, int]] = {}
        below: List[str] = []
        for path in here:
            try:
                status = os.lstat(path)
            except OSError:
                continue
            is_dir = os.path.isdir(path) and not os.path.islink(path)
            found[path] = (status.st_mtime_ns, 0 if is_dir else status.st_size, is_dir, level)
            if is_dir and level < depth:
                try:
                    below.extend(os.path.join(path, name) for name in os.listdir(path))
                except OSError:
                    continue
        if len(entries) + len(found) > limit:
            break
        entries.update(found)
        covered = level
        if not below:
            covered = depth                       # nothing is deeper: every level asked for is complete
            break
        here = below
    return Snapshot(entries, covered)


def changed(before: Snapshot, after: Snapshot, allowed: Iterable[Allowed] = ()) -> List[str]:
    """The paths added, removed or modified between two snapshots, outside
    what is allowed, in order. A folder is left out when a changed entry
    inside it is itself named (the entry says it), and when an allowed place
    is inside it (its own time moves whenever that place is made)."""
    ok = tuple(os.path.realpath(a.path) for a in allowed if not a.by)
    deep = min(before.covered, after.covered)
    was = {p: v for p, v in before.entries.items() if v[3] <= deep}
    now = {p: v for p, v in after.entries.items() if v[3] <= deep}
    names = sorted(p for p in was.keys() | now.keys()
                   if was.get(p) != now.get(p) and not any(_under(p, o) or _under(o, p) for o in ok))
    return [p for p in names
            if not ((now.get(p) or was[p])[2] and any(q != p and _under(q, p) for q in names))]


class Session:
    """Both halves over one test session: who changed what, and what to fail
    for it. ``tests/conftest.py`` only calls this -- once per session, around
    each test, and at the end."""

    def __init__(self, guard: Guard, compared: Iterable[str], allowed: Iterable[Allowed] = (), *,
                 test_depth: int, session_depth: int, limit: int) -> None:
        self.guard = guard
        self.compared = tuple(compared)            # the roots another process is watched on
        self.allowed = tuple(allowed)
        self._test_depth, self._session_depth, self._limit = test_depth, session_depth, limit
        self.outside: List[Tuple[str, str]] = []   # (path, the test it changed during)
        self._began = snapshot(self.compared, depth=session_depth, limit=limit)

    def _own(self, path: str) -> bool:
        """Whether *path* is something this process was permitted to write, or a folder above one."""
        return any(_under(done, path) for done in self.guard.permitted)

    def begin(self, test: str) -> Tuple[int, Snapshot]:
        """Call before *test*; hand what it returns to :meth:`end`."""
        self.guard.current = test
        return len(self.guard.violations), snapshot(self.compared, depth=self._test_depth, limit=self._limit)

    def end(self, test: str, began: Tuple[int, Snapshot]) -> None:
        """Call after *test*. Raises :class:`RepoStatePollutionError` naming
        every live path it changed or tried to -- in this process, even when
        the code under test swallowed the refusal, or through a process it
        started. Records only, when the guard only reports."""
        self.guard.current = ""
        mark, before = began
        mine = self.guard.since(mark)
        after = snapshot(self.compared, depth=self._test_depth, limit=self._limit)
        tried = [v.path for v in mine]
        other = [p for p in changed(before, after, self.allowed)
                 if not any(_under(t, p) or _under(p, t) for t in tried) and not self._own(p)]
        self.outside.extend((p, test) for p in other)
        if self.guard.strict and (mine or other):
            said = list(dict.fromkeys(v.said() for v in mine))
            raise RepoStatePollutionError(
                "this test changed live state: "
                + "; ".join(said + [f"{p} (changed by a process it started)" for p in other]))

    def finish(self) -> List[str]:
        """Call once, after the last test: what no test can be failed for --
        tried while tests were imported or collected, or changed by another
        process between tests. A non-empty answer fails the session; a guard
        that only reports answers nothing (it is all in :meth:`lines`)."""
        known = [v.path for v in self.guard.violations] + [p for p, _ in self.outside]
        after = snapshot(self.compared, depth=self._session_depth, limit=self._limit)
        for path in changed(self._began, after, self.allowed):
            if not any(_under(k, path) or _under(path, k) for k in known) and not self._own(path):
                self.outside.append((path, ""))
        unowned = list(dict.fromkeys(v.said() for v in self.guard.violations if not v.test))
        unowned += [f"{p} (changed by another process, during no test)" for p, who in self.outside if not who]
        return unowned if self.guard.strict else []

    def lines(self) -> List[str]:
        """Everything seen, for the summary: one line per change, then where
        in the code it came from."""
        out: List[str] = []
        for v in dict.fromkeys(self.guard.violations):
            out.extend([v.said(), f"    {v.where}"])
        out.extend(f"{p} (changed by another process) during {who or 'no test'}" for p, who in self.outside)
        return out


__all__ = ["Allowed", "Guard", "HOME_STATE", "MODE_ENV", "REPORT", "REPO_STATE", "RepoStatePollutionError",
           "STRICT", "Session", "Snapshot", "Violation", "changed", "changed_paths", "declared_state_paths", "live_roots", "main_checkout_of",
           "mode", "snapshot"]
