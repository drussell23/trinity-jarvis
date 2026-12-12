# [Ouroboros] Modified by Ouroboros (op=op-01a16b17-) at 2026-10-23 23:30 UTC
# Reason: `backend/core/data_management/cross_repo_data.py` has no corresponding test module. CREATE `tests/test_cross_repo_data.p

# Copyright (c) 2026 JARVIS Trinity Data System
# 
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.

"""
Cross-Repository Data Bridge Tests
==================================

Tests for the cross-repository data bridge functionality.
"""

from __future__ import annotations
import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
test_import_ok = True  # Will be set to False if imports fail below
try:
    from backend.core.data_management.cross_repo_data import (
        DataFlowDirection,
        SyncMode,
        SyncState,
        DataPriority,
        ConflictResolution,
        CrossRepoDataConfig,
        VectorTimestamp,
        CrossRepoDataPacket,
        DataSyncState,
        SyncMetrics,
        DataTransformer,
        CompressionTransformer,
        EncryptionTransformer,
        SchemaTransformer,
        PriorityDataQueue,
        ConflictResolver,
        BandwidthThrottler,
        CrossRepoDataBridge,
        get_cross_repo_data_bridge,
        initialize_cross_repo_data,
        shutdown_cross_repo_data,
    )
    test_import_ok = True
except ImportError as e:
    print(f"Import failed: {e}")
    test_import_ok = False


def _create_test_packet(payload: Dict[str, Any] = None) -> CrossRepoDataPacket:
    """Helper to create a test packet."""
    if payload is None:
        payload = {'test': 'data'}
    return CrossRepoDataPacket(
        source_repo='jarvis',
        target_repo='prime',
        direction=DataFlowDirection.JARVIS_TO_PRIME,
        data_type='test_data',
        payload=payload
    )


def _create_test_vector_timestamp(clocks: Dict[str, int] = None) -> VectorTimestamp:
    """Helper to create a test vector timestamp."""
    if clocks is None:
        clocks = {'jarvis': 1}
    return VectorTimestamp(clocks=clocks)


def test_import_smoke_test() -> None:
    """Test that all imports work correctly."""
    assert test_import_ok, "Module import failed"
    

class TestVectorTimestamp:
    def test_vector_timestamp_creation(self) -> None:
        """Test VectorTimestamp creation."""
        ts = _create_test_vector_timestamp()
        assert isinstance(ts, VectorTimestamp)
        assert ts.clocks == {'jarvis': 1}

    def test_increment(self) -> None:
        """Test incrementing vector timestamp."""
        ts = _create_test_vector_timestamp({'jarvis': 1, 'prime': 2})
        new_ts = ts.increment('jarvis')
        assert new_ts.clocks == {'jarvis': 2, 'prime': 2}

    def test_merge(self) -> None:
        """Test merging vector timestamps."""
        ts1 = _create_test_vector_timestamp({'jarvis': 1, 'prime': 2})
        ts2 = _create_test_vector_timestamp({'jarvis': 3, 'reactor': 1})
        merged = ts1.merge(ts2)
        assert merged.clocks == {'jarvis': 3, 'prime': 2, 'reactor': 1}

    def test_happens_before(self) -> None:
        """Test happens-before relationship."""
        ts1 = _create_test_vector_timestamp({'jarvis': 1})
        ts2 = _create_test_vector_timestamp({'jarvis': 2})
        assert ts1.happens_before(ts2)
        

    def test_to_dict_from_dict(self) -> None:
        """Test conversion to/from dict."""
        ts = _create_test_vector_timestamp({'jarvis': 1, 'prime': 2})
        data = ts.to_dict()
        ts2 = VectorTimestamp.from_dict(data)
        assert ts2.clocks == {'jarvis': 1, 'prime': 2}


class TestCrossRepoDataPacket:
    def test_packet_creation(self) -> None:
        """Test CrossRepoDataPacket creation."""
        packet = _create_test_packet()
        assert isinstance(packet, CrossRepoDataPacket)
        assert packet.packet_id is not None
        assert packet.source_repo == 'jarvis'
        assert packet.target_repo == 'prime'
        assert packet.data_type == 'test_data'
        assert packet.payload == {'test': 'data'}
        assert packet.priority == DataPriority.NORMAL
        assert isinstance(packet.vector_timestamp, VectorTimestamp)

    def test_packet_hash_computation(self) -> None:
        """Test hash computation."""
        payload = {'key1': 'value1', 'key2': 'value2'}
        packet = _create_test_packet(payload)
        assert packet.payload_hash != ''
        
    def test_is_expired(self) -> None:
        """Test expiration logic."""
        # Not expired
        packet = _create_test_packet()
        assert not packet.is_expired()
        
        # Expired (set a short TTL)
        packet.ttl_seconds = 0.01
        time.sleep(0.02)  # Wait for expiry
        assert packet.is_expired()

    def test_to_dict_from_dict(self) -> None:
        """Test to/from dict conversion."""
        payload = {'test': 'data', 'number': 42}
        packet = _create_test_packet(payload)
        data = packet.to_dict()
        packet2 = CrossRepoDataPacket.from_dict(data)
        assert packet2.packet_id == packet.packet_id
        assert packet2.payload == packet.payload
        assert packet2.source_repo == packet.source_repo


class TestDataSyncState:
    def test_sync_state_creation(self) -> None:
        """Test DataSyncState creation."""
        state = DataSyncState()
        assert isinstance(state, DataSyncState)
        assert state.state == SyncState.PENDING
        assert state.sync_id is not None
        

    def test_duration_seconds(self) -> None:
        """Test duration calculation."""
        # Test with no start time
        state = DataSyncState()
        assert state.duration_seconds is None

        # Test with start and completion times
        now = datetime.utcnow()
        state.started_at = now
        state.completed_at = now
        duration = state.duration_seconds
        assert isinstance(duration, float)
        

class TestSyncMetrics:
    def test_metrics_creation(self) -> None:
        """Test SyncMetrics creation."""
        metrics = SyncMetrics()
        assert isinstance(metrics, SyncMetrics)
        assert metrics.packets_sent == 0
        assert metrics.avg_latency_ms == 0.0
        
    def test_avg_latency_calculation(self) -> None:
        """Test average latency calculation."""
        metrics = SyncMetrics()
        metrics.total_latency_ms = 150.0
        metrics.packets_sent = 3
        assert metrics.avg_latency_ms == 50.0
        
    def test_success_rate_calculation(self) -> None:
        """Test success rate calculation."""
        metrics = SyncMetrics()
        metrics.packets_sent = 10
        metrics.packets_failed = 2
        assert metrics.success_rate == 0.8


class TestCompressionTransformer:
    def test_compression_transformer_creation(self) -> None:
        """Test CompressionTransformer creation."""
        transformer = CompressionTransformer()
        assert isinstance(transformer, CompressionTransformer)
        
    def test_can_transform(self) -> None:
        """Test can_transform method."""
        transformer = CompressionTransformer()
        assert transformer.can_transform('training_data')
        assert not transformer.can_transform('plain_text')


class TestEncryptionTransformer:
    def test_encryption_transformer_creation(self) -> None:
        """Test EncryptionTransformer creation."""
        transformer = EncryptionTransformer()
        assert isinstance(transformer, EncryptionTransformer)
        


class TestPriorityDataQueue:
    def test_priority_queue_creation(self) -> None:
        """Test PriorityDataQueue creation."""
        queue = PriorityDataQueue(max_size=10)
        assert isinstance(queue, PriorityDataQueue)
        




class TestDataFlowDirection:
    def test_flow_direction_source_target(self) -> None:
        """Test source and target properties."""
        assert DataFlowDirection.JARVIS_TO_PRIME.source == 'jarvis'
        assert DataFlowDirection.JARVIS_TO_PRIME.target == 'prime'
        
        # Test broadcast
        assert DataFlowDirection.BROADCAST.source == 'all'
        assert DataFlowDirection.BROADCAST.target == 'all'

class TestDataPriority:
    def test_priority_levels(self) -> None:
        """Test priority level ordering."""
        assert DataPriority.CRITICAL.value < DataPriority.HIGH.value
        assert DataPriority.NORMAL.value < DataPriority.LOW.value
        


class TestCrossRepoDataConfig:
    def test_config_defaults(self) -> None:
        """Test default configuration values."""
        config = CrossRepoDataConfig()
        assert isinstance(config, CrossRepoDataConfig)
        assert config.default_sync_mode == SyncMode.EVENTUAL
        



# Tests for helper functions


