"""Reference solution for Exercise 4.1 (protected paths, §20.9, §21.4)."""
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
    raw = (raw or "").strip()
    if not raw:
        return ()
    return tuple(s.strip() for s in raw.split(",") if s.strip())


def fold(text: str) -> str:
    # Both sides are folded: on a case-insensitive file system .Env IS .env.
    s = str(text).replace("\\", "/")
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", s).casefold())


def protection_forms(path: str) -> Tuple[str, ...]:
    raw = fold(path)
    if not raw:
        return ("",)
    norm = posixpath.normpath(raw)
    if raw.endswith("/") and not norm.endswith("/"):
        norm += "/"                  # directory patterns such as node_modules/ need it
    return (raw,) if norm == raw else (raw, norm)


def _first_match(path: str, patterns: Sequence[str]) -> Optional[str]:
    forms = protection_forms(path)
    for pat in patterns:
        if pat and any(fold(pat) in f for f in forms):
            return pat
    return None


def is_protected_path(rel_path: str, extra: Sequence[str] = (),
                      user_pref: Sequence[str] = ()) -> Optional[str]:
    if not rel_path:
        return "empty path"          # no path is the unsafe answer, so refuse
    layers = ((PROTECTED_PATH_SUBSTRINGS, ""), (extra, " (env)"), (user_pref, " (user_pref memory)"))
    for patterns, suffix in layers:
        pat = _first_match(rel_path, patterns)
        if pat is not None:
            return f"protected path pattern {pat!r} matched{suffix}"
    return None


def sentinel_matches(path: str, sentinel: str) -> bool:
    # A later occurrence can sit at a boundary even when the first does not
    # ("x/risk_engine_helpers/risk_engine.py"), so walk every occurrence.
    key = fold(sentinel)
    if not key:
        return False
    for form in protection_forms(path):
        idx = form.find(key)
        while idx != -1:
            after = idx + len(key)
            if after >= len(form) or form[after] in (".", "/"):
                return True
            idx = form.find(key, idx + 1)
    return False


def policy_resolve(path_arg: str, repo_root: Path) -> Optional[Path]:
    try:
        p = Path(path_arg)
        resolved = (p if p.is_absolute() else repo_root / p).resolve()
        # relative_to is a component-wise prefix test on two resolved paths:
        # /repo2/x is not under /repo, which a bare startswith would get wrong.
        resolved.relative_to(repo_root.resolve())
        return resolved
    except (ValueError, OSError):
        return None


def string_contained(real: str, root: str, sep: str = "/") -> bool:
    # The separator is what makes the string test component-safe.
    return real == root or real.startswith(root + sep)


def apply_time_reason(rel_norm: str) -> Optional[str]:
    for sentinel in IMMUTABLE_GOVERNANCE_SENTINELS:
        if sentinel_matches(rel_norm, sentinel):
            return f"immutable governance write blocked: {rel_norm}"
    prot = is_protected_path(rel_norm)
    if prot:
        return f"protected path write blocked: {rel_norm} ({prot})"
    return None
