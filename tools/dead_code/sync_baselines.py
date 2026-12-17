"""Keep every consumed config free of paths that no longer exist.

A baseline or policy file that names a deleted file is an orphan: a ratchet
keyed on it can never fall, an allowlist line guards nothing, and a
protection rule silently stops protecting. Deleting code should therefore
end with this one step, not with hand edits to eight formats:

    python3 -m tools.dead_code.sync_baselines           # prune orphans
    python3 -m tools.dead_code.sync_baselines --check   # report only

A config is in scope when some consumer file (code, workflow, toml) names
it. JSON is pruned structurally: a key whose path part (before ``::``) or a
list item that is a dead path goes, and a number that was the sum of a
sibling map is recomputed. YAML/TOML are edited line by line, keeping
comments: a line that is nothing but a dead path goes; any other mention is
reported for a hand edit. A dead path in a lock file (protected_zones,
brain_selection_policy) stops everything before a byte is written.

Exit codes: 0 clean or pruned, 1 orphans found under --check,
2 a mention needs a hand edit, 3 a lock file names a dead path.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

import yaml

try:  # Python 3.11+; without it a TOML file is never rewritten (fail closed).
    import tomllib
except ImportError:  # pragma: no cover - the venv is 3.11
    tomllib = None

REPO = Path(__file__).resolve().parents[2]
POLICY_FILE = Path(__file__).with_name("dead_code_policy.yaml")
_GLOB_CHARS = set("*?[]{}")
_CFG_NAME_ERE = r"[A-Za-z0-9_.-]+\.(json|ya?ml|toml)"  # git grep -E
_PUNCT = " \t\r\n-'\",[]"


@dataclass(frozen=True)
class SyncPolicy:
    config_suffixes: Tuple[str, ...]
    consumer_suffixes: Tuple[str, ...]
    path_suffixes: Tuple[str, ...]
    lock_files: FrozenSet[str]
    exempt_globs: Tuple[str, ...]
    snapshot_manifest: str = ""
    export_policy: str = ""


@dataclass
class FileReport:
    path: str
    orphans: Set[str] = field(default_factory=set)
    comment_only: Set[str] = field(default_factory=set)
    manual: List[str] = field(default_factory=list)
    new_text: Optional[str] = None


def load_policy(path: Path = POLICY_FILE) -> SyncPolicy:
    raw = yaml.safe_load(path.read_text())["sync"]
    return SyncPolicy(
        config_suffixes=tuple(raw["config_suffixes"]),
        consumer_suffixes=tuple(raw["consumer_suffixes"]),
        path_suffixes=tuple(raw["path_suffixes"]),
        lock_files=frozenset(raw["lock_files"]),
        exempt_globs=tuple(raw.get("exempt_globs") or ()),
        snapshot_manifest=raw.get("snapshot_manifest", ""),
        export_policy=raw.get("export_policy", ""),
    )


def tracked_files(repo: Path) -> List[str]:
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"],
                         capture_output=True, check=True).stdout.decode()
    return [p for p in out.split("\0") if p]


def is_path_like(s: str, policy: SyncPolicy) -> bool:
    """A whole string that reads as a repo-relative file path."""
    if not s or len(s) > 300 or any(c.isspace() for c in s):
        return False
    if _GLOB_CHARS & set(s) or s.startswith(("/", "~")) or "://" in s:
        return False
    return s.endswith(policy.path_suffixes)


def path_part(key: str) -> str:
    return key.split("::", 1)[0]


def named_config_names(repo: Path, policy: SyncPolicy) -> Set[str]:
    """Every config basename that a tracked consumer file mentions."""
    specs = [f"*{s}" for s in policy.consumer_suffixes] + ["Makefile"]
    out = subprocess.run(
        ["git", "-C", str(repo), "grep", "-h", "-o", "-I", "-E",
         _CFG_NAME_ERE, "--", *specs],
        capture_output=True)
    if out.returncode not in (0, 1):  # 1 = no match; anything else is an error
        raise RuntimeError(os.fsdecode(out.stderr))
    return set(os.fsdecode(out.stdout).split())


def consumed_configs(repo: Path, files: Iterable[str], policy: SyncPolicy) -> List[str]:
    """Configs that some consumer file names by basename, plus every lock file."""
    files = list(files)
    named = named_config_names(repo, policy)
    picked = {f for f in files
              if f.endswith(policy.config_suffixes) and Path(f).name in named}
    return sorted(picked | (policy.lock_files & set(files)))


def _read(p: Path) -> str:
    try:
        return p.read_text(errors="ignore")
    except OSError:
        return ""


@dataclass(frozen=True)
class Tree:
    """What exists: the repo on disk plus every path tail of a tracked file,
    so a package-relative mention (governance/plan_gate.py) resolves."""
    repo: Path
    policy: SyncPolicy
    tails: FrozenSet[str]
    unjudged: Tuple[str, ...] = ()

    @classmethod
    def of(cls, repo: Path, policy: SyncPolicy, files: Iterable[str]) -> "Tree":
        tails: Set[str] = set()
        for f in files:
            parts = f.split("/")
            tails.update("/".join(parts[i:]) for i in range(len(parts)))
        return cls(repo, policy, frozenset(tails), snapshot_drops(repo, policy))

    def is_dead(self, p: str, holder: str) -> bool:
        if any(fnmatch.fnmatch(holder, g) for g in self.policy.exempt_globs):
            return False
        if any(fnmatch.fnmatch(p, g) for g in self.unjudged):
            return False
        return p not in self.tails and not (self.repo / p).exists()


def snapshot_drops(repo: Path, policy: SyncPolicy) -> Tuple[str, ...]:
    """On an exported snapshot, the export's drop globs: those files exist in
    the source repo, so a mention of one is not judged here. A snapshot whose
    export policy cannot be read raises (fail closed)."""
    manifest = repo / policy.snapshot_manifest
    if not policy.snapshot_manifest or not manifest.is_file():
        return ()
    name = json.loads(manifest.read_text())["repo"]
    export = yaml.safe_load((repo / policy.export_policy).read_text())
    return tuple(export["export"]["drop"]) + tuple(export["repos"][name]["drop"])


def json_paths(obj: Any, policy: SyncPolicy) -> Set[str]:
    """Every key path part and string value in a JSON tree that reads as a path."""
    found: Set[str] = set()
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            found.update(p for p in map(path_part, o) if is_path_like(p, policy))
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
        elif isinstance(o, str) and is_path_like(o, policy):
            found.add(o)
    return found


def _sum_fields(d: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(total_key, map_key) pairs where d[total_key] == sum(d[map_key])."""
    pairs = []
    for tk, tv in d.items():
        if type(tv) is not int:
            continue
        for mk, mv in d.items():
            if (isinstance(mv, dict) and mv
                    and all(type(v) is int for v in mv.values())
                    and sum(mv.values()) == tv):
                pairs.append((tk, mk))
    return pairs


def prune_json(obj: Any, dead: Set[str]) -> Any:
    """Drop dead keys and dead list items; recompute derived sums."""
    if isinstance(obj, list):
        return [prune_json(v, dead) for v in obj
                if not (isinstance(v, str) and v in dead)]
    if not isinstance(obj, dict):
        return obj
    sums = _sum_fields(obj)
    out = {k: prune_json(v, dead) for k, v in obj.items() if path_part(k) not in dead}
    for tk, mk in sums:
        if mk in out:
            out[tk] = sum(out[mk].values())
    return out


def json_format(text: str) -> Optional[Dict[str, Any]]:
    """The dumps() arguments that reproduce text byte for byte, or None."""
    obj = json.loads(text)
    second = text.split("\n", 2)[1] if text.count("\n") >= 2 else ""
    indent = len(second) - len(second.lstrip(" "))
    for ascii_ in (True, False):
        fmt = {"indent": indent, "ensure_ascii": ascii_}
        tail = "\n" if text.endswith("\n") else ""
        if json.dumps(obj, **fmt) + tail == text:
            return {**fmt, "tail": tail}
    return None


def scan_json(rel: str, text: str, tree: Tree) -> FileReport:
    rep = FileReport(rel)
    obj = json.loads(text)
    rep.orphans = {p for p in json_paths(obj, tree.policy) if tree.is_dead(p, rel)}
    if not rep.orphans:
        return rep
    fmt = json_format(text)
    if fmt is None:
        rep.manual.append("formatting cannot be reproduced; prune by hand")
        return rep
    tail = fmt.pop("tail")
    rep.new_text = json.dumps(prune_json(obj, rep.orphans), **fmt) + tail
    return rep


def _code_part(line: str) -> str:
    """The line without a trailing ``#`` comment (outside quotes)."""
    quote = None
    for i, ch in enumerate(line):
        if ch in "'\"":
            quote = None if quote == ch else (quote or ch)
        elif ch == "#" and quote is None and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


_TEXT_PATH = re.compile(r"(?<![\w/.~$}-])([\w.-]+(?:/[\w.-]+)+)")


def text_tokens(code: str, policy: SyncPolicy) -> Set[str]:
    toks = {t for t in _TEXT_PATH.findall(code) if is_path_like(t, policy)}
    whole = code.strip(_PUNCT)
    if is_path_like(whole, policy):
        toks.add(whole)
    return toks


def scan_text(rel: str, text: str, tree: Tree) -> FileReport:
    rep = FileReport(rel)
    kept: List[str] = []
    for n, line in enumerate(text.splitlines(keepends=True), 1):
        code = _code_part(line)
        dead = {t for t in text_tokens(code, tree.policy) if tree.is_dead(t, rel)}
        comment = line[len(code):]
        rep.comment_only.update(t for t in text_tokens(comment, tree.policy)
                                if tree.is_dead(t, rel))
        rep.orphans |= dead
        if dead and code.strip(_PUNCT) in dead and not comment.strip():
            continue
        if dead:
            rep.manual.append(f"line {n}: {line.strip()[:160]}")
        kept.append(line)
    if rep.orphans and not rep.manual:
        rep.new_text = "".join(kept)
    return rep


def _parses(rel: str, text: str) -> bool:
    try:
        if rel.endswith(".toml"):
            if tomllib is None:
                return False
            tomllib.loads(text)
        elif rel.endswith((".yaml", ".yml")):
            list(yaml.safe_load_all(text))
        else:
            json.loads(text)
    except Exception:
        return False
    return True


def scan_file(rel: str, tree: Tree) -> FileReport:
    text = _read(tree.repo / rel)
    if not _parses(rel, text):
        return FileReport(rel)
    if rel.endswith(".json"):
        rep = scan_json(rel, text, tree)
    else:
        rep = scan_text(rel, text, tree)
    if rep.new_text is not None and not _parses(rel, rep.new_text):
        rep.manual.append("the pruned file no longer parses; prune by hand")
        rep.new_text = None
    return rep


def scan(repo: Path = REPO, policy: Optional[SyncPolicy] = None,
         files: Optional[List[str]] = None) -> List[FileReport]:
    """One report per consumed config that names a dead path."""
    policy = policy or load_policy()
    files = tracked_files(repo) if files is None else files
    tree = Tree.of(repo, policy, files)
    reports = [scan_file(rel, tree) for rel in consumed_configs(repo, files, policy)]
    return [r for r in reports if r.orphans or r.comment_only]


def lock_violations(reports: List[FileReport], policy: SyncPolicy) -> List[FileReport]:
    return [r for r in reports if r.path in policy.lock_files and r.orphans]


def apply(reports: List[FileReport], repo: Path) -> List[str]:
    written = []
    for r in reports:
        if r.new_text is not None:
            (repo / r.path).write_text(r.new_text)
            written.append(r.path)
    return written


def describe(r: FileReport) -> List[str]:
    lines = [f"{r.path}: {len(r.orphans)} dead path(s)"]
    lines += [f"    dead: {p}" for p in sorted(r.orphans)]
    lines += [f"    comment names dead {p}" for p in sorted(r.comment_only)]
    lines += [f"    hand edit: {m}" for m in r.manual]
    return lines


def run(repo: Path, check: bool, policy: SyncPolicy) -> int:
    reports = scan(repo, policy)
    for r in reports:
        print("\n".join(describe(r)))
    locked = lock_violations(reports, policy)
    if locked:
        print("STOP: a protection file names a dead path; the operator decides "
              f"({', '.join(r.path for r in locked)}). Nothing was written.")
        return 3
    if check:
        return 1 if any(r.orphans for r in reports) else 0
    for p in apply(reports, repo):
        print(f"pruned {p}")
    return 2 if any(r.manual for r in reports) else 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="report only, write nothing")
    ap.add_argument("--repo", type=Path, default=REPO)
    ap.add_argument("--policy", type=Path, default=POLICY_FILE)
    args = ap.parse_args(argv)
    return run(args.repo.resolve(), args.check, load_policy(args.policy))


if __name__ == "__main__":
    sys.exit(main())
