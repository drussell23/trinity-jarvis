"""Exercise 3.3 — the CLASSIFY rule ladder, first match wins (§9.3).

``RiskEngine.classify`` (risk_engine.py:549) assigns a tier by evaluating rules in a fixed order
and returning on the first that matches. Self-protection comes first
(``_self_protection_verdict``, risk_engine.py:451), then two source rules, then thirteen
general rules (risk_engine.py:633-733). The live phase feeds it the profile built by
``Orchestrator._build_profile`` (orchestrator.py:12594). All lines are at ``8204e1fb54``.

Left out: the delegated-provenance branch (off by default, and it needs a signed roadmap), env
knobs that add sentinels or change thresholds, and the disk check ``_guards_the_cage``
(risk_engine.py:412), the dependency-manifest check ``_touches_dependency_manifest``
(orchestrator.py:193) and ``startup_open`` (self_landing.py:95), which reads the operator's policy.
You receive those three as callables instead.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_3
Use only the standard library.
"""
# No ``from __future__ import annotations``: the exercise loader does not register the module in
# sys.modules, which dataclasses needs to resolve string annotations.
from dataclasses import dataclass
from typing import Callable, Optional, Sequence, Tuple

# Tiers in severity order (RiskTier, risk_engine.py:42; ORDER_2_GOVERNANCE is never assigned here).
TIERS = ("SAFE_AUTO", "NOTIFY_APPLY", "APPROVAL_REQUIRED", "BLOCKED", "ORDER_2_GOVERNANCE")
CHANGE_TYPES = ("CREATE", "MODIFY", "DELETE", "RENAME")         # ChangeType, risk_engine.py:98

# Substring sentinels (risk_engine.py:266-315). Matching is case-sensitive ``sentinel in path``.
KERNEL_SENTINELS = ("unified_supervisor",)
SELF_MOD_SENTINELS = (
    "ouroboros/governance/", "ouroboros/daemon", "ouroboros/battle_test/", "ouroboros/cli/", ".jarvis/",
)
SECURITY_SENTINELS = ("auth/", "credential", "secret", "token", ".env")
SANCTIONED_SELF_MOD_SOURCES = ("architecture",)                 # risk_engine.py:325
UNTRUSTED_SELF_MOD_SOURCES = ("exploration", "roadmap")         # risk_engine.py:328

EXPLORATION_BLAST_RADIUS_THRESHOLD = 3                          # risk_engine.py:338
BLAST_RADIUS_THRESHOLD = 5        # OUROBOROS_BLAST_RADIUS_THRESHOLD default
MAX_FILES_THRESHOLD = 2           # OUROBOROS_MAX_FILES_THRESHOLD default
TEST_CONFIDENCE_THRESHOLD = 0.75  # OUROBOROS_TEST_CONFIDENCE_THRESHOLD default

# The live profile builder's lower-cased keyword lists (orchestrator.py:12604-12612).
PROFILE_SUPERVISOR_KEYWORD = "supervisor"
PROFILE_SECURITY_KEYWORDS = ("auth", "secret", "cred", "token", "encrypt")
PROFILE_CORE_KEYWORDS = ("router", "controller", "engine", "orchestrator")


@dataclass(frozen=True)
class Profile:
    """OperationProfile (risk_engine.py:127) with paths as strings and change_type as a name."""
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
    """RiskClassification (risk_engine.py:180) without the policy version."""
    tier: str
    reason_code: str
    requires_human: bool = False

    @property
    def review_demands(self) -> Tuple[str, ...]:
        return (self.reason_code,) if self.requires_human and self.reason_code else ()


def build_profile(paths: Sequence[str],
                  touches_manifest: Callable[[Sequence[str]], bool] = lambda paths: False,
                  startup_open: Callable[[Sequence[str]], bool] = lambda paths: False) -> Profile:
    """The live profile for an op targeting ``paths`` (``_build_profile`` with provenance off).

    ``change_type="MODIFY"``, ``blast_radius=len(paths)``, no repo crossing,
    ``test_scope_confidence=0.8``, ``source=""``. ``is_dependency_change`` is
    ``touches_manifest(paths)``. ``touches_security_surface`` and ``is_core_orchestration_path`` are
    true when any LOWER-CASED path contains any of the keywords above. ``touches_supervisor`` is true
    when some path, lower-cased, contains its keyword and ``startup_open([path])``, asked with that
    one path as written, is false (orchestrator.py:187). O(len(paths)).
    """
    raise NotImplementedError


def classify(profile: Profile, guards_the_cage: Callable[[Sequence[str]], bool] = lambda files: False,
             startup_open: Callable[[Sequence[str]], bool] = lambda files: False) -> Verdict:
    """The tier for ``profile``, first match wins. ``source`` is stripped before use.

    Self-protection, on the file strings:
      S1 some files match a kernel sentinel and ``startup_open`` of exactly those files, in order, is
         false -> BLOCKED (``_kernel_closed``, risk_engine.py:370). When it is true, S1 passes and every
         later rule still applies. S2 any security sentinel -> BLOCKED. Their reason is
         ``touches_kernel`` / ``touches_security``, prefixed ``exploration_`` for an untrusted source
         and ``architecture_`` for the sanctioned one (``_selfmod_reason``, risk_engine.py:539).
      S3 any self-mod sentinel, or ``guards_the_cage(files)``:
         sanctioned source -> APPROVAL_REQUIRED ``architecture_self_modification``, requires_human;
         untrusted source -> BLOCKED ``exploration_self_modification``;
         any other source  -> BLOCKED ``self_modification_unsanctioned_source``.
    Source rules: E4 untrusted source and blast_radius > 3 -> APPROVAL_REQUIRED
      ``exploration_blast_radius_exceeded``; A3 sanctioned source and crosses_repo_boundary ->
      APPROVAL_REQUIRED ``architecture_cross_repo``, requires_human.
    General rules, in order (reason in brackets; * means requires_human):
      touches_supervisor -> BLOCKED [touches_supervisor]; touches_security_surface -> BLOCKED
      [touches_security_surface]; crosses_repo_boundary -> APPROVAL_REQUIRED [crosses_repo_boundary*];
      DELETE -> APPROVAL_REQUIRED [delete_operation*]; is_dependency_change -> APPROVAL_REQUIRED
      [dependency_change*]; core path and CREATE/DELETE/RENAME -> APPROVAL_REQUIRED
      [core_path_structural_change]; blast_radius > 5 -> APPROVAL_REQUIRED [blast_radius_exceeded];
      more than 2 files -> APPROVAL_REQUIRED [too_many_files]; test confidence < 0.75 ->
      APPROVAL_REQUIRED [low_test_confidence]; CREATE -> NOTIFY_APPLY [new_file_created]; more than
      1 file -> NOTIFY_APPLY [multi_file_change]; core path -> NOTIFY_APPLY [core_path_modification];
      otherwise SAFE_AUTO [all_checks_passed].
    ``guards_the_cage`` is called at most once, and only when S1 and S2 passed
    and no self-mod sentinel matched (``or`` short-circuits). O(files x sentinels).
    """
    raise NotImplementedError


def merge_review_demands(existing: Sequence[str], new: Sequence[str]) -> Tuple[str, ...]:
    """``existing`` (as strings, empties dropped) then each non-empty new demand not already present,
    in order: the add-only union of op_context.py:1165. O(n^2) is acceptable at this size."""
    raise NotImplementedError
