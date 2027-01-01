"""function_length -- no function longer than the policy allows; the rest ratcheted down.

The rule (``engineering.max_function_lines`` in the policy, operator decision
2026-12-04): no function or method has more executable lines than the limit.
The signature, decorators, docstring, comments and blank lines are not
counted. A nested function's lines count toward the function around it.

New code meets the limit. Code that was already over it on 2026-12-04 is
recorded in a tracked baseline (``function_length_baseline.json``): one
entry per function, with its length then. Three things fail:

* **new**   a function over the limit that the baseline does not name;
* **grew**  a named function longer than its entry;
* **loose** an entry longer than the function now is, or naming a function
            that is gone. The baseline must be tightened in the same change
            (``--tighten``), so the floor can only go down and never leaves
            room for a function to grow back.

THE CHECK READS ONLY WHAT CHANGED
---------------------------------
Parsing every Python file in the tree takes about 100 s. The baseline is
exact for every file at the commit that last changed it (each change is
checked before it lands; one that skipped the check is caught here, because
its files are among those changed). So only files changed since that commit,
in the working tree included, are parsed. When the baseline has never been
committed, every file git lists is parsed: slower, never wrong. Without git the
files cannot be listed at all, and the check fails rather than pass having
looked at nothing.

THE HOOKS JUDGE WHAT GIT HOLDS
------------------------------
A change that reaches ``main`` without the test running (a direct push from
another machine) used to be caught only by the next person's check. So the
git hooks run this same check first (:func:`gate`): ``pre-commit`` on the
index, which is what the commit records (``--staged``), and ``pre-push`` on
the tip of the commits a push sends (``--commits``). Each judges only the
files its change touches, read from git rather than the disk, so a file
edited after staging cannot pass for what is committed, and someone else's
debt in an untouched file never blocks an unrelated change. Line endings are
normalised as a disk read normalises them, so a CRLF checkout on Windows
measures exactly what an LF one does.

Consumers: the test that gates a change (``test_function_length_ratchet``),
the git hooks (``scripts/hooks/pre-commit.project``,
``scripts/hooks/pre_push_gate.py``), the ``/funclen`` verb, and the boot
watchdog through ``audit_ratchet``.
NEVER parses on the event loop (``check_async``).
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

SCHEMA = "function_length.1"
BASELINE_NAME = "function_length_baseline.json"
#: Where the module and its baseline live, as git names them (forward slashes on every OS).
HOME = "backend/core/ouroboros/governance"
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(frozen=True)
class Rule:
    """The policy's rule (``engineering``)."""
    limit: int
    exclude: Tuple[str, ...] = ()
    #: Processes a full scan parses in (a check of changed files uses none).
    full_scan_workers: int = 1

    def covers(self, path: str) -> bool:
        return path.endswith(".py") and not any(path.startswith(prefix) for prefix in self.exclude)


def rule() -> Rule:
    """The policy's rule. Raises ``ValueError`` when the policy does not give it:
    a check that cannot read its limit has nothing to enforce, and says so."""
    from backend.core import policy_file
    section = policy_file.section("engineering")
    limit = section.get("max_function_lines")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("engineering.max_function_lines is not a positive whole number in the policy")
    own = section.get("function_length") or {}
    exclude = own.get("exclude")
    if not isinstance(exclude, list) or not all(isinstance(p, str) for p in exclude):
        raise ValueError("engineering.function_length.exclude is not a list of path prefixes")
    workers = own.get("full_scan_workers")
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError("engineering.function_length.full_scan_workers is not a positive whole number")
    return Rule(limit, tuple(exclude), workers)


# -- measuring ----------------------------------------------------------------------------------

def executable_lines(node: ast.AST, text: Sequence[str]) -> int:
    """Lines of *node*'s body that hold code: not its docstring, comments or blanks."""
    body = list(node.body)
    if body and ast.get_docstring(node) is not None:
        body = body[1:]
    used: Set[int] = set()
    for stmt in body:                                   # a statement's span holds everything inside it
        decorated = [d.lineno for d in getattr(stmt, "decorator_list", ())]
        used.update(range(min([stmt.lineno, *decorated]), (stmt.end_lineno or stmt.lineno) + 1))
    return sum(1 for n in used if text[n - 1].strip() and not text[n - 1].strip().startswith("#"))


def _named(node: ast.AST, prefix: str, text: Sequence[str]) -> Iterable[Tuple[str, int]]:
    """(qualified name, length) of every function under *node*, outermost first."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, _FUNCTIONS):
            name = f"{prefix}{child.name}"
            yield name, executable_lines(child, text)
            yield from _named(child, f"{name}.", text)
        elif isinstance(child, ast.ClassDef):
            yield from _named(child, f"{prefix}{child.name}.", text)
        else:
            yield from _named(child, prefix, text)


def measure(path: str, source: str) -> Dict[str, int]:
    """``path::qualified.name`` -> executable lines, for every function in *source*.
    A name defined twice in one file (a property's setter, a fallback in an
    ``if``) is told apart by its order: ``name#2``. Raises ``SyntaxError``."""
    text = source.splitlines()
    found: Dict[str, int] = {}
    for name, length in _named(ast.parse(source, filename=path), "", text):
        key, n = f"{path}::{name}", 1
        while key in found:
            n += 1
            key = f"{path}::{name}#{n}"
        found[key] = length
    return found


# -- which files ---------------------------------------------------------------------------------

def _git(root: Path, *args: str) -> Optional[str]:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def _lines(text: Optional[str]) -> List[str]:
    return [line for line in (text or "").splitlines() if line]


def all_files(root: Path) -> Optional[List[str]]:
    """Every Python file git knows or would add; None without git."""
    tracked = _git(root, "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py")
    return None if tracked is None else sorted(set(_lines(tracked)))


def _history_ends_at(root: Path, commit: str) -> bool:
    """*commit* is where a shallow clone's history was cut: git shows it as
    adding every file, whatever it really changed."""
    where = (_git(root, "rev-parse", "--git-path", "shallow") or "").strip()
    try:
        return bool(where) and commit in (root / where).read_text(encoding="utf-8").split()
    except FileNotFoundError:                           # not a shallow clone
        return False


def changed_files(root: Path, baseline: str) -> Optional[List[str]]:
    """Python files changed since the commit that last changed *baseline*, the
    working tree and new files included. None: that cannot be known, as in a
    clone whose history was cut before the baseline's last change."""
    since = (_git(root, "log", "-1", "--format=%H", "--", baseline) or "").strip()
    if not since or _history_ends_at(root, since):      # git log walks HEAD's history: an ancestor
        return None
    changed = _git(root, "diff", "--name-only", since, "--", "*.py")
    new = _git(root, "ls-files", "--others", "--exclude-standard", "--", "*.py")
    if changed is None or new is None:
        return None
    return sorted(set(_lines(changed)) | set(_lines(new)))


# -- the baseline --------------------------------------------------------------------------------

@dataclass
class Baseline:
    """The functions that were over the limit, and how long each was allowed to be."""
    limit: int
    functions: Dict[str, int] = field(default_factory=dict)

    @staticmethod
    def load(path: Path) -> "Baseline":
        """Raises when the file is missing or not a baseline: the check fails closed."""
        return Baseline.parse(path.read_text(encoding="utf-8"), str(path))

    @staticmethod
    def parse(text: str, origin: str) -> "Baseline":
        """Raises ``ValueError`` when *text* is not a baseline."""
        data = json.loads(text)
        if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("functions"), dict):
            raise ValueError(f"{origin} is not a {SCHEMA} baseline")
        return Baseline(int(data["limit"]), {str(k): int(v) for k, v in data["functions"].items()})

    def save(self, path: Path) -> None:
        payload = {"schema": SCHEMA, "limit": self.limit, "functions": dict(sorted(self.functions.items()))}
        path.write_text(json.dumps(payload, indent=0, sort_keys=False) + "\n", encoding="utf-8")

    def in_file(self, path: str) -> Dict[str, int]:
        prefix = f"{path}::"
        return {k: v for k, v in self.functions.items() if k.startswith(prefix)}


# -- the check -----------------------------------------------------------------------------------

@dataclass
class Reading:
    """What one check found. ``ok`` when nothing is new, grown, loose or unreadable."""
    new: Dict[str, int] = field(default_factory=dict)
    grew: Dict[str, Tuple[int, int]] = field(default_factory=dict)
    loose: Dict[str, Tuple[int, Optional[int]]] = field(default_factory=dict)
    unreadable: Dict[str, str] = field(default_factory=dict)
    scanned: int = 0
    full_scan: bool = False
    measured: Dict[str, Dict[str, int]] = field(default_factory=dict)
    #: What was judged, when a hook chose the files (empty: the files changed since the baseline).
    scope: str = ""

    @property
    def ok(self) -> bool:
        return not (self.new or self.grew or self.loose or self.unreadable)


def judge_file(path: str, now: Dict[str, int], base: Baseline, limit: int, out: Reading) -> None:
    """Compare one file's functions now with what the baseline allows."""
    allowed = base.in_file(path)
    for key, length in now.items():
        if key in allowed:
            if length > allowed[key]:
                out.grew[key] = (allowed[key], length)
            elif length < allowed[key]:
                out.loose[key] = (allowed[key], length)
        elif length > limit:
            out.new[key] = length
    for key, was in allowed.items():
        if key not in now:
            out.loose[key] = (was, None)


def _read(root: Path, path: str) -> Optional[str]:
    try:
        return (root / path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


Measured = Tuple[str, Optional[Dict[str, int]], str]


def measure_path(job: Tuple[str, str]) -> Measured:
    """(path, its functions or None when gone, why it could not be read). Runs in a worker."""
    root, path = job
    return measured(path, _read(Path(root), path))


def measured(path: str, source: Optional[str]) -> Measured:
    """*source* measured as *path*; ``{}`` when the file is gone (None)."""
    if source is None:
        return path, {}, ""
    try:
        return path, measure(path, source), ""
    except (SyntaxError, ValueError) as exc:
        return path, None, f"{type(exc).__name__}: {exc}"


def measure_all(root: Path, paths: List[str], workers: int) -> Iterable[Measured]:
    """Every path measured, in order: in *workers* processes, or here when one."""
    jobs = [(str(root), path) for path in paths]
    if workers <= 1 or len(jobs) <= 1:
        return [measure_path(job) for job in jobs]
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(measure_path, jobs, chunksize=max(1, len(jobs) // (workers * 8))))


def check(root: Path, base: Baseline, rule_: Rule, files: Optional[List[str]],
          read: Optional[Callable[[str], Optional[str]]] = None) -> Reading:
    """Judge *files* (None: every file) against *base* under *rule_*, read from
    the disk or, given *read*, from wherever it reads (one process)."""
    out = Reading(full_scan=files is None)
    if base.limit != rule_.limit:
        out.unreadable["<baseline>"] = f"recorded at a limit of {base.limit}; the policy says {rule_.limit}"
        return out
    listed = all_files(root) if files is None else files
    if listed is None:
        out.unreadable["<files>"] = "git cannot list the files here, so nothing could be checked"
        return out
    covered = [p for p in listed if rule_.covers(p)]
    workers = rule_.full_scan_workers if files is None else 1
    results = measure_all(root, covered, workers) if read is None else [measured(p, read(p)) for p in covered]
    for path, now, why in results:
        if now is None:
            out.unreadable[path] = why
            continue
        out.scanned += 1
        out.measured[path] = now
        judge_file(path, now, base, rule_.limit, out)
    return out


def baseline_path(root: Path) -> Path:
    return root / "backend" / "core" / "ouroboros" / "governance" / BASELINE_NAME


class FullScanRefused(RuntimeError):
    """Which files changed cannot be known, and a full scan was not allowed."""


def check_repo(root: Path, *, allow_full_scan: bool = True) -> Reading:
    """The check as a change is gated by it: only files changed since the baseline.
    When that cannot be known, every file -- unless *allow_full_scan* is False
    (a running organism must not spend a core for 100 s on a diagnostic)."""
    path = baseline_path(root)
    files = changed_files(root, str(path.relative_to(root)))
    if files is None and not allow_full_scan:
        raise FullScanRefused("which files changed since the baseline cannot be told here (no git, "
                              "or the baseline was never committed); the test runs the full check")
    return check(root, Baseline.load(path), rule(), files)


async def check_async(root: Path, *, allow_full_scan: bool = False) -> Reading:
    """:func:`check_repo` off the event loop; no full scan unless asked."""
    return await asyncio.to_thread(check_repo, root, allow_full_scan=allow_full_scan)


# -- the hooks: what git holds -------------------------------------------------------------------

def universal(text: str) -> str:
    """*text* with every line ending made ``\n``, as Python's text-mode read makes it."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_at(root: Path, rev: str) -> Callable[[str], Optional[str]]:
    """A reader of each file as git holds it at *rev* (``""``: the index, what a
    commit records). None: the file is not there. Raises ``OSError`` when git
    cannot be asked, so a failure is never mistaken for a deleted file."""
    def read(path: str) -> Optional[str]:
        try:
            done = subprocess.run(["git", "-C", str(root), "cat-file", "blob", f"{rev}:{path}"],
                                  capture_output=True, timeout=120)
        except subprocess.TimeoutExpired as exc:
            raise OSError(f"git did not answer for {rev}:{path}") from exc
        return universal(done.stdout.decode("utf-8")) if done.returncode == 0 else None
    return read


def touched(root: Path, *, staged: bool = False, revs: Sequence[str] = ()) -> Optional[List[str]]:
    """Python files a change touches, both sides of a rename: the index against
    HEAD (*staged*), else the commits the rev-list arguments *revs* select.
    None: git could not say."""
    if staged:
        args = ["diff", "--cached", "--name-only", "--no-renames"]
    else:
        args = ["log", "--name-only", "--format=", "--no-renames", *revs]
    out = _git(root, *args, "--", "*.py")
    return None if out is None else sorted(set(_lines(out)))


def gate(root: Path, *, staged: bool = False, revs: Sequence[str] = ()) -> Optional[Reading]:
    """The check a hook runs: the files the change touches, as git holds them
    (the index, or the tip ``revs[0]`` of a push). None: that revision predates
    the ratchet (neither this module nor its baseline is in it)."""
    rev = "" if staged else revs[0]
    read = read_at(root, rev)
    base_text = read(f"{HOME}/{BASELINE_NAME}")
    if base_text is None and read(f"{HOME}/function_length.py") is None:
        return None
    files = touched(root, staged=staged, revs=revs)
    out = Reading(scope="files this commit records" if staged else "files the pushed commits touch")
    if base_text is None or files is None:
        out.unreadable["<baseline>" if base_text is None else "<files>"] = (
            "the baseline is missing here" if base_text is None else "git cannot say which files changed")
        return out
    found = check(root, Baseline.parse(base_text, f"{rev or 'index'}:{BASELINE_NAME}"), rule(), files, read)
    found.scope = out.scope
    return found


# -- changing the baseline: only ever down -------------------------------------------------------

def tighten(base: Baseline, reading: Reading) -> int:
    """Lower each loose entry to the function's length, or drop it when the
    function is gone or now within the limit. Returns how many changed.
    Refuses (``ValueError``) while anything is new, grown or unreadable."""
    if reading.new or reading.grew or reading.unreadable:
        raise ValueError("the baseline only goes down: fix what is new, grown or unreadable first")
    for key, (_was, now) in reading.loose.items():
        if now is None or now <= base.limit:
            base.functions.pop(key, None)
        else:
            base.functions[key] = now
    return len(reading.loose)


def record_all(root: Path, rule_: Rule) -> Baseline:
    """The first baseline: every function over the limit today."""
    base = Baseline(rule_.limit)
    listed = all_files(root)
    if listed is None:
        raise ValueError("git cannot list the files here; the first baseline needs them all")
    for path, now, why in measure_all(root, [p for p in listed if rule_.covers(p)], rule_.full_scan_workers):
        if now is None:
            raise ValueError(f"{path} cannot be measured: {why}")
        for key, length in now.items():
            if length > rule_.limit:
                base.functions[key] = length
    return base


# -- the command line ----------------------------------------------------------------------------

def render(reading: Reading, cap: int) -> List[str]:
    """The reading as lines a person can act on."""
    out: List[str] = []
    sections = (("over the limit and not in the baseline", {k: f"{v} lines" for k, v in reading.new.items()}),
                ("longer than the baseline allows", {k: f"{a} -> {b}" for k, (a, b) in reading.grew.items()}),
                ("baseline looser than the code (run --tighten)",
                 {k: f"{a} -> {'gone' if b is None else b}" for k, (a, b) in reading.loose.items()}),
                ("could not be read", reading.unreadable))
    for title, rows in sections:
        if rows:
            out.append(f"{title}: {len(rows)}")
            out.extend(f"  {key}: {what}" for key, what in sorted(rows.items())[:cap])
            out.extend([f"  ... and {len(rows) - cap} more"] if len(rows) > cap else [])
    scope = reading.scope or ("every file" if reading.full_scan else "files changed since the baseline")
    return out + [f"{reading.scanned} file(s) checked ({scope}); {'OK' if reading.ok else 'FAILED'}"]


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=".")
    ap.add_argument("--tighten", action="store_true", help="lower the baseline to what the code now is")
    ap.add_argument("--record-all", action="store_true", help="write the first baseline (refused if one exists)")
    ap.add_argument("--staged", action="store_true", help="judge the index, the files it changes (pre-commit)")
    ap.add_argument("--commits", nargs=argparse.REMAINDER, metavar="REV",
                    help="judge the tip REV of these rev-list arguments, the files they touch (pre-push); last")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    path = baseline_path(root)
    if args.record_all:
        return _record_first(root, path)
    if args.staged or args.commits:
        return _hook(root, path, staged=args.staged, revs=args.commits or (), tighten_=args.tighten)
    base = Baseline.load(path)
    reading = check(root, base, rule(), changed_files(root, str(path.relative_to(root))))
    print("\n".join(render(reading, cap=50)))
    if args.tighten and reading.loose and not (reading.new or reading.grew or reading.unreadable):
        print(f"tightened {tighten(base, reading)} entr(ies)")
        base.save(path)
        return 0
    return 0 if reading.ok else 1


def _hook(root: Path, path: Path, *, staged: bool, revs: Sequence[str], tighten_: bool) -> int:
    """A hook's check; with *tighten_*, lower the baseline to what this change
    made shorter (refused, like ``--tighten``, while it adds or grows anything)."""
    reading = gate(root, staged=staged, revs=revs)
    if reading is None:
        print("function length: this revision predates the ratchet; nothing to judge")
        return 0
    lines = render(reading, cap=50)
    print("\n".join(lines if not reading.ok else lines[-1:]))
    if tighten_ and reading.loose and not (reading.new or reading.grew or reading.unreadable):
        base = Baseline.load(path)
        print(f"tightened {tighten(base, reading)} entr(ies); stage {path.name} to record it")
        base.save(path)
        return 0
    return 0 if reading.ok else 1


def _record_first(root: Path, path: Path) -> int:
    if path.exists():
        print(f"{path} exists: the baseline is only ever tightened (--tighten), never re-recorded")
        return 1
    base = record_all(root, rule())
    base.save(path)
    print(f"recorded {len(base.functions)} function(s) over {base.limit} lines in {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
