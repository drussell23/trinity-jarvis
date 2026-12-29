"""What the self-development engine may never change by itself -- enforced at
two gates, from ONE manifest (``protected_zones.yaml`` beside this file).

The zones are the seams that hold everything else: what a paid call costs and
whose money it spends; secrets, approvals and the refusals JARVIS makes; and
the checks and tests that prove those hold. A model that could edit them could
lift its own limits, and the cheapest way past a check is to remove it.

1. **Before planning** (:func:`pre_plan_violations`): an operation's targets
   are resolved against the repository (``..``, symbolic links, case) and
   matched against the zones. One inside a zone means the operation could
   only end in a patch that is refused -- so nothing is generated:
   :func:`diagnostic_report` writes what was found, for a person, and the
   operation ends ``protected_zone_read_only_diagnostic``.
2. **Before a commit, a promotion or a pull request** (:func:`diff_violations`,
   :func:`ratchet_failures`): the change itself, read from git -- every path
   it adds, edits, deletes, renames (both names) or links (where the link
   points) -- against the zones, and against each protected symbol's source.
   And the ratchet guard tests must pass: a change that leaves every
   protected file alone can still undo what they guarantee.

And :func:`is_production_code`: a change that touches anything but tests is
never promoted onto a branch by the engine itself; it waits for a person.

The manifest cannot be read: every path is protected (fail closed).
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import ast
import asyncio
import functools
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

MANIFEST = Path(__file__).with_name("protected_zones.yaml")
#: How an operation ends when its target lies inside a zone.
DIAGNOSTIC = "protected_zone_read_only_diagnostic"
#: The zone every path is in when the manifest cannot be read.
UNREADABLE = "manifest_unreadable"


@dataclass(frozen=True)
class Zone:
    name: str
    why: str
    paths: Tuple[str, ...] = ()
    #: (path, symbol) pairs: one function or class of an otherwise open file.
    symbols: Tuple[Tuple[str, str], ...] = ()
    #: What the zone holds, by name, for a reader that asks by name and not by
    #: path (``tier0``: the Memory Sovereign's ladder). A name protects
    #: nothing. A manifest that cannot be read names none, so such a reader
    #: asks ``Manifest.unreadable`` before it takes "not named" for an answer.
    components: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Manifest:
    zones: Tuple[Zone, ...]
    ratchet_tests: Tuple[str, ...] = ()
    tests_only: Tuple[str, ...] = ()
    #: Globs of modules that may import only protected ones (authority_imports).
    closed_imports: Tuple[str, ...] = ()
    #: Set when the file could not be read: then everything is protected.
    unreadable: str = ""


@dataclass(frozen=True)
class Violation:
    path: str
    zone: str
    why: str
    #: How the change reaches it: "target", "added", "modified", "deleted",
    #: "renamed from", "renamed to", "links to", "symbol <name>".
    how: str = "target"

    def said(self) -> str:
        return f"{self.path} ({self.how}): {self.zone} -- {self.why}"


@functools.lru_cache(maxsize=1024)
def _glob(pattern: str) -> "re.Pattern[str]":
    """A manifest pattern as a regular expression over a repo-relative POSIX
    path, case-folded: ``**`` any depth (including none), ``*`` within a name.
    Built once per pattern: every gate asks about every path against every
    pattern, so rebuilding them each time was most of a zone lookup's cost."""
    out, i = [], 0
    text = pattern.strip().strip("/").casefold()
    while i < len(text):
        if text.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif text.startswith("**", i):
            out.append(".*")
            i += 2
        elif text[i] == "*":
            out.append("[^/]*")
            i += 1
        elif text[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(text[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


@functools.lru_cache(maxsize=8)
def _read(path: str, stamp: float) -> Manifest:
    import yaml

    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    zones = []
    for name, spec in (raw.get("zones") or {}).items():
        spec = spec or {}
        symbols = []
        for entry in spec.get("symbols") or ():
            file, _, symbol = str(entry).partition("::")
            if file and symbol:
                symbols.append((file.strip(), symbol.strip()))
        zones.append(Zone(str(name), str(spec.get("why") or ""), tuple(str(p) for p in spec.get("paths") or ()),
                          tuple(symbols), tuple(str(c) for c in spec.get("components") or ())))
    if not zones:
        raise ValueError("the manifest declares no zone")
    return Manifest(tuple(zones), tuple(str(t) for t in raw.get("ratchet_tests") or ()),
                    tuple(str(t) for t in raw.get("tests_only") or ()),
                    closed_imports=tuple(str(t) for t in raw.get("closed_imports") or ()))


def manifest(path: Optional[Path] = None) -> Manifest:
    """The manifest, read again when it changes. Unreadable: a manifest that
    protects every path (``unreadable`` says why)."""
    where = Path(path or MANIFEST)
    try:
        return _read(str(where), where.stat().st_mtime)
    except Exception as exc:  # noqa: BLE001 -- fail closed
        logger.warning("[ProtectedZones] %s cannot be read (%s): every path is protected", where, exc)
        return Manifest((Zone(UNREADABLE, f"the protected-zone manifest cannot be read ({type(exc).__name__})",
                              ("**",)),), unreadable=f"{type(exc).__name__}: {exc}")


def canonical(path: Any, repo_root: Path) -> Tuple[str, ...]:
    """Every repo-relative name *path* goes by: as written, with ``..``
    collapsed, and where a symbolic link on the way leads. A path that leads
    out of the repository is named as written only."""
    root = Path(repo_root).resolve()
    given = Path(str(path).replace("\\", "/"))
    whole = given if given.is_absolute() else root / given
    names: List[str] = []
    for candidate in (Path(os.path.normpath(str(whole))), whole.resolve()):
        try:
            names.append(candidate.relative_to(root).as_posix())
        except ValueError:
            continue
    if not names:
        names.append(PurePosixPath(str(path).replace("\\", "/")).as_posix().lstrip("/"))
    return tuple(dict.fromkeys(names))


def zone_of(path: Any, repo_root: Path, found: Optional[Manifest] = None) -> Optional[Violation]:
    """The zone *path* is in (by any name it goes by), or None."""
    found = found or manifest()
    for name in canonical(path, repo_root):
        folded = name.casefold()
        for zone in found.zones:
            if any(_glob(p).match(folded) for p in zone.paths):
                return Violation(name, zone.name, zone.why)
    return None


def symbols_in(path: Any, repo_root: Path, found: Optional[Manifest] = None) -> List[Tuple[Zone, str]]:
    """The protected symbols of *path*'s file: ``[(zone, symbol), ...]``."""
    found = found or manifest()
    names = {n.casefold() for n in canonical(path, repo_root)}
    return [(zone, symbol) for zone in found.zones for file, symbol in zone.symbols if file.casefold() in names]


def pre_plan_violations(targets: Iterable[Any], repo_root: Path,
                        symbols: Iterable[str] = ()) -> List[Violation]:
    """Before anything is planned or generated: which of an operation's
    *targets* lie inside a zone -- a protected file, or a protected symbol
    the operation NAMES (*symbols*). A file that only holds a protected
    symbol is open: the rest of it may be changed, and the symbol itself is
    held where it would be written (the edit tools, the change gate)."""
    found = manifest()
    wanted = {str(s).split(".")[-1] for s in symbols if str(s)}
    out: List[Violation] = []
    for target in targets:
        if not str(target or "").strip():
            continue
        hit = zone_of(target, repo_root, found)
        if hit is not None:
            out.append(hit)
            continue
        for zone, symbol in symbols_in(target, repo_root, found):
            if symbol in wanted:
                out.append(Violation(canonical(target, repo_root)[0], zone.name, zone.why, f"symbol {symbol}"))
    return out


# -- the change itself, as git records it ---------------------------------------------------------
async def _git(repo_root: Path, *args: str) -> Tuple[int, bytes, bytes]:
    process = await asyncio.create_subprocess_exec("git", *args, cwd=str(repo_root), stdout=asyncio.subprocess.PIPE,
                                                   stderr=asyncio.subprocess.PIPE)
    out, err = await process.communicate()
    return int(process.returncode or 0), out, err


def _guard_edges(text: str, names: Iterable[str]) -> Optional[Dict[str, Dict[str, int]]]:
    """For each protected guard in *names*: how many times each function of
    *text* calls it (``{guard: {caller: count}}``; module-level calls under
    ``<module>``) -- the call edges that make the guard hold. None when
    *text* cannot be parsed."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    wanted = set(names)
    edges: Dict[str, Dict[str, int]] = {name: {} for name in wanted}

    def walk(node: ast.AST, caller: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = caller
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = child.name if caller == "<module>" else f"{caller}.{child.name}"
            elif isinstance(child, ast.ClassDef):
                inner = child.name if caller == "<module>" else f"{caller}.{child.name}"
            if isinstance(child, ast.Call):
                func = child.func
                name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
                if name in wanted:
                    edges[name][caller] = edges[name].get(caller, 0) + 1
            walk(child, inner)
    walk(tree, "<module>")
    return edges


def _bindings(text: str, name: str) -> int:
    """How many times *text* binds *name*: a def or class of that name, an
    assignment to it, an import of it, a parameter or loop variable called it.
    One (the guard's own definition) is what an unchanged file has."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return -1
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            count += 1
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and node.id == name:
            count += 1
        elif isinstance(node, ast.alias) and (node.asname or node.name.split(".")[-1]) == name:
            count += 1
        elif isinstance(node, ast.arg) and node.arg == name:
            count += 1
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and node.attr == name:
            count += 1
    return count


def guard_edge_changes(rel_path: str, old_text: str, new_text: str, guards: Sequence[Tuple[Zone, str]]) -> List[Violation]:
    """What a change to a file holding protected guards does to them, beyond
    their own source: a call to a guard removed from a function that made it
    (the function edited, or removed), or the guard's name bound again (a
    second definition, an assignment, an import, a parameter that shadows it).
    Unparseable new text: refused (its edges cannot be read)."""
    names = [symbol for _zone, symbol in guards]
    if not names:
        return []
    zone_of_symbol = {symbol: zone for zone, symbol in guards}
    before, after = _guard_edges(old_text, names), _guard_edges(new_text, names)
    if before is None:
        return []
    if after is None:
        return [Violation(rel_path, guards[0][0].name, guards[0][0].why, "its guards cannot be read (it does not parse)")]
    out: List[Violation] = []
    for name in names:
        zone = zone_of_symbol[name]
        for caller, count in sorted(before[name].items()):
            if after[name].get(caller, 0) < count:
                out.append(Violation(rel_path, zone.name, zone.why, f"call to {name} removed from {caller}"))
        if _bindings(old_text, name) >= 0 and _bindings(new_text, name) > max(1, _bindings(old_text, name)):
            out.append(Violation(rel_path, zone.name, zone.why, f"{name} bound again (shadowed)"))
    return out


def _symbol_source(text: str, name: str) -> Optional[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return ast.get_source_segment(text, node)
    return None


async def diff_violations(repo_root: Path, base: str, head: Optional[str] = None) -> List[Violation]:
    """What a change touches inside a zone: the change from *base* to *head*
    (a commit), or -- *head* None -- to what is staged. Every path it adds,
    edits or deletes; both names of a rename or copy; where a symbolic link
    it adds or changes points; and each protected symbol whose source it
    changes or removes. A change git cannot be asked about is itself a
    violation (fail closed)."""
    root = Path(repo_root)
    found = manifest()
    span = [base, head] if head else ["--cached", base]
    code, out, err = await _git(root, "diff", "--raw", "-M", "-C", "-z", "--no-abbrev", *span)
    if code != 0:
        return [Violation("(the change)", "unreadable_change", f"git diff failed: {err.decode(errors='replace')[:200]}",
                          "unread")]
    fields = out.decode("utf-8", errors="surrogateescape").split("\0")
    violations: List[Violation] = []
    i = 0
    while i < len(fields) and fields[i]:
        meta = fields[i].lstrip(":").split()
        status = meta[4] if len(meta) > 4 else "M"
        kind = status[:1]
        if kind in ("R", "C"):
            paths, i = [fields[i + 1], fields[i + 2]], i + 3
        else:
            paths, i = [fields[i + 1]], i + 2
        new_mode, new_blob = (meta[1], meta[3]) if len(meta) > 3 else ("", "")
        hows = {"A": ["added"], "D": ["deleted"], "R": ["renamed from", "renamed to"],
                "C": ["copied from", "copied to"], "T": ["changed type"]}.get(kind, ["modified"])
        for path, how in zip(paths, hows if len(hows) == len(paths) else hows * len(paths)):
            # By the name git records (what the working tree holds may differ from the change).
            hit = zone_of_name(path, found)
            if hit is not None:
                violations.append(Violation(hit.path, hit.zone, hit.why, how))
        if new_mode == "120000" and kind != "D":
            # A link: where it points is what it changes.
            code, target, _ = await _git(root, "cat-file", "blob", new_blob)
            link = target.decode(errors="replace").strip() if code == 0 else ""
            where = os.path.normpath((PurePosixPath(paths[-1]).parent / link).as_posix()) if link else ""
            hit = zone_of_name(where, found) if where else None
            if hit is not None or not link:
                violations.append(Violation(paths[-1], hit.zone if hit else "unreadable_change",
                                            hit.why if hit else "a link whose target cannot be read", "links to"))
        if kind != "A":
            violations += await _symbol_changes(root, found, base, head, paths[0], paths[-1], kind)
    return violations


async def _symbol_changes(root: Path, found: Manifest, base: str, head: Optional[str], old: str, new: str,
                          kind: str) -> List[Violation]:
    out: List[Violation] = []
    guards = symbols_in(old, root, found)
    if guards and kind != "D":
        # Beyond each guard's own source: the calls that make it hold, and its name.
        code, before, _ = await _git(root, "show", f"{base}:{old}")
        code_after, after, _ = await _git(root, "show", f"{head}:{new}" if head else f":{new}")
        if code == 0 and code_after == 0:
            out += guard_edge_changes(old, before.decode(errors="replace"), after.decode(errors="replace"), guards)
    for zone, symbol in guards:
        code, before, _ = await _git(root, "show", f"{base}:{old}")
        if code != 0:
            continue
        was = _symbol_source(before.decode(errors="replace"), symbol)
        if was is None:
            continue
        if kind == "D":
            now = None
        else:
            code, after, _ = await _git(root, "show", f"{head}:{new}" if head else f":{new}")
            now = _symbol_source(after.decode(errors="replace"), symbol) if code == 0 else None
        if now != was:
            out.append(Violation(old, zone.name, zone.why, f"symbol {symbol}"))
    return out


async def ratchet_failures(repo_root: Path, *, python: Optional[str] = None) -> List[str]:
    """The manifest's ratchet guard tests, run in *repo_root*: what failed
    ("" for each; none: all passed). A test that cannot be run is a failure."""
    found = manifest()
    if found.unreadable:
        return [f"the manifest cannot be read: {found.unreadable}"]
    tests = [t for t in found.ratchet_tests if (Path(repo_root) / t).exists()]
    missing = [t for t in found.ratchet_tests if t not in tests]
    if not tests:
        return [f"no ratchet test could be found ({', '.join(missing) or 'none declared'})"]
    process = await asyncio.create_subprocess_exec(
        python or sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests,
        cwd=str(repo_root), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await process.communicate()
    failed = [f"{t} is missing" for t in missing]
    if process.returncode != 0:
        lines = [line for line in out.decode(errors="replace").splitlines() if line.startswith(("FAILED", "ERROR"))]
        failed += lines or [f"the ratchet tests exited {process.returncode}"]
    return failed


async def gate_change(repo_root: Path, base: str, head: Optional[str] = None,
                      *, python: Optional[str] = None) -> List[str]:
    """Both checks a change must pass before it is committed, promoted or
    proposed: what it touches inside a zone, then the ratchet tests. What
    stops it, said ([] -- it may go on)."""
    violations = await diff_violations(repo_root, base, head)
    if violations:
        return [v.said() for v in violations]
    if not _holds_this_manifest(repo_root):
        # Another repository (a sibling's, a fixture's): the zones are this
        # one's paths and its ratchet tests are not there. What it changes
        # was still read against the zones above.
        return []
    return await ratchet_failures(repo_root, python=python)


def _holds_this_manifest(repo_root: Path) -> bool:
    """Is *repo_root* a checkout of the repository this manifest belongs to
    (it holds the manifest at the same place)?"""
    try:
        here = MANIFEST.resolve()
        mine = here.relative_to(here.parents[4])          # backend/core/ouroboros/governance/<manifest>
        return (Path(repo_root) / mine).exists()
    except Exception:  # noqa: BLE001 -- unsure: it is, and the ratchet runs
        return True


def holds_this_manifest(repo_root: Path) -> bool:
    """Is *repo_root* a checkout of the repository this manifest belongs to?"""
    return _holds_this_manifest(repo_root)


def goal_rules(source: str) -> Dict[str, Any]:
    """The rules for a goal from intake *source* (``ouroboros_goal_kinds`` in
    the policy file): its ``kind`` and whether it ``requires_production_change``
    -- a goal opened for a runtime defect is not done by a test alone. A
    source no kind claims: ``{}``. Unreadable: ``{}`` (the other gates stand)."""
    try:
        from backend.core import policy_file

        kinds = policy_file.section("ouroboros_goal_kinds") or {}
        for kind, spec in kinds.items():
            spec = spec if isinstance(spec, dict) else {}
            if str(source or "") in {str(s) for s in spec.get("sources") or ()}:
                return {"kind": str(kind), "requires_production_change": spec.get("requires_production_change") is True}
    except Exception:  # noqa: BLE001
        logger.debug("[ProtectedZones] goal kinds not read", exc_info=True)
    return {}


#: The commit trailer that carries a goal's kind from its commit to its promotion.
GOAL_KIND_TRAILER = "Goal-Kind"


def is_production_code(paths: Iterable[str]) -> List[str]:
    """Which of *paths* are not tests (``tests_only``): production code, which
    the engine never promotes by itself."""
    patterns = [_glob(p) for p in manifest().tests_only]
    return [p for p in paths if not any(g.match(str(p).casefold()) for g in patterns)]


def closed_modules(paths: Iterable[str], found: Optional[Manifest] = None) -> List[str]:
    """Which of *paths* (repo-relative) are under a ``closed_imports`` glob."""
    found = found or manifest()
    patterns = [_glob(p) for p in found.closed_imports]
    return [p for p in paths if any(g.match(str(p).casefold()) for g in patterns)]


def diagnostic_report(ctx: Any, violations: Sequence[Violation], directory: Optional[Path] = None) -> Path:
    """A read-only diagnostic for a person: what the operation was asked to
    do, what of it lies inside a zone and why that zone is held. Written to
    the state directory; its path."""

    folder = Path(directory) if directory is not None else state_dirs.get().ensure("data", "ouroboros_diagnostics")
    folder.mkdir(parents=True, exist_ok=True)
    op = str(getattr(ctx, "op_id", "") or "operation")
    path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^A-Za-z0-9_.-]', '_', op)[:64]}.md"
    lines = [f"# Read-only diagnostic: {op}", "",
             "The engine did not plan or generate a patch for this operation: what it would change lies inside a "
             "protected zone, which only a person may change.", "",
             "## What it was asked to do", "", str(getattr(ctx, "description", "") or "(no description)"), "",
             "## What lies inside a protected zone", ""]
    lines += [f"- `{v.path}` ({v.how}): **{v.zone}** -- {v.why}" for v in violations]
    lines += ["", "## Its targets", ""] + [f"- `{t}`" for t in getattr(ctx, "target_files", ()) or ()]
    evidence = str(getattr(ctx, "intake_evidence_json", "") or "")
    if evidence:
        lines += ["", "## Evidence it came with", "", "```json", evidence[:4000], "```"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _relative_name(rel_path: Any) -> str:
    """*rel_path* as one repo-relative POSIX name: separators unified, ``..``
    collapsed, a leading ``./`` (never a leading dot of the name) removed."""
    name = os.path.normpath(str(rel_path or "").replace("\\", "/")).replace("\\", "/")
    while name.startswith("./"):
        name = name[2:]
    return name.lstrip("/") or "."


def zone_of_name(rel_path: str, found: Optional[Manifest] = None) -> Optional[Violation]:
    """The zone a repo-relative *rel_path* is in, by its name alone (for a
    caller that has no repository root: a tool writing one file)."""
    found = found or manifest()
    name = _relative_name(rel_path)
    folded = name.casefold()
    for zone in found.zones:
        if any(_glob(p).match(folded) for p in zone.paths):
            return Violation(name, zone.name, zone.why)
    return None


def symbol_edits(rel_path: str, old_text: Optional[str], new_text: str,
                 found: Optional[Manifest] = None) -> List[Violation]:
    """The protected symbols of *rel_path* a write from *old_text* to
    *new_text* would change or remove -- or whose call edges it would cut,
    or whose name it would bind again."""
    found = found or manifest()
    folded = _relative_name(rel_path).casefold()
    out: List[Violation] = []
    guards = [(zone, symbol) for zone in found.zones for file, symbol in zone.symbols if file.casefold() == folded]
    if guards and old_text is not None:
        out += guard_edge_changes(rel_path, old_text, new_text, guards)
    for zone in found.zones:
        for file, symbol in zone.symbols:
            if file.casefold() != folded or old_text is None:
                continue
            was = _symbol_source(old_text, symbol)
            if was is not None and _symbol_source(new_text, symbol) != was:
                out.append(Violation(rel_path, zone.name, zone.why, f"symbol {symbol}"))
    return out


async def refuse_before_planning(orch: Any, ctx: Any, *, phase: str) -> Any:
    """The pre-plan gate, for a phase runner: None when the operation may go
    on; else -- its targets lie inside a zone -- the diagnostic is written,
    the operation ends ``protected_zone_read_only_diagnostic``, and the
    phase's result says so. Nothing is planned or generated for it.
    A gate that cannot be asked lets the operation on: the gates after
    generation (the change itself, the ratchet tests) still stand."""
    try:
        root = Path(getattr(orch._config, "execution_root", None) or orch._config.project_root)
        found = pre_plan_violations(tuple(getattr(ctx, "target_files", ()) or ())
                                    + tuple(getattr(ctx, "declared_targets", ()) or ()),
                                    root, getattr(ctx, "target_symbols", ()) or ())
    except Exception:  # noqa: BLE001
        logger.debug("[ProtectedZones] pre-plan gate not asked", exc_info=True)
        return None
    if not found:
        return None
    from backend.core.ouroboros.governance.ledger import OperationState
    from backend.core.ouroboros.governance.phase_runner import PhaseResult

    try:
        report = str(diagnostic_report(ctx, found))
    except Exception as exc:  # noqa: BLE001 -- the refusal stands without its report
        report = f"(not written: {type(exc).__name__})"
    logger.warning("[ProtectedZones] op=%s %s: %s -- read-only diagnostic %s", getattr(ctx, "op_id", "?"), phase,
                   "; ".join(v.said() for v in found)[:400], report)
    ended = ctx.advance(orch._l2_escape_terminal(ctx.phase), terminal_reason_code=DIAGNOSTIC)
    try:
        await orch._record_ledger(ended, OperationState.FAILED, {
            "reason": DIAGNOSTIC, "entry_phase": phase, "report": report,
            "zones": [{"path": v.path, "zone": v.zone, "how": v.how} for v in found]})
    except Exception:  # noqa: BLE001
        logger.debug("[ProtectedZones] ledger record not written", exc_info=True)
    return PhaseResult(next_ctx=ended, next_phase=None, status="fail", reason=DIAGNOSTIC,
                       artifacts={"diagnostic_report": report})


__all__ = ["DIAGNOSTIC", "MANIFEST", "Manifest", "Violation", "Zone", "canonical", "diagnostic_report",
           "GOAL_KIND_TRAILER", "diff_violations", "gate_change", "goal_rules", "guard_edge_changes", "holds_this_manifest",
           "is_production_code", "manifest", "pre_plan_violations",
           "ratchet_failures", "refuse_before_planning", "symbol_edits", "symbols_in", "zone_of", "zone_of_name"]
