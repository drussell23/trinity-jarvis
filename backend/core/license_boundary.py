"""license_boundary - which dependencies are copyleft, and the rule that keeps
them out of what JARVIS is licensed and shipped as.

JARVIS is proprietary while its repository is private; which licence it takes
later is the operator's (an Apache-2.0 decision is held, 2026-11-30). Either
way, a few of the packages it can use must never be inside a JARVIS build:
``ultralytics`` and its two companions are AGPL-3.0 and ``piper-tts`` is
GPL-3.0 -- bundled, they would decide JARVIS's licence for it. Using them on
the operator's own Mac is fine; shipping them is not. Weak-copyleft packages (LGPL, MPL) may be used
unmodified as libraries, and are listed so their notices travel with a build.

THE RULE (``THIRD_PARTY_NOTICES.md`` is its record; ``tests/core/test_license_boundary.py`` holds it)
------------------------------------------------------------------------------------------------------
* every installed copyleft distribution is listed in the notices, as strong
  or weak copyleft -- a new one cannot arrive unnoticed;
* a strong-copyleft distribution is declared only in the requirement files
  its row names, and none of those is installed unconditionally
  (:func:`unconditional_requirement_files`);
* it is imported only by the first-party files its row names, and every
  such import is optional: inside a function, or in a ``try`` that handles
  ``ImportError`` -- JARVIS starts, and works, without it.

Standard library only; it reads metadata and source and changes nothing.
"""
from __future__ import annotations

import ast
import importlib.metadata as metadata
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

STRONG = "strong"
WEAK = "weak"
_RANK = {None: 0, WEAK: 1, STRONG: 2}

#: Weak copyleft first: "GNU Library or Lesser General Public License" also
#: says "General Public License".
_WEAK = re.compile(r"\bLGPL|Lesser General Public|Library General Public"
                   r"|\bMPL\b|MPL-|Mozilla Public|\bEPL\b|EPL-|Eclipse Public|\bCDDL", re.I)
_STRONG = re.compile(r"\bA?GPL\b|\bA?GPL-|\bA?GPLv|General Public License|Affero", re.I)
_OR = re.compile(r"\s+OR\s+")


def canonical(name: str) -> str:
    """A distribution name as PEP 503 compares it."""
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def _term(text: str) -> Optional[str]:
    if _WEAK.search(text):
        return WEAK
    if _STRONG.search(text):
        return STRONG
    return None


def classify(licence: str) -> Optional[str]:
    """STRONG, WEAK or None (permissive or unknown) for a licence string.
    An SPDX ``OR`` offers a choice: the least restrictive alternative
    counts. Anything else names terms that all apply: the most restrictive
    counts."""
    text = str(licence or "").strip()
    if not text:
        return None
    alternatives = _OR.split(text) if _OR.search(text) and "(" not in text else [text]
    kinds = []
    for alternative in alternatives:
        terms = [_term(part) for part in re.split(r"\s+AND\s+|;|\n", alternative) if part.strip()]
        kinds.append(max(terms, key=_RANK.__getitem__, default=None))
    return min(kinds, key=_RANK.__getitem__)


def licence_of(dist: "metadata.Distribution") -> str:
    """What a distribution says its licence is: its SPDX expression, else its
    ``License`` field (when it is a name, not the whole text), else its
    licence classifiers."""
    meta = dist.metadata
    expression = (meta.get("License-Expression") or "").strip()
    if expression:
        return expression
    declared = (meta.get("License") or "").strip()
    if declared and len(declared) <= 120 and "\n" not in declared and declared.upper() != "UNKNOWN":
        return declared
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    return "; ".join(classifiers)


def installed() -> Dict[str, Tuple[str, Optional[str]]]:
    """Every distribution in this interpreter's environment: canonical name ->
    (licence, STRONG | WEAK | None)."""
    out: Dict[str, Tuple[str, Optional[str]]] = {}
    for dist in metadata.distributions():
        name = dist.metadata.get("Name")
        if name:
            text = licence_of(dist)
            out[canonical(name)] = (text, classify(text))
    return out


@dataclass(frozen=True)
class Row:
    """One dependency the notices list."""
    name: str
    kind: str
    licence: str
    modules: Tuple[str, ...]
    declared_in: Tuple[str, ...]
    imported_by: Tuple[str, ...]


_HEADINGS = {"## strong copyleft": STRONG, "## weak copyleft": WEAK}


def _cell(text: str) -> Tuple[str, ...]:
    """The backticked items of a table cell ("—": none)."""
    return tuple(re.findall(r"`([^`]+)`", text))


def documented(notices: str) -> Dict[str, Row]:
    """The copyleft rows of ``THIRD_PARTY_NOTICES.md``: the table under each
    of "## Strong copyleft" and "## Weak copyleft", whose columns are
    distribution | licence | modules | declared in | imported by."""
    rows: Dict[str, Row] = {}
    kind: Optional[str] = None
    for line in notices.splitlines():
        if line.startswith("## "):
            kind = next((k for h, k in _HEADINGS.items() if line.lower().startswith(h)), None)
            continue
        if kind is None or not line.startswith("|") or set(line) <= set("|-: "):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 5 or not cells[0].startswith("`"):
            continue                                   # the header row, or not a row of this table
        (name,) = _cell(cells[0])
        rows[canonical(name)] = Row(canonical(name), kind, cells[1], _cell(cells[2]), _cell(cells[3]),
                                    _cell(cells[4]))
    return rows


_REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def declared_in(manifests: Iterable[Tuple[str, str]], name: str) -> Set[str]:
    """Which of *manifests* ((path, text) of requirement files) declare
    distribution *name*."""
    want = canonical(name)
    found = set()
    for path, text in manifests:
        for line in text.splitlines():
            # A requirement line starts with its name: comments ("#") and
            # options ("-r", "--hash") never match.
            m = _REQUIREMENT.match(line)
            if m and canonical(m.group(1)) == want:
                found.add(path)
    return found


def unconditional_requirement_files(root: Path) -> List[Path]:
    """The requirement files installed whatever is switched on: the
    always-installed dependency shards (``trinity_env``) and every file a
    Body venv is synced from (``body_environment``)."""
    from backend.core import body_environment
    from backend.core.ouroboros.cli import trinity_env
    files = [Path(root) / "deploy" / "requirements" / name for name in trinity_env.always_shard_files()]
    files += [Path(p) for p in body_environment.synced_requirement_files()]
    return files


@dataclass(frozen=True)
class Site:
    """A first-party import of a module: where, and whether JARVIS can do without it."""
    path: str
    line: int
    module: str
    optional: bool


_HANDLES_IMPORT = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}


def _handles_import_error(node: ast.Try) -> bool:
    for handler in node.handlers:
        if handler.type is None:
            return True
        names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        if any(isinstance(n, ast.Name) and n.id in _HANDLES_IMPORT for n in names):
            return True
    return False


def import_sites(source: str, path: str, modules: Sequence[str]) -> List[Site]:
    """Every import in *source* of one of *modules* (top-level names), and
    whether it is optional: in a function's body (it runs only when asked
    for) or in a ``try`` that handles ``ImportError``."""
    wanted = set(modules)
    if not wanted or not any(m in source for m in wanted):
        return []
    tree = ast.parse(source, filename=path)
    sites: List[Site] = []

    def visit(node: ast.AST, optional: bool) -> None:
        for child in ast.iter_child_nodes(node):
            inner = optional or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
            if isinstance(node, ast.Try) and child in node.body and _handles_import_error(node):
                inner = True
            if isinstance(child, ast.Import):
                for alias in child.names:
                    top = alias.name.split(".")[0]
                    if top in wanted:
                        sites.append(Site(path, child.lineno, top, inner))
            elif isinstance(child, ast.ImportFrom) and child.level == 0 and child.module:
                top = child.module.split(".")[0]
                if top in wanted:
                    sites.append(Site(path, child.lineno, top, inner))
            visit(child, inner)
    visit(tree, False)
    return sites


def modules_of(row: Row) -> Tuple[str, ...]:
    """The top-level import names of a row's distribution: what it installs
    here, else what the row says."""
    found = sorted(m for m, dists in metadata.packages_distributions().items()
                   if any(canonical(d) == row.name for d in dists))
    return tuple(found) or row.modules


def excluded_from_distribution(notices: str) -> List[str]:
    """The distributions a JARVIS build must not contain (strong copyleft)."""
    return sorted(name for name, row in documented(notices).items() if row.kind == STRONG)


__all__ = ["STRONG", "WEAK", "Row", "Site", "canonical", "classify", "declared_in", "documented",
           "excluded_from_distribution", "import_sites", "installed", "licence_of", "modules_of",
           "unconditional_requirement_files"]
