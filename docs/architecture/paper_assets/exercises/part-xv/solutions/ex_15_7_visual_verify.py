"""Exercise 15.7 — Visual VERIFY: trigger, first-miss-wins battery, asymmetric clamp (§92.11).
Reference solution.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xv -k ex_15_7
Use only the standard library.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence, Tuple

FRONTEND_EXTENSIONS = frozenset({".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss", ".html", ".htm"})
CLASSIFIABLE_EXTENSIONS = frozenset(FRONTEND_EXTENSIONS | {
    ".py", ".rb", ".php", ".go", ".rs", ".java", ".kt", ".scala",
    ".cs", ".fs", ".fsx", ".clj", ".cljs", ".cljc",
    ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx",
    ".swift", ".m", ".mm", ".ts", ".js", ".mjs", ".cjs",
    ".dart", ".elm", ".ex", ".exs", ".erl", ".hrl",
    ".hs", ".lua", ".pl", ".pm", ".r", ".jl", ".nim", ".zig",
})
HIGH_RISK_TIERS = ("notify_apply", "approval_required", "blocked")
RED_RESULTS = ("failed", "fail", "red")

VERDICT_PASS, VERDICT_FAIL, VERDICT_SKIPPED = "pass", "fail", "skipped"
TRIGGER_UI_FILES = "ui_files"
TRIGGER_PLAN_UI_AFFECTED = "plan_ui_affected"
TRIGGER_ZERO_TEST_COVERAGE = "zero_test_coverage"
TRIGGER_NOT_UI_AFFECTED = "not_ui_affected"
CHECK_APP_CRASHED = "app_crashed"
CHECK_BLANK_SCREEN = "blank_screen"
CHECK_HASH_UNCHANGED = "hash_unchanged"
CHECK_HASH_SCRAMBLED = "hash_scrambled"
CHECK_NO_PRE_FRAME = "no_pre_frame"
CHECK_NO_POST_FRAME = "no_post_frame"
CHECK_DETERMINISTIC_PASS = "deterministic_pass"


@dataclass(frozen=True)
class Config:
    min_variance: float = 0.01
    hash_distance_min: float = 0.0
    hash_distance_max: float = 0.9
    max_image_bytes: int = 10 * 1024 * 1024


@dataclass(frozen=True)
class Result:
    verdict: str
    check: str


# The default probes of visual_verify.py:312-365 (given; the orchestrator passes no others).
def default_hash_fn(frame_bytes: bytes) -> str:
    return hashlib.sha256(frame_bytes).hexdigest()


def default_hash_distance(a: str, b: str) -> float:
    return 0.0 if a == b else 1.0


def default_variance_fn(frame_bytes: bytes) -> float:
    return 0.0 if not frame_bytes else len(set(frame_bytes)) / 256.0


def default_app_alive_fn(app_id: Optional[str]) -> bool:
    return True


def ext(path: str) -> str:
    if not path:
        return ""
    base = path.replace("\\", "/").rsplit("/", 1)[-1]
    dot = base.rfind(".")
    return "" if dot <= 0 else base[dot:].lower()   # dotfiles like ".env" have no extension


def should_run(target_files: Sequence[str], *, plan_ui_affected: bool = False,
               test_targets_resolved: Optional[Sequence[str]] = None,
               risk_tier: Optional[str] = None) -> Tuple[bool, str]:
    if any(ext(f) in FRONTEND_EXTENSIONS for f in target_files):
        return (True, TRIGGER_UI_FILES)
    # Structured negative: classifiable evidence beats the prose hint and the risk fallback.
    if target_files and any(ext(f) in CLASSIFIABLE_EXTENSIONS for f in target_files):
        return (False, TRIGGER_NOT_UI_AFFECTED)
    if plan_ui_affected:
        return (True, TRIGGER_PLAN_UI_AFFECTED)
    if test_targets_resolved is not None and len(test_targets_resolved) == 0:
        if (risk_tier or "").strip().lower() in HIGH_RISK_TIERS:
            return (True, TRIGGER_ZERO_TEST_COVERAGE)
    return (False, TRIGGER_NOT_UI_AFFECTED)


def _by_kind(attachments: Sequence[Any], kind: str) -> Optional[Any]:
    for a in attachments:
        if getattr(a, "kind", None) == kind:
            return a
    return None


def _read(att: Any, cfg: Config) -> Optional[bytes]:
    try:
        return att.read_bytes(max_bytes=cfg.max_image_bytes)
    except Exception:
        return None


def run_checks(attachments: Sequence[Any], *, cfg: Optional[Config] = None,
               hash_fn: Callable[[bytes], str] = default_hash_fn,
               hash_distance_fn: Callable[[str, str], float] = default_hash_distance,
               variance_fn: Callable[[bytes], float] = default_variance_fn,
               app_alive_fn: Callable[[Optional[str]], bool] = default_app_alive_fn) -> Result:
    cfg = cfg or Config()
    pre, post = _by_kind(attachments, "pre_apply"), _by_kind(attachments, "post_apply")
    if pre is None:
        return Result(VERDICT_SKIPPED, CHECK_NO_PRE_FRAME)
    if post is None:
        return Result(VERDICT_SKIPPED, CHECK_NO_POST_FRAME)
    app_id = getattr(pre, "app_id", None) or getattr(post, "app_id", None)
    try:
        if not app_alive_fn(app_id):
            return Result(VERDICT_FAIL, CHECK_APP_CRASHED)
    except Exception:
        pass                                    # probe error: unknown state, continue
    pre_b, post_b = _read(pre, cfg), _read(post, cfg)
    if pre_b is None:
        return Result(VERDICT_SKIPPED, CHECK_NO_PRE_FRAME)
    if post_b is None:
        return Result(VERDICT_SKIPPED, CHECK_NO_POST_FRAME)
    try:
        var = float(variance_fn(post_b))
    except Exception:
        var = 1.0                               # probe error counts as "not blank"
    if var < cfg.min_variance:
        return Result(VERDICT_FAIL, CHECK_BLANK_SCREEN)
    try:
        dist = float(hash_distance_fn(hash_fn(pre_b), hash_fn(post_b)))
    except Exception:
        return Result(VERDICT_PASS, CHECK_DETERMINISTIC_PASS)   # hash probes unavailable
    if dist <= cfg.hash_distance_min:
        return Result(VERDICT_FAIL, CHECK_HASH_UNCHANGED)
    if dist >= cfg.hash_distance_max:
        return Result(VERDICT_FAIL, CHECK_HASH_SCRAMBLED)
    return Result(VERDICT_PASS, CHECK_DETERMINISTIC_PASS)


def run_if_triggered(*, target_files: Sequence[str], attachments: Sequence[Any],
                     plan_ui_affected: bool = False,
                     test_targets_resolved: Optional[Sequence[str]] = None,
                     risk_tier: Optional[str] = None, test_runner_result: Optional[str] = None,
                     cfg: Optional[Config] = None,
                     hash_fn: Callable[[bytes], str] = default_hash_fn,
                     hash_distance_fn: Callable[[str, str], float] = default_hash_distance,
                     variance_fn: Callable[[bytes], float] = default_variance_fn,
                     app_alive_fn: Callable[[Optional[str]], bool] = default_app_alive_fn) -> Result:
    run, reason = should_run(target_files, plan_ui_affected=plan_ui_affected,
                             test_targets_resolved=test_targets_resolved, risk_tier=risk_tier)
    if not run:
        return Result(VERDICT_SKIPPED, reason)
    res = run_checks(attachments, cfg=cfg, hash_fn=hash_fn, hash_distance_fn=hash_distance_fn,
                     variance_fn=variance_fn, app_alive_fn=app_alive_fn)
    # I4: a red TestRunner turns a visual pass into a fail; fail and skipped pass through.
    if (test_runner_result or "").strip().lower() in RED_RESULTS and res.verdict == VERDICT_PASS:
        return Result(VERDICT_FAIL, res.check)
    return res


_HEX16 = re.compile(r"^[0-9a-f]{16}$")


def dhash_distance(a: str, b: str) -> float:
    """Normalised Hamming distance of two 64-bit dhashes in the sidecar format."""
    if not (isinstance(a, str) and isinstance(b, str) and _HEX16.match(a) and _HEX16.match(b)):
        raise ValueError("dhash must be 16 lowercase hex chars")
    return bin(int(a, 16) ^ int(b, 16)).count("1") / 64.0
