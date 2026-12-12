"""Tests for ConsciousnessBridge — Consciousness ↔ Governance integration."""
import asyncio
from unittest.mock import AsyncMock, MagicMock
from dataclasses import dataclass

import pytest

from backend.core.ouroboros.governance.consciousness_bridge import ConsciousnessBridge


@dataclass
class FakeProphecyReport:
    change_id: str = "test"
    risk_level: str = "low"
    confidence: float = 0.5
    reasoning: str = "test reasoning"
    predicted_failures: tuple = ()
    recommended_tests: tuple = ()


def _real_insight(
    insight_id="ins-1",
    content="op abc123 failed affecting test.py: historically fragile [failure_pattern]",
    category="failure_pattern",
):
    """A real ``MemoryInsight`` (§106.5 defect 3: the old fake had
    ``file_path``/``summary`` fields the real type does not have, so the
    test passed while production always rendered ``""``)."""
    from datetime import datetime, timezone

    from backend.core.ouroboros.consciousness.types import MemoryInsight

    return MemoryInsight(
        insight_id=insight_id,
        category=category,
        content=content,
        confidence=0.6,
        evidence_count=2,
        last_seen_utc=datetime.now(timezone.utc).isoformat(),
    )


@dataclass
class FakeReputation:
    fragility_score: float = 0.8
    success_rate: float = 0.3


class TestConsciousnessBridgeInactive:
    def test_is_active_when_none(self):
        bridge = ConsciousnessBridge(consciousness=None)
        assert bridge.is_active is False

    @pytest.mark.asyncio
    async def test_assess_risk_returns_none(self):
        bridge = ConsciousnessBridge(consciousness=None)
        result = await bridge.assess_regression_risk(["test.py"])
        assert result is None

    def test_get_fragile_context_returns_empty(self):
        bridge = ConsciousnessBridge(consciousness=None)
        assert bridge.get_fragile_file_context(("test.py",)) == ""

    def test_health_check_defaults_healthy(self):
        bridge = ConsciousnessBridge(consciousness=None)
        healthy, reason = bridge.is_system_healthy_for_exploration()
        assert healthy is True
        assert "unavailable" in reason

    @pytest.mark.asyncio
    async def test_record_outcome_noop(self):
        bridge = ConsciousnessBridge(consciousness=None)
        await bridge.record_operation_outcome("op-1", ["test.py"], True)


class TestConsciousnessBridgeActive:
    def _make_consciousness(self, risk_level="low", fragile=False):
        consciousness = MagicMock()
        consciousness.detect_regression = AsyncMock(return_value=FakeProphecyReport(
            risk_level=risk_level,
        ))
        consciousness.get_memory_for_planner = MagicMock(
            return_value=[_real_insight()] if fragile else []
        )
        consciousness.health = MagicMock(return_value={
            "running": True,
            "cortex": {"status": "ok"},
            "memory": {"status": "ok"},
        })
        consciousness._memory = MagicMock()
        consciousness._memory.ingest_outcome = AsyncMock()
        return consciousness

    def test_is_active(self):
        bridge = ConsciousnessBridge(self._make_consciousness())
        assert bridge.is_active is True

    @pytest.mark.asyncio
    async def test_assess_risk_low(self):
        bridge = ConsciousnessBridge(self._make_consciousness(risk_level="low"))
        result = await bridge.assess_regression_risk(["test.py"])
        assert result is not None
        assert result["risk_level"] == "low"

    @pytest.mark.asyncio
    async def test_assess_risk_high(self):
        bridge = ConsciousnessBridge(self._make_consciousness(risk_level="high"))
        result = await bridge.assess_regression_risk(["test.py"])
        assert result["risk_level"] == "high"

    def test_fragile_file_context(self):
        bridge = ConsciousnessBridge(self._make_consciousness(fragile=True))
        context = bridge.get_fragile_file_context(("test.py",))
        assert "Fragile File" in context
        assert "historically fragile" in context
        assert "[failure_pattern, confidence 0.60, evidence 2]" in context

    def test_fragile_context_dedupes_insight_matched_by_two_files(self):
        consciousness = self._make_consciousness()
        ins = _real_insight()
        consciousness.get_memory_for_planner = MagicMock(return_value=[ins, ins])
        bridge = ConsciousnessBridge(consciousness)
        context = bridge.get_fragile_file_context(("a.py", "b.py"))
        assert context.count("historically fragile") == 1

    def test_fragile_context_lists_distinct_insights(self):
        consciousness = self._make_consciousness()
        consciousness.get_memory_for_planner = MagicMock(return_value=[
            _real_insight("i1", "op one failed affecting a.py [failure_pattern]"),
            _real_insight("i2", "op two failed affecting b.py [file_fragility]",
                          category="file_fragility"),
        ])
        context = ConsciousnessBridge(consciousness).get_fragile_file_context(
            ("a.py", "b.py"),
        )
        assert "affecting a.py" in context and "affecting b.py" in context

    def test_fragile_context_planner_failure_is_logged_not_raised(self, caplog):
        consciousness = self._make_consciousness()
        consciousness.get_memory_for_planner = MagicMock(
            side_effect=RuntimeError("engine down"),
        )
        bridge = ConsciousnessBridge(consciousness)
        with caplog.at_level("WARNING"):
            assert bridge.get_fragile_file_context(("a.py",)) == ""
        assert "engine down" in caplog.text

    def test_fragile_context_shape_mismatch_is_not_swallowed(self):
        """A wrong insight shape must surface, not render as ``""``."""
        consciousness = self._make_consciousness()
        consciousness.get_memory_for_planner = MagicMock(return_value=[object()])
        bridge = ConsciousnessBridge(consciousness)
        with pytest.raises(AttributeError):
            bridge.get_fragile_file_context(("a.py",))

    def test_no_fragile_files(self):
        bridge = ConsciousnessBridge(self._make_consciousness(fragile=False))
        assert bridge.get_fragile_file_context(("test.py",)) == ""

    def test_health_check_healthy(self):
        bridge = ConsciousnessBridge(self._make_consciousness())
        healthy, reason = bridge.is_system_healthy_for_exploration()
        assert healthy is True

    def test_health_check_cortex_failed(self):
        consciousness = self._make_consciousness()
        consciousness.health = MagicMock(return_value={
            "running": True,
            "cortex": {"status": "failed"},
            "memory": {"status": "ok"},
        })
        bridge = ConsciousnessBridge(consciousness)
        healthy, reason = bridge.is_system_healthy_for_exploration()
        assert healthy is False
        assert "cortex" in reason

    def test_health_check_not_running(self):
        consciousness = self._make_consciousness()
        consciousness.health = MagicMock(return_value={"running": False})
        bridge = ConsciousnessBridge(consciousness)
        healthy, reason = bridge.is_system_healthy_for_exploration()
        assert healthy is False

    @pytest.mark.asyncio
    async def test_record_outcome_calls_memory(self):
        consciousness = self._make_consciousness()
        bridge = ConsciousnessBridge(consciousness)
        await bridge.record_operation_outcome("op-1", ["test.py"], True)
        consciousness._memory.ingest_outcome.assert_called_once()

    @pytest.mark.asyncio
    async def test_exception_in_assess_returns_none(self):
        consciousness = self._make_consciousness()
        consciousness.detect_regression = AsyncMock(side_effect=RuntimeError("boom"))
        bridge = ConsciousnessBridge(consciousness)
        result = await bridge.assess_regression_risk(["test.py"])
        assert result is None


class TestFragileContextRealEngine:
    """End to end over the real TrinityConsciousness + MemoryEngine
    (temp-dir persistence, no ledger I/O): §106.5 defect 3."""

    def _tc(self, tmp_path):
        from backend.core.ouroboros.consciousness.consciousness_service import (
            TrinityConsciousness,
        )
        from backend.core.ouroboros.consciousness.memory_engine import MemoryEngine

        memory = MemoryEngine(ledger=MagicMock(), persistence_dir=tmp_path)
        tc = TrinityConsciousness(
            health_cortex=MagicMock(), memory_engine=memory,
            dream_engine=MagicMock(), prophecy_engine=MagicMock(),
            config=MagicMock(),
        )
        return tc, memory

    def test_fragile_file_renders_real_insight(self, tmp_path):
        tc, memory = self._tc(tmp_path)
        for _ in range(4):
            memory.record_file_outcome(["backend/x.py"], success=False)
        memory._merge_or_append_insight(_real_insight(
            "i1", "op deadbeef failed affecting backend/x.py: boom [failure_pattern]",
        ))
        context = ConsciousnessBridge(tc).get_fragile_file_context(("backend/x.py",))
        assert "## Consciousness Memory: Fragile File History" in context
        assert "affecting backend/x.py: boom" in context

    def test_non_fragile_file_renders_nothing(self, tmp_path):
        tc, memory = self._tc(tmp_path)
        memory.record_file_outcome(["backend/x.py"], success=True)
        memory._merge_or_append_insight(_real_insight(
            "i1", "op deadbeef applied affecting backend/x.py [success_pattern]",
        ))
        assert ConsciousnessBridge(tc).get_fragile_file_context(("backend/x.py",)) == ""
