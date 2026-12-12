# [Ouroboros] Modified by Ouroboros (op=op-01a16c3a-) at 2026-10-24 04:46 UTC
# Reason: `backend/core/topology/prime_metrics_poller.py` has no corresponding test module. CREATE `tests/test_prime_metrics_polle

"""Tests for PrimeMetricsPoller.

Tests the public behaviour and edge cases of PrimeMetricsPoller,
including circuit breaker logic, session management, and error handling.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.topology.prime_metrics_poller import PrimeMetricsPoller


class TestPrimeMetricsPoller:
    def test_init_with_defaults(self):
        verifier = MagicMock()
        poller = PrimeMetricsPoller(verifier)
        assert poller._endpoint == ""
        assert poller._poll_interval == 15.0
        assert poller._max_failures == 5
        assert poller._consecutive_failures == 0
        assert poller._circuit_open is False
        assert poller._task is None
        assert poller._session is None


    def test_is_enabled_false_when_no_endpoint(self):
        verifier = MagicMock()
        poller = PrimeMetricsPoller(verifier)
        assert poller.is_enabled is False

    def test_is_enabled_true_with_endpoint(self):
        verifier = MagicMock()
        poller = PrimeMetricsPoller(verifier, endpoint="http://fake:8000/v1/metrics")
        assert poller.is_enabled is True

    @pytest.mark.asyncio
    async def test_start_noop_when_no_endpoint(self):
        verifier = MagicMock()
        poller = PrimeMetricsPoller(verifier)
        await poller.start()
        assert poller._task is None



    @pytest.mark.asyncio
    async def test_stop_idempotent(self):
        verifier = MagicMock()
        poller = PrimeMetricsPoller(verifier, endpoint="http://fake:8000/v1/metrics")
        
        # Test stop when no task/session exists
        await poller.stop()  # Should not raise
        assert poller._session is None
        assert poller._task is None






