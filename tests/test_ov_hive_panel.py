# [Ouroboros] Modified by Ouroboros (op=op-01a16a16-) at 2026-10-23 18:51 UTC
# Reason: `backend/core/ouroboros/cli/ov_hive_panel.py` has no corresponding test module. CREATE `tests/test_ov_hive_panel.py` con

from __future__ import annotations
import asyncio
import time
from dataclasses import replace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch
import pytest

from backend.core.ouroboros.cli.ov_hive_panel import (
    HiveFeedModel,
    render_hive_feed,
    run_hive_panel,
    ConnState,
    TelemetryConnectionManager,
)


_NOW = time.time()
_RECENT = _NOW - 1

def _make_frame(**overrides) -> Dict[str, Any]:
    """Build a hive frame with default values."""
    defaults = dict(
        hive=True,
        ts=_NOW,
        actor_id="test_actor",
        source_brain="test_brain",
        subsystem="test_subsystem",
        action_summary="test_action",
        narration_text="test_narration",
        severity="info",
        source_fabric="test_fabric",
    )
    defaults.update(overrides)
    return defaults

def _make_conn_state(state: str) -> MagicMock:
    """Build a mock ConnState."""
    mock_state = MagicMock()
    mock_state.value = state
    return mock_state


class TestHiveFeedModel:
    def test_ingest_hive_frame(self):
        model = HiveFeedModel()
        frame = _make_frame()
        model.ingest(frame)

        assert len(model.lines) == 1
        assert model.lines[0][0] == frame["ts"]
        assert model.lines[0][1] == frame["actor_id"]
        assert model.lines[0][2] == frame["subsystem"]
        assert model.lines[0][3] == frame["action_summary"]
        assert model.lines[0][4] == frame["severity"]
        assert "test_fabric" in model.seen_fabrics

    def test_ingest_non_hive_frame(self):
        model = HiveFeedModel()
        frame = _make_frame(hive=False)
        model.ingest(frame)

        assert len(model.lines) == 0
        assert len(model.seen_fabrics) == 0

    def test_ingest_frame_without_actor_id(self):
        model = HiveFeedModel()
        frame = _make_frame(actor_id=None, source_brain="fallback")
        model.ingest(frame)

        assert model.lines[0][1] == "fallback"

    def test_ingest_frame_without_subsystem(self):
        model = HiveFeedModel()
        frame = _make_frame(subsystem=None)
        model.ingest(frame)

        assert model.lines[0][2] == "bus"

    def test_ingest_frame_without_action_summary(self):
        model = HiveFeedModel()
        frame = _make_frame(action_summary=None, narration_text="fallback")
        model.ingest(frame)

        assert model.lines[0][3] == "fallback"

    def test_ingest_frame_without_severity(self):
        model = HiveFeedModel()
        frame = _make_frame(severity=None)
        model.ingest(frame)

        assert model.lines[0][4] == "info"

    def test_ingest_frame_without_source_fabric(self):
        model = HiveFeedModel()
        frame = _make_frame(source_fabric=None)
        model.ingest(frame)

        assert "?" in model.seen_fabrics

    def test_ingest_over_capacity_trims_lines(self):
        model = HiveFeedModel()
        # Fill up to max capacity
        for i in range(501):  # 500 + 1 extra to test trimming
            model.ingest(_make_frame(ts=_NOW + i))

        assert len(model.lines) == 500
        assert model.lines[0][0] == _NOW + 1  # First one trimmed


class TestRenderHiveFeed:
    def test_render_empty_feed(self):
        model = HiveFeedModel()
        state = _make_conn_state("ATTACHED")

        with patch("rich.panel.Panel") as mock_panel, \
             patch("rich.table.Table") as mock_table, \
             patch("rich.text.Text") as mock_text, \
             patch("rich.console.Group") as mock_group:
            result = render_hive_feed(model, state)

            # Should create a panel with empty feed
            assert mock_panel.called

    def test_render_with_online_state(self):
        model = HiveFeedModel()
        model.ingest(_make_frame())
        state = _make_conn_state("ATTACHED")

        with patch("rich.panel.Panel") as mock_panel, \
             patch("rich.table.Table") as mock_table, \
             patch("rich.text.Text") as mock_text, \
             patch("rich.console.Group") as mock_group:
            result = render_hive_feed(model, state)

            assert mock_panel.called

    def test_render_with_offline_state(self):
        model = HiveFeedModel()
        model.ingest(_make_frame())
        state = _make_conn_state("RECONNECTING")

        with patch("rich.panel.Panel") as mock_panel, \
             patch("rich.table.Table") as mock_table, \
             patch("rich.text.Text") as mock_text, \
             patch("rich.console.Group") as mock_group:
            result = render_hive_feed(model, state)

            assert mock_panel.called


class TestRunHivePanel:
    @pytest.mark.asyncio
    async def test_run_hive_panel_smoke(self):
        # Smoke test - just ensure it doesn't crash on basic setup
        with patch("rich.console.Console") as mock_console, \
             patch("rich.live.Live") as mock_live, \
             patch("backend.core.ouroboros.cli.ov_hive_panel.TelemetryConnectionManager") as mock_mgr:
            
            # Mock the manager
            mock_manager = MagicMock()
            mock_manager.state = ConnState.ATTACHED
            mock_manager.run.return_value = asyncio.sleep(0.1)
            mock_manager.stop = MagicMock()
            
            mock_mgr.return_value = mock_manager
            
            # Mock the live update to avoid actual rendering
            mock_live_instance = MagicMock()
            mock_live.return_value.__enter__.return_value = mock_live_instance
            
            result = await run_hive_panel(
                manager=mock_manager,
                refresh_hz=1.0,
                stop_after_s=0.1
            )
            
            assert result == 0

    @pytest.mark.asyncio
    async def test_run_hive_panel_with_custom_manager(self):
        with patch("rich.console.Console") as mock_console, \
             patch("rich.live.Live") as mock_live, \
             patch("backend.core.ouroboros.cli.ov_hive_panel.TelemetryConnectionManager") as mock_mgr:
            
            # Mock the manager
            mock_manager = MagicMock()
            mock_manager.state = ConnState.ATTACHED
            mock_manager.run.return_value = asyncio.sleep(0.1)
            mock_manager.stop = MagicMock()
            mock_manager._on_frame = MagicMock()
            
            mock_mgr.return_value = mock_manager
            
            # Mock the live update to avoid actual rendering
            mock_live_instance = MagicMock()
            mock_live.return_value.__enter__.return_value = mock_live_instance
            
            result = await run_hive_panel(
                manager=mock_manager,
                refresh_hz=1.0,
                stop_after_s=0.1
            )
            
            assert result == 0