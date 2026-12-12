"""I7 substrate export-ban CI check.

Structural enforcement of the invariant:

    The ``Attachment`` type and ``ctx.attachments`` field are consumable
    **only** by (a) ``VisionSensor``, (b) ``visual_verify.py``, and the
    narrow orchestrator / provider paths documented below. Any other
    module reading ``ctx.attachments`` is a spec violation.

Enforcement layers:

1. **CI walks the codebase's syntax trees** (this file). Any read of an
   ``attachments`` attribute -- on any object, by ``getattr``/``hasattr``,
   ``attrgetter`` or ``vars(x)[...]`` -- and any import of ``Attachment``,
   on one line or many, aliased or not, in a non-authorized module fails
   the build. It used to be a regular expression that saw five spellings
   of the object and no multi-line import (paper §114.8 #12).

2. **Provider serialization gate** (``providers._serialize_attachments``)
   — enforced by ``tests/governance/test_attachment_serialization.py``.

A producer outside the list (the intake hoist) builds records through
``op_context.admit_attachments``, the one attachment authority, which hands
back records without handing out the type.

The ban expires only via a dedicated spec review that graduates a new
consumer through its own 3-session arc. Adding a path to
``_AUTHORIZED_MODULES`` without that review is itself a violation.
"""
from __future__ import annotations

import ast
import pathlib
from typing import List

import pytest


# Repo root: tests/governance/test_attachment_export_ban.py → parents[2]
_ROOT = pathlib.Path(__file__).resolve().parents[2]


# The only modules permitted to reference ``ctx.attachments`` or siblings.
# Keep this set AS SMALL AS POSSIBLE. Any addition requires a spec review.
_AUTHORIZED_MODULES = frozenset(
    {
        # Definition site — the ``Attachment`` dataclass and
        # ``OperationContext.with_attachments`` live here.
        "backend/core/ouroboros/governance/op_context.py",
        # I7 sanctioned consumer — Visual VERIFY reads pre_apply /
        # post_apply attachments for deterministic + advisory checks.
        "backend/core/ouroboros/governance/visual_verify.py",
        # Serialization boundaries — Claude + Doubleword multi-modal
        # attachment serializers gated on purpose/route.
        "backend/core/ouroboros/governance/providers.py",
        "backend/core/ouroboros/governance/doubleword_provider.py",
        # Orchestrator + extracted VERIFY phase runner — capture pre_apply /
        # post_apply frames and hand them to visual_verify.run_if_triggered.
        "backend/core/ouroboros/governance/orchestrator.py",
        "backend/core/ouroboros/governance/phase_runners/slice4b_runner.py",
    }
)


# The field and the type the ban is about.
_FIELD = "attachments"
_TYPE = "Attachment"
_NAME_READERS = frozenset({"getattr", "hasattr", "setattr", "delattr", "attrgetter"})


def _named_constant(node: ast.AST, name: str) -> bool:
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        return False
    return node.value == name or node.value.startswith(name + ".")


def _call_name(node: ast.Call) -> str:
    func = node.func
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")


def _names_in_call(node: ast.Call, name: str) -> bool:
    """``getattr(x, "attachments")``, ``operator.attrgetter("attachments")`` and kin."""
    return _call_name(node) in _NAME_READERS and any(_named_constant(a, name) for a in node.args)


def _references(tree: ast.AST, name: str) -> List[int]:
    """Lines where *name* is reached as an attribute of anything: ``x.name``,
    ``getattr(x, "name")``, ``attrgetter("name")``, ``vars(x)["name"]``."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == name:
            lines.append(node.lineno)
        elif isinstance(node, ast.Call) and _names_in_call(node, name):
            lines.append(node.lineno)
        elif isinstance(node, ast.Subscript) and _named_constant(node.slice, name):
            lines.append(node.lineno)
    return lines


def _type_imports(tree: ast.AST) -> List[int]:
    """Lines that import the type under any spelling: one line or many, with or
    without an alias, absolute or relative, ``*`` from its module, or reached as
    ``module.Attachment`` / ``getattr(module, "Attachment")``."""
    lines = _references(tree, _TYPE)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            star_from_home = (node.module or "").endswith("op_context") and any(
                a.name == "*" for a in node.names
            )
            if star_from_home or any(a.name == _TYPE for a in node.names):
                lines.append(node.lineno)
    return sorted(lines)


def _reads(source: str) -> List[int]:
    return sorted(_references(ast.parse(source), _FIELD))


def _imports(source: str) -> List[int]:
    return _type_imports(ast.parse(source))


# Path substrings that indicate vendored / build / cache content we must
# never scan — third-party code carries its own unrelated ``.attachments``
# fields that would false-positive the walk.
_EXCLUDED_PATH_SUBSTRINGS: frozenset = frozenset(
    {
        "__pycache__",
        "/venv/",
        "/.venv/",
        "/site-packages/",
        "/node_modules/",
        "/.git/",
        "/build/",
        "/dist/",
        "/.tox/",
        "/.mypy_cache/",
        "/.pytest_cache/",
        "/.ruff_cache/",
    }
)


def _iter_backend_py_files():
    """Walk all *first-party* ``.py`` files under ``backend/``."""
    for path in _ROOT.glob("backend/**/*.py"):
        rel = path.relative_to(_ROOT).as_posix()
        rel_with_slashes = "/" + rel
        if any(skip in rel_with_slashes for skip in _EXCLUDED_PATH_SUBSTRINGS):
            continue
        yield path, rel


def _sweep(finder) -> List[str]:
    """``module: lines`` for every unauthorized module where *finder* finds something."""
    found = []
    for path, rel in _iter_backend_py_files():
        if rel in _AUTHORIZED_MODULES:
            continue
        try:
            lines = finder(path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, SyntaxError):
            continue  # test_every_backend_module_was_read fails on these
        if lines:
            found.append(f"{rel}: lines {lines}")
    return found


# ---------------------------------------------------------------------------
# CI checks
# ---------------------------------------------------------------------------


def test_no_unauthorized_attachment_reads():
    """Reject any non-authorized module that reads ``.attachments`` of anything."""
    violations = _sweep(_reads)
    assert not violations, (
        "I7 substrate export-ban violation — the following modules read "
        "the attachments field without authorization:\n\n"
        + "\n".join(violations)
        + "\n\nAttachment data is exclusive to VisionSensor + Visual VERIFY. "
        "Add a module to _AUTHORIZED_MODULES ONLY after a dedicated spec "
        "review graduates a new consumer through its own 3-session arc. "
        "See docs/superpowers/specs/2026-04-18-vision-sensor-verify-design.md "
        "§Invariant I7."
    )


def test_no_unauthorized_attachment_imports():
    """Reject any non-authorized module that imports ``Attachment`` under any spelling."""
    violations = _sweep(_imports)
    assert not violations, (
        "I7 violation — modules importing Attachment without authorization: "
        f"{violations}. See spec §Invariant I7."
    )


def test_every_backend_module_was_read():
    """A module the walk cannot parse would be skipped in silence: none may be."""
    unparsed = []
    for path, rel in _iter_backend_py_files():
        try:
            ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            unparsed.append(rel)
    assert not unparsed, f"backend modules the export-ban walk cannot parse: {unparsed}"


def test_authorized_modules_set_is_tight():
    """Meta-invariant: the authorization list is small and documented."""
    assert len(_AUTHORIZED_MODULES) <= 6, (
        f"I7 authorization list exceeds 6 entries ({len(_AUTHORIZED_MODULES)}). "
        "Each addition demands a dedicated spec review — raising this "
        "ceiling without one is itself a violation."
    )


def test_authorized_modules_exist_on_disk():
    """Sanity: every authorized path must actually exist on disk."""
    missing_required = [rel for rel in _AUTHORIZED_MODULES if not (_ROOT / rel).exists()]
    assert not missing_required, f"Authorized modules missing on disk: {missing_required}"


# ---------------------------------------------------------------------------
# Canary tests — prove the walk works
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "snippet",
    [
        "def f(ctx): return ctx.attachments[0]",
        "for a in ctx.attachments: pass",
        "op.attachments",
        "operation_context.attachments",
        "context.attachments",
        "self.ctx.attachments",
        "c = ctx\nx = c.attachments",
        "getattr(ctx, 'attachments', ())",
        'getattr(context, "attachments")',
        "hasattr(ctx, 'attachments')",
        "operator.attrgetter('attachments')(ctx)",
        "attrgetter('attachments.0')(ctx)",
        "vars(ctx)['attachments']",
        "ctx.__dict__['attachments']",
    ],
)
def test_canary_read_walk_detects_violation(snippet):
    """Negative control — the walk must fire on every read shape."""
    assert _reads(snippet), f"walk missed: {snippet!r}"


@pytest.mark.parametrize(
    "snippet",
    [
        "context.attachments_metadata",
        "attachments = []",
        "some_other.attachments_field",
        "# ctx.attachments in a comment",
        '"""ctx.attachments in a docstring"""',
        "ctx = ctx.with_attachments(kept)",
        "getattr(ctx, 'op_id', '')",
    ],
)
def test_canary_read_walk_tolerates_non_violations(snippet):
    """Positive control — the walk must not fire on unrelated code."""
    assert not _reads(snippet), f"walk fired on {snippet!r}"


@pytest.mark.parametrize(
    "snippet",
    [
        "from backend.core.ouroboros.governance.op_context import Attachment",
        "from backend.core.ouroboros.governance.op_context import (\n"
        "    Attachment,\n"
        "    OperationContext,\n"
        ")",
        "from backend.core.ouroboros.governance.op_context import Attachment as A",
        "from ..op_context import (\n    OperationContext,\n    Attachment as _A,\n)",
        "from backend.core.ouroboros.governance.op_context import *",
        "import backend.core.ouroboros.governance.op_context as oc\nX = oc.Attachment",
        "from backend.core.ouroboros.governance import op_context\nop_context.Attachment.from_file",
        "getattr(op_context, 'Attachment')",
    ],
)
def test_canary_import_walk_detects_violation(snippet):
    assert _imports(snippet), f"walk missed: {snippet!r}"


@pytest.mark.parametrize(
    "snippet",
    [
        "from backend.core.ouroboros.governance.op_context import OperationContext",
        "from backend.core.ouroboros.governance.op_context import admit_attachments",
        "AttachmentRefused = ValueError",
        "from backend.core.ouroboros.governance.attachment_admission import AttachmentRefused",
    ],
)
def test_canary_import_walk_tolerates_non_violations(snippet):
    assert not _imports(snippet), f"walk fired on {snippet!r}"
