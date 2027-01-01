"""HUD Governance Boot — boots the Ouroboros pipeline for HUD mode.

Starts one only where this deployment gives the engine to the supervisor
(lifecycle_ownership); `ov` owns it by default.

Progressive Readiness: each step is independently fault-isolated.
If governance fails, HUD still serves API and CU tasks.
"""
import asyncio
import logging
import os

from backend.core.async_offload import import_off_loop
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


@dataclass
class HudGovernanceContext:
    """Holds references to governance components booted in HUD mode."""
    stack: Optional[Any]
    gls: Optional[Any]
    intake: Optional[Any]
    #: By design, not a failure: another process owns the engine.
    owned_elsewhere: bool = False

    @property
    def is_active(self) -> bool:
        """True if GovernedLoopService reached ACTIVE or DEGRADED state."""
        if self.gls is None:
            return False
        state = getattr(self.gls, "state", None)
        return state is not None and state.name in ("ACTIVE", "DEGRADED")

    def report(self, log: logging.Logger) -> None:
        """How the boot ended, once. Another owner's engine is no fault here
        and was already said."""
        if self.is_active:
            log.info("[HUD] Ouroboros governance ACTIVE — full pipeline operational")
        elif not self.owned_elsewhere:
            log.warning("[HUD] Ouroboros governance DEGRADED — partial pipeline")


def _left_to_its_owner() -> bool:
    """Asked before anything is imported or built: `ov` holding the engine
    while this process started another is the dual ownership
    ``lifecycle_ownership`` exists to end."""
    from backend.core.ouroboros.governance.lifecycle_ownership import (
        OWNER_SUPERVISOR, bypass_note, supervisor_owns_governance,
    )
    if supervisor_owns_governance():
        return False
    logger.info("[HUD-Gov] %s", bypass_note(OWNER_SUPERVISOR))
    return True


async def start_hud_governance(project_root: Path) -> HudGovernanceContext:
    """Boot the Ouroboros governance stack for HUD mode.

    Partial failure returns a degraded context, never raises.
    """
    if _left_to_its_owner():
        return HudGovernanceContext(stack=None, gls=None, intake=None, owned_elsewhere=True)
    stack = gls = intake = None

    # safe_say for narrator injection
    _say_fn = None
    try:
        from backend.core.supervisor.unified_voice_orchestrator import safe_say
        _say_fn = safe_say
    except ImportError:
        logger.debug("[HUD-Gov] safe_say not available — narrators will be silent")

    # Step 1: GovernanceStack
    try:
        # Off-loop: this graph reaches semantic_guardian, whose module body was
        # caught holding the loop for 2.34s on an import lock (stall dump 1).
        GovernanceConfig, create_governance_stack = await import_off_loop(
            "backend.core.ouroboros.governance.integration",
            "GovernanceConfig",
            "create_governance_stack",
        )
        _gov_config = GovernanceConfig.from_env_and_args(None)
        stack = await asyncio.wait_for(
            create_governance_stack(_gov_config),
            timeout=15.0,
        )
        await stack.start()
        # Fix ChangeEngine project_root: default ledger under ~/.jarvis resolves
        # parent chain to home dir, not repo. Override to actual project root.
        if hasattr(stack, "change_engine") and stack.change_engine is not None:
            stack.change_engine._project_root = Path(project_root)
        logger.info("[HUD-Gov] GovernanceStack started")
    except Exception as exc:
        logger.warning("[HUD-Gov] GovernanceStack failed (governance disabled): %s", exc)
        return HudGovernanceContext(stack=None, gls=None, intake=None)

    # Step 2: GovernedLoopService
    try:
        # Off-loop: the worst measured stall in the process. This import pulls
        # governed_loop_service:89 -> oracle.py:73 -> networkx, and blocked the
        # loop for 12.38s waiting on a module lock a background thread already
        # held (stall dump 2).
        GovernedLoopConfig, GovernedLoopService = await import_off_loop(
            "backend.core.ouroboros.governance.governed_loop_service",
            "GovernedLoopConfig",
            "GovernedLoopService",
        )
        _loop_config = GovernedLoopConfig.from_env(project_root=project_root)

        # Optional PrimeClient
        _prime_client = None
        try:
            from backend.core.prime_client import get_prime_client
            _prime_client = await asyncio.wait_for(get_prime_client(), timeout=5.0)
        except Exception:
            logger.debug("[HUD-Gov] PrimeClient not available — J-Prime features degraded")

        gls = GovernedLoopService(
            stack=stack,
            prime_client=_prime_client,
            config=_loop_config,
            active_brain_set=frozenset(),  # No handshake — gate disabled
            say_fn=_say_fn,
        )
        # THE SHIELD ABANDONS THE WAIT, NOT THE WORK.
        #
        # `wait_for` cancels what it waits on; `shield` prevents that, so on
        # timeout this stops waiting while `gls.start()` KEEPS RUNNING with
        # nobody watching it. If it later raised, the traceback went to the
        # loop's default handler and was lost. If it later SUCCEEDED,
        # governance was running while the system had already announced
        # itself DEGRADED — and every boot log says exactly that.
        #
        # Keeping the shield is right: a governance service half-started and
        # then cancelled is worse than one still starting. What was missing is
        # anyone observing how it ends.
        from backend.core.ouroboros.telemetry.task_harvester import watch
        _start = asyncio.ensure_future(gls.start())
        watch(_start, what="GovernedLoopService.start",
              target_files=("backend/core/ouroboros/governance/"
                            "governed_loop_service.py",))
        await asyncio.wait_for(asyncio.shield(_start), timeout=30.0)
        stack.governed_loop_service = gls
        logger.info("[HUD-Gov] GovernedLoopService started (state=%s)", gls.state.name)
    except Exception as exc:
        # NEVER `%s` A BARE EXCEPTION.
        #
        # `str(asyncio.TimeoutError())` is the empty string, so this line
        # printed "[HUD-Gov] GovernedLoopService failed:" and nothing else, on
        # every boot, for as long as the timeout has been firing. A message
        # with no content and a level nobody reads are the same bug in
        # different clothes — `describe_exception` leads with the TYPE, so a
        # nameless exception still says what it was.
        #
        # The shielded task above outlives this handler, so its real outcome
        # arrives later through the harvester rather than being inferred here.
        from backend.core.ouroboros.telemetry.task_harvester import (
            describe_exception, get_task_harvester,
        )
        get_task_harvester().record(
            exc, what="GovernedLoopService boot",
            target_files=("backend/core/ouroboros/governance/"
                          "hud_governance_boot.py",))
        logger.warning("[HUD-Gov] GovernedLoopService failed: %s",
                       describe_exception(exc))
        return HudGovernanceContext(stack=stack, gls=None, intake=None)

    # Step 3: IntakeLayerService
    try:
        from backend.core.ouroboros.governance.intake.intake_layer_service import (
            IntakeLayerConfig,
            IntakeLayerService,
        )
        _intake_config = IntakeLayerConfig.from_env(project_root=project_root)
        intake = IntakeLayerService(gls=gls, config=_intake_config, say_fn=_say_fn)
        await asyncio.wait_for(asyncio.shield(intake.start()), timeout=30.0)
        logger.info("[HUD-Gov] IntakeLayerService started (state=%s)", intake.state.name)
    except Exception as exc:
        logger.warning("[HUD-Gov] IntakeLayerService failed: %s", exc)

    return HudGovernanceContext(stack=stack, gls=gls, intake=intake)


async def stop_hud_governance(ctx: HudGovernanceContext) -> None:
    """Shutdown governance in reverse order. Fault-isolated — never raises."""
    # 1. IntakeLayerService
    if ctx.intake is not None:
        try:
            await asyncio.wait_for(ctx.intake.stop(), timeout=10.0)
            logger.info("[HUD-Gov] IntakeLayerService stopped")
        except Exception as exc:
            logger.debug("[HUD-Gov] IntakeLayerService stop error: %s", exc)

    # 2. Clear stack back-reference
    if ctx.stack is not None:
        ctx.stack.governed_loop_service = None

    # 3. GovernedLoopService
    if ctx.gls is not None:
        try:
            await asyncio.wait_for(ctx.gls.stop(), timeout=10.0)
            logger.info("[HUD-Gov] GovernedLoopService stopped")
        except Exception as exc:
            logger.debug("[HUD-Gov] GovernedLoopService stop error: %s", exc)

    # 4. GovernanceStack
    if ctx.stack is not None:
        try:
            await asyncio.wait_for(ctx.stack.stop(), timeout=10.0)
            logger.info("[HUD-Gov] GovernanceStack stopped")
        except Exception as exc:
            logger.debug("[HUD-Gov] GovernanceStack stop error: %s", exc)
