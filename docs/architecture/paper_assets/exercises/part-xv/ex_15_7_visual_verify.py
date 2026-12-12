"""Exercise 15.7 — Visual VERIFY: trigger, first-miss-wins battery, asymmetric clamp (§92.11).

Reimplement should_run_visual_verify, run_deterministic_checks and run_if_triggered
(backend/core/ouroboros/governance/visual_verify.py:234-627), then write the distance function the
orchestrator should have injected. Logging, reasoning strings and the result's hash/variance fields
are left out; the model-assisted advisory is left out. Run the tests with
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
    """``_ext``: normalise backslashes to "/", take the last path component, and return its suffix
    from the LAST dot, lower-cased. "" for an empty path, no dot, or a dot at position 0 (".env")."""
    raise NotImplementedError


def should_run(target_files: Sequence[str], *, plan_ui_affected: bool = False,
               test_targets_resolved: Optional[Sequence[str]] = None,
               risk_tier: Optional[str] = None) -> Tuple[bool, str]:
    """The three-tier trigger, first rule wins:
      1. any target file has a FRONTEND extension -> (True, "ui_files");
      2. target_files non-empty and any has a CLASSIFIABLE extension -> (False, "not_ui_affected");
      3. plan_ui_affected -> (True, "plan_ui_affected");
      4. test_targets_resolved is not None and empty, and risk_tier (None as "", stripped,
         lower-cased) in HIGH_RISK_TIERS -> (True, "zero_test_coverage");
      5. otherwise (False, "not_ui_affected").
    """
    raise NotImplementedError


def run_checks(attachments: Sequence[Any], *, cfg: Optional[Config] = None,
               hash_fn: Callable[[bytes], str] = default_hash_fn,
               hash_distance_fn: Callable[[str, str], float] = default_hash_distance,
               variance_fn: Callable[[bytes], float] = default_variance_fn,
               app_alive_fn: Callable[[Optional[str]], bool] = default_app_alive_fn) -> Result:
    """The deterministic battery. ``attachments`` are objects with ``kind``, ``app_id`` and
    ``read_bytes(max_bytes=...)``; the FIRST one of kind "pre_apply" and the first "post_apply" are
    used. First miss wins:
      1. no pre -> skipped/no_pre_frame; 2. no post -> skipped/no_post_frame;
      3. app id = pre.app_id or post.app_id; ``app_alive_fn`` False -> fail/app_crashed
         (if it raises, carry on);
      4. read pre then post with ``max_bytes=cfg.max_image_bytes``; any exception means unreadable:
         pre unreadable -> skipped/no_pre_frame, else post unreadable -> skipped/no_post_frame;
      5. ``variance_fn(post)`` (a raise counts as 1.0) below ``min_variance`` -> fail/blank_screen;
      6. d = ``hash_distance_fn(hash_fn(pre), hash_fn(post))``; if either probe raises ->
         pass/deterministic_pass;
      7. d <= hash_distance_min -> fail/hash_unchanged; 8. d >= hash_distance_max ->
         fail/hash_scrambled; 9. pass/deterministic_pass.
    ``cfg`` None means ``Config()``.
    """
    raise NotImplementedError


def run_if_triggered(*, target_files: Sequence[str], attachments: Sequence[Any],
                     plan_ui_affected: bool = False,
                     test_targets_resolved: Optional[Sequence[str]] = None,
                     risk_tier: Optional[str] = None, test_runner_result: Optional[str] = None,
                     cfg: Optional[Config] = None,
                     hash_fn: Callable[[bytes], str] = default_hash_fn,
                     hash_distance_fn: Callable[[str, str], float] = default_hash_distance,
                     variance_fn: Callable[[bytes], float] = default_variance_fn,
                     app_alive_fn: Callable[[Optional[str]], bool] = default_app_alive_fn) -> Result:
    """If ``should_run`` says no: ``Result("skipped", reason)``. Otherwise run the battery; if
    ``test_runner_result`` (None as "", stripped, lower-cased) is in RED_RESULTS and the battery
    passed, return ``Result("fail", <the battery's check>)``; else return the battery's result."""
    raise NotImplementedError


def dhash_distance(a: str, b: str) -> float:
    """The distance the orchestrator should inject for Ferrari dhashes: the number of differing bits
    of two 64-bit hashes given as 16 lowercase hex chars, divided by 64. ValueError for any other
    input. O(1)."""
    raise NotImplementedError
