"""Exercise 4.1 — protected paths: three matchers and a containment proof (§20.9, §21.4).

Venom's write tools are refused on a protected path. The tool policy and the
write handlers use a substring test on case-folded forms (``tool_executor._is_protected_path``
through ``path_protection``);
APPLY adds a boundary-anchored test for twelve governance modules
(``change_engine._sentinel_matches_path``); and before any of that the policy
proves that a path lies inside the repository (``_safe_resolve_policy``).
Implement all of them, then the APPLY-time combination of the two lists.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-iv -k ex_4_1
Use only the standard library.
"""
from __future__ import annotations

import posixpath
import unicodedata
from pathlib import Path
from typing import Optional, Sequence, Tuple

# tool_executor.py:556-611 — the hard-coded list, in order (41 entries).
PROTECTED_PATH_SUBSTRINGS: Tuple[str, ...] = (
    ".git/", "/.git", ".env", "credentials", "secret", "node_modules/", ".venv/",
    "venv/", ".ssh/", "id_rsa", "id_ed25519", ".aws/", ".gcp/", ".pypirc", ".netrc",
    ".jarvis/", ".ouroboros/",
    "ouroboros/governance/semantic_guardian",
    "ouroboros/governance/tool_executor",
    "ouroboros/governance/change_engine",
    "ouroboros/governance/path_protection",
    "ouroboros/governance/sandbox_exec",
    "ouroboros/governance/risk_engine",
    "ouroboros/governance/risk_tier_floor",
    "ouroboros/governance/semantic_firewall",
    "ouroboros/governance/scoped_tool_access",
    "ouroboros/governance/orchestrator",
    "ouroboros/governance/governed_loop_service",
    "ouroboros/governance/intake/unified_intake_router",
    "ouroboros/governance/audit_ratchet",
    "ouroboros/battle_test/surface_reachability",
    "ouroboros/battle_test/source_assertion_audit",
    "ouroboros/governance/intake/sensors/audit_drift_sensor",
    "ouroboros/governance/function_length",
    "ouroboros/governance/funclen_repl",
    "ouroboros/governance/mcp_sandbox",
    "ouroboros/governance/mcp_tool_client",
    "ouroboros/governance/external_telemetry_guard",
    "backend/mavsim/",
    "backend/core/mcp_service",
    "backend/core/spatial/",
)

# change_engine.py:111-124 — the immutable governance sentinels (12 entries).
IMMUTABLE_GOVERNANCE_SENTINELS = frozenset({
    "backend/core/ouroboros/governance/change_engine",
    "backend/core/ouroboros/governance/path_protection",
    "backend/core/ouroboros/governance/sandbox_exec",
    "backend/core/ouroboros/governance/semantic_guardian",
    "backend/core/ouroboros/governance/tool_executor",
    "backend/core/ouroboros/governance/risk_engine",
    "backend/core/ouroboros/governance/risk_tier_floor",
    "backend/core/ouroboros/governance/semantic_firewall",
    "backend/core/ouroboros/governance/scoped_tool_access",
    "backend/core/ouroboros/governance/orchestrator",
    "backend/core/ouroboros/governance/governed_loop_service",
    "backend/core/ouroboros/governance/intake/unified_intake_router",
})


def parse_extra(raw: str) -> Tuple[str, ...]:
    """Parse ``JARVIS_VENOM_PROTECTED_PATHS``: comma-separated, each item stripped,
    empty items dropped, order kept. ``""`` or whitespace only gives ``()``."""
    raise NotImplementedError


def is_protected_path(rel_path: str, extra: Sequence[str] = (),
                      user_pref: Sequence[str] = ()) -> Optional[str]:
    """The reason ``rel_path`` may not be written, or ``None`` (``_is_protected_path``).

    * An empty path returns ``"empty path"``.
    * The path is compared in its ``protection_forms`` and each pattern in its ``fold``
      form (``path_protection``), so case, backslashes and ``..`` cannot hide a match.
    * The three layers are scanned in order: ``PROTECTED_PATH_SUBSTRINGS``, then
      ``extra`` (the env list), then ``user_pref`` (FORBIDDEN_PATH memories). The
      first pattern that occurs as a substring anywhere in the path wins, and the
      reason is ``f"protected path pattern {pat!r} matched"`` with the suffix
      ``" (env)"`` or ``" (user_pref memory)"`` for the second and third layer.
    * The real function then consults a fourth layer, the protected-zones manifest
      (``protected_zones.zone_of_name``); it is not modelled here.
    O(P * L) for P patterns and a path of length L.
    """
    raise NotImplementedError


def fold(text: str) -> str:
    """``path_protection.fold``: backslashes become ``/``, then Unicode caseless form
    (NFD, ``casefold``, NFC). Applied to both the path and the pattern."""
    raise NotImplementedError


def protection_forms(path: str) -> Tuple[str, ...]:
    """``path_protection.protection_forms``: the folded path, plus its
    ``posixpath.normpath`` form when that differs (a trailing ``/`` is kept).
    ``""`` gives ``("",)``."""
    raise NotImplementedError


def sentinel_matches(path: str, sentinel: str) -> bool:
    """``_sentinel_matches_path`` (``path_protection.matches_at_boundary``): True iff,
    in some form of ``path``, some occurrence of the folded ``sentinel`` is followed by
    ``'.'``, ``'/'`` or the end of the string. Every occurrence must be tried, not only
    the first. O(len(path) * len(sentinel)) worst case.
    """
    raise NotImplementedError


def policy_resolve(path_arg: str, repo_root: Path) -> Optional[Path]:
    """``_safe_resolve_policy``: resolve ``path_arg`` (relative to ``repo_root`` unless
    absolute) with ``Path.resolve()``, which folds ``..`` and follows symlinks, then
    prove containment with ``relative_to(repo_root.resolve())``. Return the resolved
    path, or ``None`` on ``ValueError`` or ``OSError``. Never raises.
    """
    raise NotImplementedError


def string_contained(real: str, root: str, sep: str = "/") -> bool:
    """The string form of the containment test used by ``assert_write_path_allowed``:
    True iff ``real == root`` or ``real`` starts with ``root + sep``. Both arguments are
    already canonical (no ``..``, no trailing separator)."""
    raise NotImplementedError


def apply_time_reason(rel_norm: str) -> Optional[str]:
    """Steps 2 and 3 of ``assert_write_path_allowed`` on a canonical repo-relative path
    (simplified: the real code also tests the absolute path against the sentinels).

    If any sentinel matches at a boundary, return
    ``f"immutable governance write blocked: {rel_norm}"``. Otherwise, if
    ``is_protected_path(rel_norm)`` gives a reason r, return
    ``f"protected path write blocked: {rel_norm} ({r})"``. Otherwise ``None``.
    """
    raise NotImplementedError
