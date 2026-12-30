"""Tests for HUD governance boot (Sub-project E)."""
import asyncio
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# HudGovernanceContext
# ---------------------------------------------------------------------------

def test_hud_gov_context_is_active_when_gls_active():
    """is_active returns True when GLS state is ACTIVE."""
    from backend.core.ouroboros.governance.hud_governance_boot import HudGovernanceContext
    gls = MagicMock()
    gls.state = MagicMock()
    gls.state.name = "ACTIVE"
    ctx = HudGovernanceContext(stack=MagicMock(), gls=gls, intake=MagicMock())
    assert ctx.is_active is True


def test_hud_gov_context_is_active_when_degraded():
    """is_active returns True when GLS state is DEGRADED."""
    from backend.core.ouroboros.governance.hud_governance_boot import HudGovernanceContext
    gls = MagicMock()
    gls.state = MagicMock()
    gls.state.name = "DEGRADED"
    ctx = HudGovernanceContext(stack=MagicMock(), gls=gls, intake=MagicMock())
    assert ctx.is_active is True


def test_hud_gov_context_inactive_when_gls_none():
    """is_active returns False when GLS is None."""
    from backend.core.ouroboros.governance.hud_governance_boot import HudGovernanceContext
    ctx = HudGovernanceContext(stack=None, gls=None, intake=None)
    assert ctx.is_active is False


def test_hud_gov_context_inactive_when_gls_failed():
    """is_active returns False when GLS state is FAILED."""
    from backend.core.ouroboros.governance.hud_governance_boot import HudGovernanceContext
    gls = MagicMock()
    gls.state = MagicMock()
    gls.state.name = "FAILED"
    ctx = HudGovernanceContext(stack=MagicMock(), gls=gls, intake=None)
    assert ctx.is_active is False


# ---------------------------------------------------------------------------
# stop_hud_governance
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_stop_hud_governance_handles_none_components():
    """Shutdown with all-None components does not raise."""
    from backend.core.ouroboros.governance.hud_governance_boot import (
        HudGovernanceContext, stop_hud_governance,
    )
    ctx = HudGovernanceContext(stack=None, gls=None, intake=None)
    await stop_hud_governance(ctx)  # must not raise


@pytest.mark.asyncio
async def test_stop_hud_governance_calls_stop_reverse_order():
    """Shutdown calls stop in reverse order: intake → gls → stack."""
    from backend.core.ouroboros.governance.hud_governance_boot import (
        HudGovernanceContext, stop_hud_governance,
    )
    call_order = []
    intake = MagicMock()
    intake.stop = AsyncMock(side_effect=lambda: call_order.append("intake"))
    gls = MagicMock()
    gls.stop = AsyncMock(side_effect=lambda: call_order.append("gls"))
    stack = MagicMock()
    stack.stop = AsyncMock(side_effect=lambda: call_order.append("stack"))
    stack.governed_loop_service = gls

    ctx = HudGovernanceContext(stack=stack, gls=gls, intake=intake)
    await stop_hud_governance(ctx)
    assert call_order == ["intake", "gls", "stack"]


# ---------------------------------------------------------------------------
# One owner: HUD mode starts an engine only where the supervisor owns it
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("owner, builds", [(None, False), ("ov", False), ("supervisor", True)])
def test_the_engine_is_built_only_for_its_owner(monkeypatch, tmp_path, owner, builds):
    from backend.core.ouroboros.governance import hud_governance_boot as boot
    asked = []

    async def refuse(module, *names):
        asked.append(module)
        raise ImportError("not built in a test")
    monkeypatch.setattr(boot, "import_off_loop", refuse)
    if owner is None:
        monkeypatch.delenv("JARVIS_GOVERNANCE_OWNER", raising=False)
    else:
        monkeypatch.setenv("JARVIS_GOVERNANCE_OWNER", owner)
    ctx = asyncio.run(boot.start_hud_governance(tmp_path))
    assert bool(asked) is builds
    assert ctx.owned_elsewhere is not builds
    assert (ctx.stack, ctx.gls, ctx.intake) == (None, None, None)


@pytest.mark.parametrize("state, elsewhere, level", [
    ("ACTIVE", False, "INFO"), ("FAILED", False, "WARNING"), (None, True, None)])
def test_an_engine_left_to_its_owner_is_not_reported_as_degraded(caplog, state, elsewhere, level):
    import logging
    from types import SimpleNamespace
    from backend.core.ouroboros.governance.hud_governance_boot import HudGovernanceContext
    gls = SimpleNamespace(state=SimpleNamespace(name=state)) if state else None
    with caplog.at_level(logging.INFO):
        HudGovernanceContext(None, gls, None, owned_elsewhere=elsewhere).report(logging.getLogger("hud"))
    assert [r.levelname for r in caplog.records] == ([level] if level else [])
