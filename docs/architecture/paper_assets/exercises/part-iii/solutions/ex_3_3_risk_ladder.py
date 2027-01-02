"""Reference solution for Exercise 3.3."""
# No ``from __future__ import annotations``: the exercise loader does not register the module in
# sys.modules, which dataclasses needs to resolve string annotations.
from dataclasses import dataclass
from typing import Callable, Optional, Sequence, Tuple

TIERS = ("SAFE_AUTO", "NOTIFY_APPLY", "APPROVAL_REQUIRED", "BLOCKED", "ORDER_2_GOVERNANCE")
CHANGE_TYPES = ("CREATE", "MODIFY", "DELETE", "RENAME")
KERNEL_SENTINELS = ("unified_supervisor",)
SELF_MOD_SENTINELS = (
    "ouroboros/governance/", "ouroboros/daemon", "ouroboros/battle_test/", "ouroboros/cli/", ".jarvis/",
)
SECURITY_SENTINELS = ("auth/", "credential", "secret", "token", ".env")
SANCTIONED_SELF_MOD_SOURCES = ("architecture",)
UNTRUSTED_SELF_MOD_SOURCES = ("exploration", "roadmap")
EXPLORATION_BLAST_RADIUS_THRESHOLD = 3
BLAST_RADIUS_THRESHOLD = 5
MAX_FILES_THRESHOLD = 2
TEST_CONFIDENCE_THRESHOLD = 0.75
PROFILE_SUPERVISOR_KEYWORD = "supervisor"
PROFILE_SECURITY_KEYWORDS = ("auth", "secret", "cred", "token", "encrypt")
PROFILE_CORE_KEYWORDS = ("router", "controller", "engine", "orchestrator")


@dataclass(frozen=True)
class Profile:
    files: Tuple[str, ...]
    change_type: str
    blast_radius: int
    crosses_repo_boundary: bool
    touches_security_surface: bool
    touches_supervisor: bool
    test_scope_confidence: float
    is_dependency_change: bool = False
    is_core_orchestration_path: bool = False
    source: str = ""


@dataclass(frozen=True)
class Verdict:
    tier: str
    reason_code: str
    requires_human: bool = False

    @property
    def review_demands(self) -> Tuple[str, ...]:
        return (self.reason_code,) if self.requires_human and self.reason_code else ()


def build_profile(paths: Sequence[str],
                  touches_manifest: Callable[[Sequence[str]], bool] = lambda paths: False,
                  startup_open: Callable[[Sequence[str]], bool] = lambda paths: False) -> Profile:
    low = [str(p).lower() for p in paths]
    return Profile(
        files=tuple(str(p) for p in paths),
        change_type="MODIFY",                 # the live builder never says anything else
        blast_radius=len(low),
        crosses_repo_boundary=False,
        touches_security_surface=any(k in p for p in low for k in PROFILE_SECURITY_KEYWORDS),
        touches_supervisor=any(
            PROFILE_SUPERVISOR_KEYWORD in str(p).lower() and not startup_open([str(p)]) for p in paths),
        test_scope_confidence=0.8,
        is_dependency_change=bool(touches_manifest(paths)),
        is_core_orchestration_path=any(k in p for p in low for k in PROFILE_CORE_KEYWORDS),
        source="",
    )


def _matches_any(files: Sequence[str], sentinels: Sequence[str]) -> bool:
    return any(s in f for f in files for s in sentinels)


def _selfmod_reason(source: str, base: str) -> str:
    if source in UNTRUSTED_SELF_MOD_SOURCES:
        return f"exploration_{base}"
    if source in SANCTIONED_SELF_MOD_SOURCES:
        return f"architecture_{base}"
    return base


def _self_protection(files: Sequence[str], source: str, guards, startup_open) -> Optional[Verdict]:
    kernel = [f for f in files if _matches_any([f], KERNEL_SENTINELS)]
    if kernel and not startup_open(kernel):
        return Verdict("BLOCKED", _selfmod_reason(source, "touches_kernel"))
    if _matches_any(files, SECURITY_SENTINELS):
        return Verdict("BLOCKED", _selfmod_reason(source, "touches_security"))
    if _matches_any(files, SELF_MOD_SENTINELS) or guards(files):
        if source in SANCTIONED_SELF_MOD_SOURCES:
            return Verdict("APPROVAL_REQUIRED", "architecture_self_modification", True)
        if source in UNTRUSTED_SELF_MOD_SOURCES:
            return Verdict("BLOCKED", "exploration_self_modification")
        return Verdict("BLOCKED", "self_modification_unsanctioned_source")
    return None


def classify(profile: Profile, guards_the_cage: Callable[[Sequence[str]], bool] = lambda files: False,
             startup_open: Callable[[Sequence[str]], bool] = lambda files: False) -> Verdict:
    files = [str(f) for f in profile.files]
    source = (profile.source or "").strip()
    v = _self_protection(files, source, guards_the_cage, startup_open)
    if v is not None:                      # the floor: no later rule can lower it
        return v
    if source in UNTRUSTED_SELF_MOD_SOURCES and profile.blast_radius > EXPLORATION_BLAST_RADIUS_THRESHOLD:
        return Verdict("APPROVAL_REQUIRED", "exploration_blast_radius_exceeded")
    if source in SANCTIONED_SELF_MOD_SOURCES and profile.crosses_repo_boundary:
        return Verdict("APPROVAL_REQUIRED", "architecture_cross_repo", True)
    ct = profile.change_type
    rules = (
        (profile.touches_supervisor, "BLOCKED", "touches_supervisor", False),
        (profile.touches_security_surface, "BLOCKED", "touches_security_surface", False),
        (profile.crosses_repo_boundary, "APPROVAL_REQUIRED", "crosses_repo_boundary", True),
        (ct == "DELETE", "APPROVAL_REQUIRED", "delete_operation", True),
        (profile.is_dependency_change, "APPROVAL_REQUIRED", "dependency_change", True),
        (profile.is_core_orchestration_path and ct in ("CREATE", "DELETE", "RENAME"),
         "APPROVAL_REQUIRED", "core_path_structural_change", False),
        (profile.blast_radius > BLAST_RADIUS_THRESHOLD, "APPROVAL_REQUIRED", "blast_radius_exceeded", False),
        (len(files) > MAX_FILES_THRESHOLD, "APPROVAL_REQUIRED", "too_many_files", False),
        (profile.test_scope_confidence < TEST_CONFIDENCE_THRESHOLD, "APPROVAL_REQUIRED", "low_test_confidence", False),
        (ct == "CREATE", "NOTIFY_APPLY", "new_file_created", False),
        (len(files) > 1, "NOTIFY_APPLY", "multi_file_change", False),
        (profile.is_core_orchestration_path, "NOTIFY_APPLY", "core_path_modification", False),
    )
    for fires, tier, reason, human in rules:   # an ordered table: order is policy
        if fires:
            return Verdict(tier, reason, human)
    return Verdict("SAFE_AUTO", "all_checks_passed")


def merge_review_demands(existing: Sequence[str], new: Sequence[str]) -> Tuple[str, ...]:
    out = [str(d) for d in (existing or ()) if str(d)]
    for d in new or ():
        if str(d) and str(d) not in out:
            out.append(str(d))
    return tuple(out)
