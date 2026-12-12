# [Ouroboros] Modified by Ouroboros (op=op-01a16c88-) at 2026-10-24 06:14 UTC
# Reason: `backend/core/context/multi_space_context_graph.py` has no corresponding test module. CREATE `tests/test_multi_space_con

import asyncio
import json
import tempfile
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
from backend.core.context.multi_space_context_graph import (
    ContextType,
    ActivitySignificance,
    TerminalContext,
    BrowserContext,
    IDEContext,
    GenericAppContext,
    ApplicationContext,
    ActivityEvent,
    SpaceContext,
    MultiSpaceContextGraph,
)


class TestMultiSpaceContextGraph:
    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        assert MultiSpaceContextGraph is not None


    def test_get_or_create_space(self):
        """Test get_or_create_space method."""
        graph = MultiSpaceContextGraph()
        space = graph.get_or_create_space(1)
        assert isinstance(space, SpaceContext)
        assert space.space_id == 1
        
        # Test that it returns the same space on second call
        space2 = graph.get_or_create_space(1)
        assert space is space2






















