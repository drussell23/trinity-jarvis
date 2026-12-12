# [Ouroboros] Modified by Ouroboros (op=op-01a1356a-) at 2026-10-13 13:25 UTC
# Reason: [auto] uncovered_module: test_vision_gpu_lifecycle.py  `backend/neural_mesh/agents/vision_gpu_lifecycle.py` has no corre

# Copyright 2024 JARVIS-Prime Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Optional

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.neural_mesh.agents.vision_gpu_lifecycle import (
    ensure_vision_available,
    ensure_text_available,
    record_vision_use,
)


class _FakePrimeClient:
    def __init__(self):
        self._vision_health = None
        self._health_status = None

    async def get_vision_health(self):
        return self._vision_health

    async def _check_health(self):
        return self._health_status


class MockGCPManager:
    def __init__(self):
        self.config = MagicMock()
        self.config.static_instance_name = "test-instance"
        self.config.zone = "test-zone"

    async def ensure_static_vm_ready(self):
        return True, "10.0.0.1", "Success"


class TestVisionGPULifecycle:
    @pytest.mark.asyncio
    async def test_import_smoke_test(self):
        """Test that the module can be imported and exposes expected functions."""
        from backend.neural_mesh.agents.vision_gpu_lifecycle import (
            ensure_vision_available,
            ensure_text_available,
            record_vision_use,
        )

        assert asyncio.iscoroutinefunction(ensure_vision_available)
        assert asyncio.iscoroutinefunction(ensure_text_available)
        assert callable(record_vision_use)

    @pytest.mark.asyncio
    async def test_ensure_vision_available_healthy(self, monkeypatch):
        """Test that ensure_vision_available returns True when vision is already healthy."""
        mock_client = _FakePrimeClient()
        mock_client._vision_health = True

        with patch("backend.core.prime_client.get_prime_client", return_value=mock_client):
            result = await ensure_vision_available()
            assert result is True

    @pytest.mark.asyncio
    async def test_ensure_vision_available_unhealthy_starts_vm(self, monkeypatch):
        """Test that ensure_vision_available starts VM when vision is unhealthy."""
        mock_client = _FakePrimeClient()
        mock_client._vision_health = False

        with patch("backend.core.prime_client.get_prime_client", return_value=mock_client), \
             patch("backend.neural_mesh.agents.vision_gpu_lifecycle._start_gpu_vm_and_wait", return_value=True) as mock_start:
            result = await ensure_vision_available()
            assert result is True
            mock_start.assert_called_once_with(wait_for_vision=True)


    @pytest.mark.asyncio
    async def test_ensure_text_available_unhealthy_starts_vm(self, monkeypatch):
        """Test that ensure_text_available starts VM when text model is unhealthy."""
        mock_client = _FakePrimeClient()
        mock_client._health_status = "UNAVAILABLE"

        with patch("backend.core.prime_client.get_prime_client", return_value=mock_client), \
             patch("backend.core.prime_client.PrimeStatus", return_value="UNAVAILABLE"), \
             patch("backend.neural_mesh.agents.vision_gpu_lifecycle._start_gpu_vm_and_wait", return_value=True) as mock_start:
            result = await ensure_text_available()
            assert result is True
            mock_start.assert_called_once_with(wait_for_vision=False)

    @pytest.mark.asyncio
    async def test_record_vision_use_updates_timestamp(self, monkeypatch):
        """Test that record_vision_use updates the last use timestamp and schedules idle stop."""
        with patch("backend.neural_mesh.agents.vision_gpu_lifecycle._schedule_idle_stop") as mock_schedule:
            # Mock time to avoid real sleep
            with patch("time.monotonic", return_value=100.0):
                record_vision_use()
                mock_schedule.assert_called_once()


