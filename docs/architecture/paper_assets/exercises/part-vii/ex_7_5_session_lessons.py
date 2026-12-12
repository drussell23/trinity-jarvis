"""Exercise 7.5 — the session-lessons buffer: typing, a capped FIFO, injection, convergence (§49).

Reimplement, as one class, what backend/core/ouroboros/governance/orchestrator.py (jarvis 9d0399add4)
spreads over several methods: the cap (:1918-1919), ``_add_session_lesson`` (:2837-2866), the lesson
typing and text of ``_publish_outcome`` (:12216-12236), its convergence metric (:12238-12280), and the
reader in phase_runners/generate_runner.py:625-635 with the two prompt headings of providers.py
(:3754-3759 lean, :4977-4984 full).

Left out: the heartbeat to the transports, the hot-reload state object, ``_causal_postmortem`` (passed
in as a string), and the ``learning_bridge is None`` early return (:12011) that keeps the outcome
writer from running on the shipped boots.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_5
Use only the standard library.
"""
from __future__ import annotations

from typing import Iterable, List, Optional, Tuple

# orchestrator.py:12216-12220.
INFRA_PATTERNS = frozenset({
    "timeout", "connection_error", "budget", "all_providers_exhausted",
    "pypi_timeout", "change_engine_error", "infrastructure_failed",
    "deadline_exceeded", "provider_unavailable", "rate_limited",
})
DEFAULT_MAX_LESSONS = 20        # JARVIS_SESSION_LESSONS_MAX
MIN_MAX_LESSONS = 5             # max(5, ...) at :1919
DEFAULT_CHECK_INTERVAL = 10     # JARVIS_LESSON_CONVERGENCE_CHECK_INTERVAL
MIN_PRE_OPS = 3                 # the sample-size guard at :12253

LEAN_HEADING = "## Session Lessons\n\n"
FULL_HEADING = ("## Session Lessons (from prior operations this session)\n\n"
                "Use these to avoid repeating mistakes and build on successes:\n\n")


def lesson_type(error_code: Optional[str]) -> str:
    """``"infra"`` if any INFRA_PATTERNS string occurs as a SUBSTRING of the lower-cased code
    (None counts as ""), else ``"code"``."""
    raise NotImplementedError


def outcome_text(applied: bool, description: str, target_files: Iterable[str],
                 error_code: Optional[str], causal: str = "") -> str:
    """The lesson line ``_publish_outcome`` writes.

    ``files`` is the last ``/``-separated component of each of the FIRST TWO target files, joined
    with ``", "``. Applied: ``"[OK] {description[:80]} ({files})"``. Otherwise
    ``"[FAIL:{code or 'unknown'}] {description[:60]} ({files}) — {causal}"`` (an em dash), where the
    code is used as given, not lower-cased.
    """
    raise NotImplementedError


class SessionLessons:
    """The buffer and the four convergence counters of one orchestrator."""

    def __init__(self, max_lessons: int = DEFAULT_MAX_LESSONS,
                 check_interval: int = DEFAULT_CHECK_INTERVAL) -> None:
        """Effective cap ``max(MIN_MAX_LESSONS, max_lessons)``. Starts empty, counters zero."""
        raise NotImplementedError

    @property
    def cap(self) -> int:
        raise NotImplementedError

    @property
    def lessons(self) -> List[Tuple[str, str]]:
        """A copy of the buffer, oldest first, as ``(type, text)`` tuples."""
        raise NotImplementedError

    @property
    def counters(self) -> Tuple[int, int, int, int]:
        """``(before, before_ok, after, after_ok)``."""
        raise NotImplementedError

    def force_counters(self, before: int, before_ok: int, after: int, after_ok: int) -> None:
        """Test seam: set the four counters (the §49.5 probe forced them the same way)."""
        raise NotImplementedError

    def add(self, kind: str, text: str) -> None:
        """``_add_session_lesson``: append ``(kind, text)``; if longer than the cap keep only the
        newest ``cap`` entries. A direct writer (rejection, poor critique) calls only this."""
        raise NotImplementedError

    def record_outcome(self, applied: bool, description: str, target_files: Iterable[str],
                       error_code: Optional[str] = None, causal: str = "") -> bool:
        """One outcome lesson plus the convergence metric. Returns True iff the buffer was cleared.

        1. ``add(lesson_type(error_code), outcome_text(...))``; ``success = applied``.
        2. Read ``len(buffer) > 1`` AFTER that append. False: ``before += 1`` (and ``before_ok``
           on success); stop. True: ``after += 1`` (and ``after_ok`` on success).
        3. If ``after % check_interval == 0``: ``pre = before_ok / max(1, before)``,
           ``post = after_ok / max(1, after)``. Clear only if ``post < pre and before >= MIN_PRE_OPS``:
           empty the buffer, then ``before, before_ok = after, after_ok`` and ``after = after_ok = 0``.
        """
        raise NotImplementedError

    def prompt_section(self, lean: bool = True) -> str:
        """What GENERATE puts in the prompt. Keep the texts whose type is ``"code"``, the last
        ``cap`` of them; none left gives ``""``. Join as ``"- " + text`` lines with ``"\\n"`` and
        return ``LEAN_HEADING`` (or ``FULL_HEADING``) plus that block with outer whitespace stripped."""
        raise NotImplementedError
