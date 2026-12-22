"""
Goal Decomposition Engine
==========================

Decomposes high-level goals into actionable sub-operations submitted
via the intake router.

Algorithm:
  1. Query TheOracle semantic search for the goal's target files
  2. Build its IntentEnvelope with a correlation_id (saga)
  3. Submit it to the intake router

All goal-decomposed operations default to ``requires_human_ack=True`` —
only the AUTONOMOUS trust tier may auto-approve them.

Environment:
  JARVIS_GOAL_MIN_CONFIDENCE -- min Oracle similarity to include file (default: 0.3)
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, List, Tuple

from backend.core.ouroboros.governance.intake.intent_envelope import make_envelope
from backend.core.ouroboros.governance.operation_id import generate_operation_id

logger = logging.getLogger("Ouroboros.GoalDecomposer")


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except ValueError:
        return default


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class SubTask:
    """A single decomposed sub-task."""

    intent: str
    target_files: Tuple[str, ...]
    confidence: float
    repo: str = "jarvis"


@dataclass
class GoalDecompositionResult:
    """Outcome of goal decomposition."""

    original_goal: str
    sub_tasks: List[SubTask]
    correlation_id: str
    submitted_count: int = 0
    skipped_count: int = 0
    errors: List[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.sub_tasks)


# ---------------------------------------------------------------------------
# GoalDecomposer
# ---------------------------------------------------------------------------


class GoalDecomposer:
    """Decomposes high-level goals into IntentEnvelopes via Oracle.

    Parameters
    ----------
    oracle:
        TheOracle instance for semantic file search.
    intake_router:
        UnifiedIntakeRouter for submitting envelopes.
    """

    def __init__(
        self,
        oracle: Any,
        intake_router: Any,
    ):
        self._oracle = oracle
        self._router = intake_router
        self._min_confidence = _env_float("JARVIS_GOAL_MIN_CONFIDENCE", 0.3)

    async def decompose(
        self,
        goal: str,
        repo: str = "jarvis",
        requires_human_ack: bool = True,
    ) -> GoalDecompositionResult:
        """Decompose a goal into sub-operations and submit them.

        Parameters
        ----------
        goal:
            High-level goal description (e.g. "improve authentication security").
        repo:
            Target repository for the goal.
        requires_human_ack:
            Whether sub-tasks require human approval before execution.

        Returns
        -------
        GoalDecompositionResult
            Contains sub-tasks, submission counts, and any errors.
        """
        correlation_id = generate_operation_id("goal")

        # Step 1: Find the goal's target files via Oracle
        sub_tasks: List[SubTask] = []
        files, confidence = await self._find_target_files(goal, repo)
        if files:
            sub_tasks.append(
                SubTask(intent=goal, target_files=files, confidence=confidence, repo=repo)
            )

        result = GoalDecompositionResult(
            original_goal=goal,
            sub_tasks=sub_tasks,
            correlation_id=correlation_id,
        )

        if not sub_tasks:
            # If no files found, create a single sub-task with the repo root
            sub_tasks.append(
                SubTask(
                    intent=goal,
                    target_files=(".",),
                    confidence=0.5,
                    repo=repo,
                )
            )
            result.sub_tasks = sub_tasks

        # Step 2: Submit envelopes
        for task in sub_tasks:
            try:
                envelope = make_envelope(
                    source="ai_miner",
                    description=task.intent,
                    target_files=task.target_files,
                    repo=task.repo,
                    confidence=task.confidence,
                    urgency="normal",
                    evidence={
                        "goal": goal,
                        "correlation_id": correlation_id,
                        "signature": f"goal:{correlation_id}:{task.intent[:40]}",
                    },
                    requires_human_ack=requires_human_ack,
                    causal_id=correlation_id,
                )
                status = await self._router.ingest(envelope)
                if status in ("enqueued", "pending_ack"):
                    result.submitted_count += 1
                else:
                    result.skipped_count += 1
            except Exception as exc:
                result.errors.append(f"Failed to submit '{task.intent[:40]}': {exc}")
                result.skipped_count += 1

        logger.info(
            "Goal decomposed: %r -> %d sub-tasks (%d submitted, %d skipped)",
            goal[:60],
            result.total,
            result.submitted_count,
            result.skipped_count,
        )
        return result

    async def _find_target_files(
        self, intent: str, repo: str
    ) -> Tuple[Tuple[str, ...], float]:
        """Use Oracle semantic search to find relevant files for an intent.

        Returns (target_files_tuple, average_confidence).
        """
        if self._oracle is None:
            return ((".",), 0.5)

        try:
            # Check if Oracle has semantic search capability
            if not hasattr(self._oracle, "semantic_search"):
                return ((".",), 0.5)

            results = await self._oracle.semantic_search(intent, k=5)
            if not results:
                return ((".",), 0.5)

            # Filter by minimum confidence and extract file paths
            files: List[str] = []
            total_score = 0.0
            for file_key, score in results:
                if score >= self._min_confidence:
                    # file_key format: "repo:file_path" — extract just the path
                    parts = file_key.split(":", 1)
                    file_path = parts[1] if len(parts) > 1 else parts[0]
                    files.append(file_path)
                    total_score += score

            if not files:
                return ((".",), 0.5)

            avg_confidence = total_score / len(files) if files else 0.5
            return (tuple(files), avg_confidence)

        except Exception as exc:
            logger.warning("Oracle semantic search failed: %s", exc)
            return ((".",), 0.5)
