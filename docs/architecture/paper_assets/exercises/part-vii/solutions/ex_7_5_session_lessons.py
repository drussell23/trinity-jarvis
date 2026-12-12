"""Reference solution for Exercise 7.5."""
from __future__ import annotations

import threading
from typing import Iterable, List, Optional, Tuple

INFRA_PATTERNS = frozenset({
    "timeout", "connection_error", "budget", "all_providers_exhausted",
    "pypi_timeout", "change_engine_error", "infrastructure_failed",
    "deadline_exceeded", "provider_unavailable", "rate_limited",
})
DEFAULT_MAX_LESSONS = 20
MIN_MAX_LESSONS = 5
DEFAULT_CHECK_INTERVAL = 10
MIN_PRE_OPS = 3

LEAN_HEADING = "## Session Lessons\n\n"
FULL_HEADING = ("## Session Lessons (from prior operations this session)\n\n"
                "Use these to avoid repeating mistakes and build on successes:\n\n")


def lesson_type(error_code: Optional[str]) -> str:
    err = (error_code or "").lower()
    # A substring scan, not set membership: "generation_timeout" is infra via "timeout".
    return "infra" if any(p in err for p in INFRA_PATTERNS) else "code"


def outcome_text(applied: bool, description: str, target_files: Iterable[str],
                 error_code: Optional[str], causal: str = "") -> str:
    files = ", ".join(str(f).split("/")[-1] for f in list(target_files)[:2])
    if applied:
        return f"[OK] {description[:80]} ({files})"
    return f"[FAIL:{error_code or 'unknown'}] {description[:60]} ({files}) — {causal}"


class SessionLessons:
    def __init__(self, max_lessons: int = DEFAULT_MAX_LESSONS,
                 check_interval: int = DEFAULT_CHECK_INTERVAL) -> None:
        self._cap = max(MIN_MAX_LESSONS, int(max_lessons))
        self._interval = int(check_interval)
        self._buf: List[Tuple[str, str]] = []
        self._before = self._before_ok = self._after = self._after_ok = 0
        self._lock = threading.RLock()      # the real one serialises pool workers the same way

    @property
    def cap(self) -> int:
        return self._cap

    @property
    def lessons(self) -> List[Tuple[str, str]]:
        return list(self._buf)

    @property
    def counters(self) -> Tuple[int, int, int, int]:
        return self._before, self._before_ok, self._after, self._after_ok

    def force_counters(self, before: int, before_ok: int, after: int, after_ok: int) -> None:
        self._before, self._before_ok, self._after, self._after_ok = before, before_ok, after, after_ok

    def add(self, kind: str, text: str) -> None:
        with self._lock:
            self._buf.append((kind, text))
            if len(self._buf) > self._cap:
                self._buf = self._buf[-self._cap:]     # FIFO: the oldest lessons fall off

    def record_outcome(self, applied: bool, description: str, target_files: Iterable[str],
                       error_code: Optional[str] = None, causal: str = "") -> bool:
        self.add(lesson_type(error_code),
                 outcome_text(applied, description, target_files, error_code, causal))
        success = bool(applied)
        # Read after this op's own append: "a lesson from a PRIOR op exists" is len > 1.
        if len(self._buf) <= 1:
            self._before += 1
            self._before_ok += success
            return False
        self._after += 1
        self._after_ok += success
        if self._after > 0 and self._after % self._interval == 0:
            pre = self._before_ok / max(1, self._before)
            post = self._after_ok / max(1, self._after)
            if post < pre and self._before >= MIN_PRE_OPS:
                with self._lock:
                    self._buf.clear()
                    # The post window becomes the next pre window.
                    self._before, self._before_ok = self._after, self._after_ok
                    self._after = self._after_ok = 0
                return True
        return False

    def prompt_section(self, lean: bool = True) -> str:
        code = [t for (k, t) in self._buf if k == "code"][-self._cap:]
        if not code:
            return ""
        block = "\n".join(f"- {t}" for t in code).strip()
        return (LEAN_HEADING if lean else FULL_HEADING) + block
