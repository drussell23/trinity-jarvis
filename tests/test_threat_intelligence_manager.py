# [Ouroboros] Modified by Ouroboros (op=op-01a1358e-) at 2026-10-13 14:10 UTC
# Reason: [auto] uncovered_module: test_threat_intelligence_manager.py  `backend/services/immune/threat_intelligence_manager.py` h

from __future__ import annotations
import asyncio
import hashlib
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.services.immune.threat_intelligence_manager import (
    ThreatIndicator,
    ThreatIntelligenceManager,
)
from backend.services.immune._base import SystemKernelConfig


class TestThreatIntelligenceManager:
    @pytest.mark.asyncio
    async def test_import_smoke(self):
        """Verify the module can be imported without errors."""
        # This test ensures no syntax or import errors in the module
        assert ThreatIntelligenceManager is not None
        assert ThreatIndicator is not None

    @pytest.mark.asyncio
    async def test_initialization(self):
        """Test that the manager initializes correctly."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        
        assert manager.config == config
        assert hasattr(manager, '_lock')
        assert hasattr(manager, '_indicators')
        assert hasattr(manager, '_sources')
        assert hasattr(manager, '_correlations')
        assert hasattr(manager, '_expiration_days')
        assert hasattr(manager, '_logger')
        assert not manager._initialized

    @pytest.mark.asyncio
    async def test_initialize_success(self):
        """Test successful initialization."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        
        result = await manager.initialize()
        
        assert result is True
        assert manager._initialized is True
        assert len(manager._indicators_by_type) == 5  # ip, domain, hash, email, url
        assert 'ip' in manager._indicators_by_type
        assert 'domain' in manager._indicators_by_type
        assert 'hash' in manager._indicators_by_type
        assert 'email' in manager._indicators_by_type
        assert 'url' in manager._indicators_by_type

    @pytest.mark.asyncio
    async def test_initialize_failure(self):
        """Test initialization failure handling."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        
        # Mock the initialize method to raise an exception
        with patch.object(manager, '_lock', new_callable=AsyncMock) as mock_lock:
            mock_lock.__aenter__.side_effect = Exception("Initialization failed")
            result = await manager.initialize()
            
        assert result is False


    @pytest.mark.asyncio
    async def test_add_indicator_existing(self):
        """Test updating an existing indicator."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        # Add initial indicator
        first = await manager.add_indicator(
            indicator_type="ip",
            value="192.168.1.1",
            threat_type="malware",
            severity="high",
            confidence=0.9,
            source="test_source"
        )
        
        # Add same indicator with higher confidence
        second = await manager.add_indicator(
            indicator_type="ip",
            value="192.168.1.1",
            threat_type="malware",
            severity="high",
            confidence=0.95,
            source="test_source",
            tags=["new_tag"]
        )
        
        assert first is second  # Should return same object
        assert second.confidence == 0.95  # Updated confidence
        assert "new_tag" in second.tags  # Tags should be merged


    @pytest.mark.asyncio
    async def test_check_indicator_found(self):
        """Test checking for an existing indicator."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        # Add indicator
        await manager.add_indicator(
            indicator_type="ip",
            value="192.168.1.1",
            threat_type="malware",
            severity="high",
            confidence=0.9,
            source="test_source"
        )
        
        # Check indicator
        result = await manager.check_indicator("ip", "192.168.1.1")
        
        assert result is not None
        assert result.indicator_type == "ip"
        assert result.value == "192.168.1.1"

    @pytest.mark.asyncio
    async def test_check_indicator_not_found(self):
        """Test checking for a non-existing indicator."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        result = await manager.check_indicator("ip", "192.168.1.2")
        
        assert result is None


    @pytest.mark.asyncio
    async def test_check_multiple(self):
        """Test checking multiple indicators."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        # Add indicators
        await manager.add_indicator(
            indicator_type="ip",
            value="192.168.1.1",
            threat_type="malware",
            severity="high",
            confidence=0.9,
            source="test_source"
        )
        
        await manager.add_indicator(
            indicator_type="domain",
            value="example.com",
            threat_type="phishing",
            severity="medium",
            confidence=0.8,
            source="test_source"
        )
        
        # Check multiple
        checks = [
            ("ip", "192.168.1.1"),
            ("domain", "example.com"),
            ("ip", "192.168.1.2")
        ]
        
        results = await manager.check_multiple(checks)
        
        assert len(results) == 2
        assert results[0].indicator_type == "ip"
        assert results[1].indicator_type == "domain"

    @pytest.mark.asyncio
    async def test_correlate_indicators(self):
        """Test correlating indicators."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        # Add indicators
        indicator1 = await manager.add_indicator(
            indicator_type="ip",
            value="192.168.1.1",
            threat_type="malware",
            severity="high",
            confidence=0.9,
            source="test_source"
        )
        
        indicator2 = await manager.add_indicator(
            indicator_type="domain",
            value="example.com",
            threat_type="phishing",
            severity="medium",
            confidence=0.8,
            source="test_source"
        )
        
        # Correlate them
        await manager.correlate_indicators([indicator1.indicator_id, indicator2.indicator_id], "correlation_1")
        
        assert indicator1.indicator_id in manager._correlations
        assert indicator2.indicator_id in manager._correlations
        assert indicator2.indicator_id in manager._correlations[indicator1.indicator_id]
        assert indicator1.indicator_id in manager._correlations[indicator2.indicator_id]

    @pytest.mark.asyncio
    async def test_get_correlated(self):
        """Test getting correlated indicators."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        # Add indicators
        indicator1 = await manager.add_indicator(
            indicator_type="ip",
            value="192.168.1.1",
            threat_type="malware",
            severity="high",
            confidence=0.9,
            source="test_source"
        )
        
        indicator2 = await manager.add_indicator(
            indicator_type="domain",
            value="example.com",
            threat_type="phishing",
            severity="medium",
            confidence=0.8,
            source="test_source"
        )
        
        # Correlate them
        await manager.correlate_indicators([indicator1.indicator_id, indicator2.indicator_id], "correlation_1")
        
        # Get correlated for first indicator
        correlated = manager.get_correlated(indicator1.indicator_id)
        
        assert len(correlated) == 1
        assert correlated[0].indicator_id == indicator2.indicator_id


    @pytest.mark.asyncio
    async def test_get_statistics(self):
        """Test getting statistics."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        # Add indicators
        await manager.add_indicator(
            indicator_type="ip",
            value="192.168.1.1",
            threat_type="malware",
            severity="high",
            confidence=0.9,
            source="test_source"
        )
        
        await manager.add_indicator(
            indicator_type="domain",
            value="example.com",
            threat_type="phishing",
            severity="medium",
            confidence=0.8,
            source="test_source"
        )
        
        stats = manager.get_statistics()
        
        assert stats["total_indicators"] == 2
        assert stats["by_type"]["ip"] == 1
        assert stats["by_type"]["domain"] == 1
        assert "sources" in stats

    @pytest.mark.asyncio
    async def test_generate_blocking_rules(self):
        """Test generating blocking rules."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        # Add indicators
        await manager.add_indicator(
            indicator_type="ip",
            value="192.168.1.1",
            threat_type="malware",
            severity="high",
            confidence=0.9,
            source="test_source"
        )
        
        await manager.add_indicator(
            indicator_type="domain",
            value="example.com",
            threat_type="phishing",
            severity="medium",
            confidence=0.6,  # Below default min_confidence
            source="test_source"
        )
        
        rules = manager.generate_blocking_rules("ip")
        
        assert len(rules) == 1
        assert rules[0]["type"] == "ip"
        assert rules[0]["value"] == "192.168.1.1"
        assert rules[0]["action"] == "block"
        assert "malware" in rules[0]["reason"]

    @pytest.mark.asyncio
    async def test_health_check(self):
        """Test health check."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        result = await manager.health_check()
        
        assert isinstance(result, tuple)
        assert len(result) == 2
        assert result[0] is True
        assert "ThreatIntelligenceManager" in result[1]

    @pytest.mark.asyncio
    async def test_health(self):
        """Test health report."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        await manager.initialize()
        
        health_report = await manager.health()
        
        assert health_report.alive is True
        assert health_report.ready is True
        assert "ThreatIntelligenceManager" in health_report.message

    @pytest.mark.asyncio
    async def test_capability_contract(self):
        """Test capability contract."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        
        contract = manager.capability_contract()
        
        assert contract.name == "ThreatIntelligenceManager"
        assert contract.version == "1.0.0"
        assert "anomaly.detected" in contract.inputs
        assert "threat.confirmed" in contract.outputs
        assert "writes_threat_indicators" in contract.side_effects

    @pytest.mark.asyncio
    async def test_activation_triggers(self):
        """Test activation triggers."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        
        triggers = manager.activation_triggers()
        
        assert triggers == ["anomaly.detected"]

    @pytest.mark.asyncio
    async def test_start(self):
        """Test start method."""
        config = SystemKernelConfig()
        manager = ThreatIntelligenceManager(config)
        
        result = await manager.start()
        
        assert result is True
        assert manager._initialized is True