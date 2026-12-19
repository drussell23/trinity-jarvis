#!/usr/bin/env python3
"""The planner's expansion of a request into tasks, with nothing called.

    python3 -m pytest tests/integration/test_live_smoke.py -v -s
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Ensure project root is on path
_project_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(_project_root))
sys.path.insert(0, str(_project_root / "backend"))


def _silent_agent():
    """The planner as these expansion tests need it: it expands, and says
    nothing. Its default narrates every prediction aloud through the
    machine's speech, which no test may do."""
    from backend.neural_mesh.agents.predictive_planning_agent import (
        PredictivePlanningAgent,
        PredictivePlanningConfig,
    )
    return PredictivePlanningAgent(PredictivePlanningConfig(narrate_predictions=False))


class TestLiveSmoke:
    """The planner's expansion of real requests, with nothing called."""

    # ------------------------------------------------------------------
    # Test 1: Expand a command (no external calls, always safe)
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_expand_start_my_day(self):
        """Expand 'Start my day' into parallel tasks and display the plan."""
        agent = _silent_agent()
        # Don't call on_initialize() — avoids Claude API requirement

        prediction = await agent.expand_intent("Start my day")

        print("\n" + "=" * 70)
        print(f"  INTENT: {prediction.detected_intent.value}")
        print(f"  CONFIDENCE: {prediction.confidence:.0%}")
        print(f"  TASKS EXPANDED: {len(prediction.expanded_tasks)}")
        print("=" * 70)

        for i, task in enumerate(prediction.expanded_tasks, 1):
            print(f"  {i}. [{task.priority}] {task.goal}")
            if task.target_app:
                print(f"       App: {task.target_app}")

        # Convert to workflow tasks
        workflow_tasks = await agent.to_workflow_tasks(prediction)  # async since 8233fe9eee

        print("\n" + "-" * 70)
        print("  WORKFLOW TASKS (ready for orchestrator):")
        print("-" * 70)
        for wt in workflow_tasks:
            print(
                f"  [{wt.priority.name:8s}] "
                f"{wt.required_capability:25s} → {wt.name[:45]}"
            )
            if wt.fallback_capability:
                print(f"           fallback: {wt.fallback_capability}")

        print("=" * 70)

        assert prediction.detected_intent.value == "work_mode"
        assert len(prediction.expanded_tasks) >= 2

    @pytest.mark.asyncio
    async def test_expand_draft_email(self):
        """Expand 'Draft an email to my team about the project update'."""
        agent = _silent_agent()
        prediction = await agent.expand_intent(
            "Draft an email to my team about the project update"
        )

        print("\n" + "=" * 70)
        print(f"  INTENT: {prediction.detected_intent.value}")
        print(f"  CONFIDENCE: {prediction.confidence:.0%}")
        print("=" * 70)

        workflow_tasks = await agent.to_workflow_tasks(prediction)  # async since 8233fe9eee
        for wt in workflow_tasks:
            print(
                f"  [{wt.priority.name:8s}] "
                f"{wt.required_capability:25s} → {wt.name[:45]}"
            )

        # Email command should produce at least one workspace-capable task
        capabilities = {t.required_capability for t in workflow_tasks}
        assert "handle_workspace_query" in capabilities or "computer_use" in capabilities
