# [Ouroboros] Modified by Ouroboros (op=op-01a16843-) at 2026-10-23 10:18 UTC
# Reason: `backend/core/hybrid_router.py` has no corresponding test module. CREATE `tests/test_hybrid_router.py` containing focuse

# Copyright (c) 2024, JARVIS.AI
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

import os
from unittest import mock

import pytest

from backend.core.hybrid_router import (
    HybridRouter,
    RouteDecision,
    RoutingContext,
)

class TestHybridRouter:
    def test_import_smoke(self):
        # Ensure the module can be imported without errors
        assert HybridRouter is not None
        assert RouteDecision is not None
        assert RoutingContext is not None

    @pytest.fixture
    def basic_config(self):
        return {
            "hybrid": {
                "routing": {
                    "rules": [
                        {
                            "name": "test_rule",
                            "match": {
                                "all": True,
                            },
                            "route_to": "local",
                        }
                    ],
                    "strategy": "capability_based",
                }
            }
        }

    @pytest.fixture
    def router(self, basic_config):
        return HybridRouter(basic_config)

    def test_init_with_empty_config(self):
        # Test initialization with empty config
        router = HybridRouter({})
        assert router.rules == []
        assert router.strategy == "capability_based"


    def test_route_with_match_returns_decision(self, router):
        context = RoutingContext(command="test command")
        decision, backend_name, metadata = router.route(context)
        assert decision == RouteDecision.LOCAL
        assert backend_name == "local"
        assert metadata["rule"] == "test_rule"






    def test_route_with_no_gcp_controller(self, router):
        with mock.patch("backend.core.hybrid_router._get_gcp_controller", return_value=None):
            rule = {
                "name": "gcp_rule",
                "match": {},
                "route_to": "cloud",
            }
            router.rules.append(rule)
            context = RoutingContext(command="test command")
            decision, backend_name, metadata = router.route(context)
            assert decision == RouteDecision.LOCAL  # Should fallback to local

    def test_get_cost_routing_stats_empty(self, router):
        stats = router.get_cost_routing_stats()
        assert stats["cost_denied_count"] == 0
        assert stats["supervisor_denied_count"] == 0
        assert stats["fallback_to_local_count"] == 0


    def test_record_backend_activity(self, router):
        with mock.patch("time.time", return_value=1234567890.0):
            router.record_backend_activity("gcp")
            assert "gcp" in router._backend_activity
            assert router._backend_activity["gcp"] == 1234567890.0

    def test_register_backend_capabilities(self, router):
        router.register_backend_capabilities("test_backend", ["cap1", "cap2"])
        assert "test_backend" in router._backend_capabilities
        assert router._backend_capabilities["test_backend"] == ["cap1", "cap2"]

    def test_get_backends_for_capability(self, router):
        router.register_backend_capabilities("backend1", ["vision_capture"])
        router.register_backend_capabilities("backend2", ["text_processing"])
        backends = router.get_backends_for_capability("vision_capture")
        assert backends == ["backend1"]

    def test_is_capability_cache_stale(self, router):
        # Test when backend not in cache (should be stale)
        assert router.is_capability_cache_stale("new_backend") is True

        # Test when backend in cache and fresh
        router.register_backend_capabilities("test_backend", ["cap1"])
        assert router.is_capability_cache_stale("test_backend") is False
