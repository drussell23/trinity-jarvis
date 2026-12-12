"""The coupled dependency stacks of the Body's venv, and whether they hold.

2026-11-27: dependabot opened single-package bumps across coupled stacks, and
three would have broken the venv in ways no one package's version said:
- opentelemetry-sdk alone broke chromadb, langfuse and the RAG engine at import;
- datasets 5 needed a huggingface-hub that transformers refuses;
- google-cloud-compute pulled protobuf 7.

The stacks are named once, as the pip groups of ``.github/dependabot.yml`` (so a
bump moves a stack together). The bounds no package declares for itself live in
``backend/constraints.txt``, each under the stack it belongs to. Everything a
package DOES declare is read from its own metadata, never retyped.

NEVER imports a dependency to check it: everything comes from
``importlib.metadata``, so a stack that would fail at import is reported, not hit.
"""
from __future__ import annotations

import fnmatch
import re
import subprocess
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from packaging.markers import default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

REPO = Path(__file__).resolve().parents[2]
CONSTRAINTS = REPO / "backend" / "constraints.txt"
DEPENDABOT = REPO / ".github" / "dependabot.yml"

#: ``# stack: <name>`` -- the stack the lines below it belong to.
_STACK_MARK = re.compile(r"^\s*#\s*stack:\s*([A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?)")

#: The manifests dependabot reads under a pip directory.
MANIFEST_NAME = re.compile(r"^(?:requirements|constraints)[^/]*\.txt$")
#: A line that includes another file (pip's own spellings).
_INCLUDE = re.compile(r"^\s*(?P<option>-r|-c|--requirement|--constraint)(?:\s*=\s*|\s+)(?P<rest>\S.*?)\s*$")
#: Folders that hold someone else's manifests, never ours.
_FOREIGN = frozenset({"node_modules", "venv", ".venv", "site-packages", "__pycache__"})


@dataclass(frozen=True)
class Constraint:
    stack: str
    requirement: Requirement
    line: int


@dataclass(frozen=True)
class Break:
    """One way a stack does not hold: *package* (installed at *installed*) is
    required as *wanted* by *by* (a constraint, or another package's own
    declaration)."""

    package: str
    installed: Optional[str]
    wanted: str
    by: str

    def said(self) -> str:
        have = self.installed or "not installed"
        return f"{self.package} {have} does not satisfy {self.wanted!r} (required by {self.by})"


def load_constraints(path: Path = CONSTRAINTS) -> List[Constraint]:
    """The constraint lines, each with the stack it was declared under. A line
    outside any stack, or one that is not a requirement, raises ValueError:
    an unexplained bound is exactly the tribal knowledge this file replaces."""
    out: List[Constraint] = []
    stack: Optional[str] = None
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        mark = _STACK_MARK.match(raw)
        if mark:
            stack = mark.group(1)
            continue
        text = raw.split("#", 1)[0].strip()
        if not text:
            continue
        if stack is None:
            raise ValueError(f"{path.name}:{number}: {text!r} is not under a '# stack:' line")
        try:
            out.append(Constraint(stack=stack, requirement=Requirement(text), line=number))
        except InvalidRequirement as exc:
            raise ValueError(f"{path.name}:{number}: {text!r} is not a requirement ({exc})") from exc
    return out


def dependabot_stacks(path: Path = DEPENDABOT) -> Dict[str, Tuple[str, ...]]:
    """The pip ecosystem's groups: stack name -> its package patterns."""
    import yaml

    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    stacks: Dict[str, Tuple[str, ...]] = {}
    for update in config.get("updates") or ():
        if update.get("package-ecosystem") != "pip":
            continue
        for name, group in (update.get("groups") or {}).items():
            patterns = tuple(str(p) for p in (group or {}).get("patterns") or ())
            stacks[name] = tuple(sorted(set(stacks.get(name, ()) + patterns)))
    return stacks


def _pattern(pattern: str) -> str:
    """A dependabot pattern in canonical-name form (PEP 503), its ``*`` kept."""
    return re.sub(r"[-_.]+", "-", pattern.strip().lower())


@dataclass(frozen=True)
class Include:
    """One ``-r``/``-c`` line: what it includes, resolved as pip resolves it
    (relative to the file the line is in)."""

    kind: str                      # "requirement" or "constraint"
    target: Path
    line: int
    text: str


@dataclass(frozen=True)
class Ecosystem:
    """How dependabot finds one ecosystem's manifests in a directory it
    watches: their file name, whether it reads the directory's subfolders
    too, and a fixed subfolder they live in (GitHub Actions' workflows)."""

    name: re.Pattern
    recursive: bool = False
    within: str = ""


#: Every ecosystem the dependabot config may name, by its ``package-ecosystem``.
#: pip reads subfolders (its PRs here changed backend/voice/ and
#: backend/core/.../sandbox_profiles/ manifests from a /backend entry); the
#: others read the directory itself.
ECOSYSTEMS: Dict[str, Ecosystem] = {
    "pip": Ecosystem(MANIFEST_NAME, recursive=True),
    "npm": Ecosystem(re.compile(r"^package\.json$")),
    "github-actions": Ecosystem(re.compile(r"\.ya?ml$"), within=".github/workflows"),
    "docker": Ecosystem(re.compile(r"dockerfile", re.IGNORECASE)),
    "docker-compose": Ecosystem(re.compile(r"^(?:docker-)?compose[^/]*\.ya?ml$")),
    "terraform": Ecosystem(re.compile(r"\.tf$")),
}


@dataclass(frozen=True)
class Watch:
    """One directory dependabot watches for one ecosystem."""

    ecosystem: str
    directory: Path
    excluded: Tuple[str, ...] = ()


def _config(path: Path) -> Dict[str, Any]:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def watches(path: Path = DEPENDABOT, root: Path = REPO) -> List[Watch]:
    """Every (ecosystem, directory) the config watches, globs in
    ``directories`` expanded against the tree as dependabot expands them."""
    out: List[Watch] = []
    for update in _config(path).get("updates") or ():
        ecosystem = str(update.get("package-ecosystem") or "")
        excluded = tuple(str(p) for p in update.get("exclude-paths") or ())
        named = list(update.get("directories") or ()) + ([update["directory"]] if update.get("directory") else [])
        for entry in named:
            relative = str(entry).strip().lstrip("/")
            if any(ch in relative for ch in "*?["):
                found = sorted(p for p in root.glob(relative) if p.is_dir())
            else:
                found = [root / relative] if relative else [root]
            out += [Watch(ecosystem, d, excluded) for d in found]
    return out


def tracked_files(root: Path = REPO) -> List[Path]:
    """The files dependabot sees: the ones git tracks (outside a git tree, the
    files on disk, foreign folders left out)."""
    try:
        done = subprocess.run(["git", "ls-files", "-z"], cwd=str(root), capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is not None and done.returncode == 0:
        return sorted(root / name for name in done.stdout.decode("utf-8", "replace").split("\0") if name)
    return sorted(p for p in root.rglob("*") if p.is_file() and not _FOREIGN & set(p.relative_to(root).parts))


def _seen_by(watch: Watch, path: Path, root: Path) -> bool:
    """Would *watch* read *path* as one of its manifests?"""
    kind = ECOSYSTEMS.get(watch.ecosystem)
    if kind is None or not kind.name.search(path.name):
        return False
    rel = path.relative_to(root).as_posix()
    if any(fnmatch.fnmatch(rel, pattern.lstrip("/")) for pattern in watch.excluded):
        return False
    home = watch.directory / kind.within if kind.within else watch.directory
    if kind.recursive:
        return home == path.parent or home in path.parents
    return path.parent == home


def manifests_of(watch: Watch, files: Sequence[Path], root: Path = REPO) -> List[Path]:
    return [f for f in files if _seen_by(watch, f, root)]


def pip_directories(path: Path = DEPENDABOT, root: Path = REPO) -> List[Path]:
    """The folders dependabot's pip updates watch, under *root*."""
    return [w.directory for w in watches(path, root) if w.ecosystem == "pip"]


def manifests(path: Path = DEPENDABOT, root: Path = REPO) -> List[Path]:
    """Every pip requirements/constraints file dependabot reads."""
    files = tracked_files(root)
    return sorted({f for w in watches(path, root) if w.ecosystem == "pip" for f in manifests_of(w, files, root)})


def watch_problems(path: Path = DEPENDABOT, root: Path = REPO) -> List[str]:
    """Where the dependabot config and the tree disagree:
    - an ecosystem this table does not know (nothing here could check it);
    - a watched directory that does not exist, or holds no manifest of its
      ecosystem (a job that fails every week, as docker in / and terraform in
      /infrastructure did);
    - a tracked manifest no watch reads, and no ``exclude-paths`` leaves out."""
    files = tracked_files(root)
    every = watches(path, root)
    problems: List[str] = []
    for update in _config(path).get("updates") or ():
        name = str(update.get("package-ecosystem") or "")
        if name not in ECOSYSTEMS:
            problems.append(f"ecosystem {name!r} is not one this check knows how to read")
    for watch in every:
        rel = watch.directory.relative_to(root).as_posix()
        where = "/" + ("" if rel == "." else rel)
        if not watch.directory.is_dir():
            problems.append(f"{watch.ecosystem} watches {where}, which does not exist")
        elif not manifests_of(watch, files, root):
            problems.append(f"{watch.ecosystem} watches {where}, which holds no {watch.ecosystem} manifest")
    for name, kind in ECOSYSTEMS.items():
        mine = [w for w in every if w.ecosystem == name]
        excluded = tuple(p for w in mine for p in w.excluded)
        for f in files:
            if not kind.name.search(f.name):
                continue
            if kind.within and not (f.parent.as_posix().endswith("/" + kind.within) or
                                    f.parent.relative_to(root).as_posix() == kind.within):
                continue                       # only files directly in the folder (workflows: not their configs)
            rel = f.relative_to(root).as_posix()
            if any(fnmatch.fnmatch(rel, p.lstrip("/")) for p in excluded):
                continue
            if not any(_seen_by(w, f, root) for w in mine):
                problems.append(f"{rel}: a {name} manifest no dependabot entry watches")
    return problems


def includes(path: Path) -> List[Include]:
    """The ``-r``/``-c`` lines of *path*, each resolved relative to it."""
    out: List[Include] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        found = _INCLUDE.match(raw)
        if found:
            kind = "constraint" if found.group("option") in ("-c", "--constraint") else "requirement"
            out.append(Include(kind, path.parent / found.group("rest"), number, raw))
    return out


def manifest_problems(path: Path) -> List[str]:
    """Why *path* would not be read as written, by pip or by a parser that is
    stricter than pip: not UTF-8, CRLF line ends, an include line carrying a
    comment (dependabot's file fetcher reads it as part of the path), an
    include whose file does not exist."""
    raw = path.read_bytes()
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [f"{path.name}: not UTF-8 ({exc.reason} at byte {exc.start})"]
    problems = [f"{path.name}: CRLF line ends"] if b"\r\n" in raw else []
    for inc in includes(path):
        if "#" in inc.text:
            problems.append(f"{path.name}:{inc.line}: a comment on an include line: {inc.text.strip()!r}")
        elif not inc.target.is_file():
            problems.append(f"{path.name}:{inc.line}: includes {inc.target.name}, which does not exist")
    return problems


def effective_constraints(path: Path, _seen: Optional[set] = None) -> List[Constraint]:
    """The constraints an install of *path* applies: every ``-c`` file it, or a
    file it includes with ``-r``, names (each file once)."""
    seen = set() if _seen is None else _seen
    if path.resolve() in seen:
        return []
    seen.add(path.resolve())
    out: List[Constraint] = []
    for inc in includes(path):
        if not inc.target.is_file():
            continue
        if inc.kind == "constraint":
            out += load_constraints(inc.target)
        else:
            out += effective_constraints(inc.target, seen)
    return out


def stack_of(package: str, stacks: Mapping[str, Sequence[str]]) -> Optional[str]:
    """The stack whose patterns match *package*, None when it is in none."""
    name = canonicalize_name(package)
    for stack, patterns in stacks.items():
        if any(fnmatch.fnmatchcase(name, _pattern(p)) for p in patterns):
            return stack
    return None


def _installed() -> Dict[str, Tuple[str, List[str]]]:
    """Every installed distribution: canonical name -> (version, its Requires-Dist)."""
    out: Dict[str, Tuple[str, List[str]]] = {}
    for dist in metadata.distributions():
        name = dist.metadata.get("Name")
        if name:
            out.setdefault(canonicalize_name(name), (dist.version, list(dist.requires or ())))
    return out


def _satisfies(version: Optional[str], requirement: Requirement) -> bool:
    if version is None:
        return False
    try:
        return requirement.specifier.contains(Version(version), prereleases=True)
    except InvalidVersion:
        return False


def breaks(constraints: Iterable[Constraint], stacks: Mapping[str, Sequence[str]], *,
           installed: Optional[Callable[[], Dict[str, Tuple[str, List[str]]]]] = None) -> List[Break]:
    """Every way the installed environment breaks a stack:
    - a constraint an installed package does not satisfy (a package not installed
      breaks nothing: the bound only limits what may be installed);
    - an installed stack member whose own declared requirement on another
      installed package is not met (pip's own check, for the stacks).
    """
    env = (installed or _installed)()
    marker_env = default_environment()
    out: List[Break] = []
    for constraint in constraints:
        name = canonicalize_name(constraint.requirement.name)
        if name in env and not _satisfies(env[name][0], constraint.requirement):
            out.append(Break(name, env[name][0], str(constraint.requirement),
                             f"backend/constraints.txt:{constraint.line} (stack {constraint.stack})"))
    for name, (version, requires) in sorted(env.items()):
        if stack_of(name, stacks) is None:
            continue
        for raw in requires:
            try:
                req = Requirement(raw)
            except InvalidRequirement:
                continue
            if req.marker is not None and not req.marker.evaluate({**marker_env, "extra": ""}):
                continue
            dep = canonicalize_name(req.name)
            if dep in env and not _satisfies(env[dep][0], req):
                out.append(Break(dep, env[dep][0], str(req.specifier) or "any", f"{name} {version}"))
    return out


__all__ = ["Break", "CONSTRAINTS", "Constraint", "DEPENDABOT", "ECOSYSTEMS", "Ecosystem", "Include",
           "MANIFEST_NAME", "Watch", "breaks", "dependabot_stacks", "effective_constraints", "includes",
           "load_constraints", "manifest_problems", "manifests", "manifests_of", "pip_directories", "stack_of",
           "tracked_files", "watch_problems", "watches"]
