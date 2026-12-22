"""Tests for GoalDecomposer — goal-based improvement decomposition."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from backend.core.ouroboros.governance.goal_decomposer import (
    GoalDecomposer,
    GoalDecompositionResult,
    SubTask,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class FakeOracle:
    """Minimal Oracle stub with semantic_search."""

    def __init__(self, results=None):
        self._results = results or []

    async def semantic_search(self, query: str, k: int = 5):
        return self._results


class FakeRouter:
    """Minimal intake router stub."""

    def __init__(self, status: str = "enqueued"):
        self._status = status
        self.ingested = []

    async def ingest(self, envelope):
        self.ingested.append(envelope)
        return self._status


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGoalDecomposerBasic:
    """Basic decomposition of one goal."""

    @pytest.mark.asyncio
    async def test_a_goal_is_one_sub_task(self):
        """A goal becomes a single sub-task."""
        oracle = FakeOracle([("jarvis:backend/auth.py", 0.8)])
        router = FakeRouter()
        decomposer = GoalDecomposer(oracle=oracle, intake_router=router)

        result = await decomposer.decompose("improve auth security")

        assert result.total == 1
        assert result.submitted_count == 1
        assert result.correlation_id.startswith("op-")
        assert len(router.ingested) >= 1

    @pytest.mark.asyncio
    async def test_no_oracle_falls_back_to_root(self):
        """Without Oracle, target_files defaults to ('.',)."""
        router = FakeRouter()
        decomposer = GoalDecomposer(oracle=None, intake_router=router)

        result = await decomposer.decompose("fix tests")

        assert result.total == 1
        assert result.sub_tasks[0].target_files == (".",)
        assert result.submitted_count == 1

    @pytest.mark.asyncio
    async def test_oracle_no_results_falls_back(self):
        """When Oracle returns empty results, falls back to root."""
        oracle = FakeOracle([])
        router = FakeRouter()
        decomposer = GoalDecomposer(oracle=oracle, intake_router=router)

        result = await decomposer.decompose("improve something")

        assert result.total == 1
        assert result.sub_tasks[0].target_files == (".",)

    @pytest.mark.asyncio
    async def test_oracle_filters_low_confidence(self):
        """Files below min_confidence are excluded."""
        oracle = FakeOracle([
            ("jarvis:backend/auth.py", 0.8),
            ("jarvis:backend/old.py", 0.1),  # below threshold
        ])
        router = FakeRouter()
        decomposer = GoalDecomposer(oracle=oracle, intake_router=router)

        result = await decomposer.decompose("improve auth")

        # Only auth.py should be included (0.8 > 0.3 threshold)
        assert result.sub_tasks[0].target_files == ("backend/auth.py",)


class TestGoalDecomposerSubmission:
    """Tests for envelope submission behavior."""

    @pytest.mark.asyncio
    async def test_envelopes_use_ai_miner_source(self):
        """Envelopes use 'ai_miner' source (valid in IntentEnvelope)."""
        oracle = FakeOracle([("jarvis:backend/auth.py", 0.8)])
        router = FakeRouter()
        decomposer = GoalDecomposer(oracle=oracle, intake_router=router)

        await decomposer.decompose("fix auth")

        envelope = router.ingested[0]
        assert envelope.source == "ai_miner"

    @pytest.mark.asyncio
    async def test_envelopes_require_human_ack_by_default(self):
        """Goal-decomposed envelopes default to requires_human_ack=True."""
        oracle = FakeOracle([("jarvis:backend/auth.py", 0.8)])
        router = FakeRouter()
        decomposer = GoalDecomposer(oracle=oracle, intake_router=router)

        await decomposer.decompose("fix auth")

        envelope = router.ingested[0]
        assert envelope.requires_human_ack is True

    @pytest.mark.asyncio
    async def test_shared_correlation_id(self):
        """All envelopes from same goal share a correlation_id via causal_id."""
        oracle = FakeOracle([("jarvis:backend/auth.py", 0.8)])
        router = FakeRouter()

        decomposer = GoalDecomposer(
            oracle=oracle, intake_router=router
        )
        result = await decomposer.decompose("multi-task goal")

        # All envelopes share the same causal_id (correlation)
        causal_ids = {e.causal_id for e in router.ingested}
        assert len(causal_ids) == 1
        assert causal_ids.pop() == result.correlation_id

    @pytest.mark.asyncio
    async def test_router_failure_counted_as_skipped(self):
        """Router ingest errors are counted as skipped, not crashes."""
        oracle = FakeOracle([("jarvis:backend/auth.py", 0.8)])
        router = FakeRouter()
        router.ingest = AsyncMock(side_effect=RuntimeError("router down"))

        decomposer = GoalDecomposer(oracle=oracle, intake_router=router)
        result = await decomposer.decompose("fix auth")

        assert result.skipped_count >= 1
        assert len(result.errors) >= 1

    @pytest.mark.asyncio
    async def test_deduplicated_status_counted_as_skipped(self):
        """Router returning 'deduplicated' counts as skipped."""
        oracle = FakeOracle([("jarvis:backend/auth.py", 0.8)])
        router = FakeRouter(status="deduplicated")

        decomposer = GoalDecomposer(oracle=oracle, intake_router=router)
        result = await decomposer.decompose("fix auth")

        assert result.skipped_count == 1
        assert result.submitted_count == 0


class TestGoalDecompositionResult:
    """Tests for the result dataclass."""

    def test_total_property(self):
        result = GoalDecompositionResult(
            original_goal="test",
            sub_tasks=[
                SubTask(intent="a", target_files=("f1",), confidence=0.8),
                SubTask(intent="b", target_files=("f2",), confidence=0.7),
            ],
            correlation_id="op-test",
        )
        assert result.total == 2

    def test_empty_errors(self):
        result = GoalDecompositionResult(
            original_goal="test",
            sub_tasks=[],
            correlation_id="op-test",
        )
        assert result.errors == []
