"""
JARVIS Neural Mesh - Spatial Awareness Agent
=============================================

The "Body" of the Grand Unification - provides 3D OS Awareness (Proprioception)
to all agents in the Neural Mesh.

This agent wraps the Proprioception system and exposes:
- get_spatial_context: Know which Space, Window, and App is active
- switch_to_app: Smart app switching with Yabai teleportation
- find_window: Locate any window across all Spaces
- get_app_locations: Map of all apps and their Spaces

Other agents (like GoogleWorkspaceAgent) can request these services:
    await self.request(
        to_agent="spatial_awareness_agent",
        payload={"action": "switch_to_app", "app_name": "Calendar"}
    )

This enables true multi-agent workflows where the "Chief of Staff"
(Google Agent) can ask the "Body" (Spatial Agent) to navigate to apps.

Author: JARVIS AI System
Version: 1.0.0 - Grand Unification
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from backend.core.action_contract import agent_action, dispatch_action
from ..base.base_neural_mesh_agent import BaseNeuralMeshAgent
from ..data_models import (
    AgentMessage,
    KnowledgeType,
    MessageType,
    MessagePriority,
)

logger = logging.getLogger(__name__)


# Import proprioception functions (lazy to avoid circular imports)
# v78.2: Fixed import paths - use absolute backend.core paths for reliability
def _get_proprioception_functions():
    """
    Lazy import of proprioception functions with multi-path fallback.

    Tries multiple import strategies to handle different execution contexts:
    1. Absolute path (backend.core.*) - Most reliable
    2. Relative path (core.*) - Fallback for certain exec contexts
    3. Direct module import - Last resort

    Returns dict of functions or None if all strategies fail.
    """
    # Strategy 1: Absolute import (preferred)
    try:
        from backend.core.computer_use_bridge import (
            get_current_context,
            switch_to_app_smart,
            get_spatial_manager,
            SpatialContext,
            SwitchOperation,
            SwitchResult,
        )
        logger.debug("[Proprioception] Loaded via absolute import (backend.core)")
        return {
            "get_current_context": get_current_context,
            "switch_to_app_smart": switch_to_app_smart,
            "get_spatial_manager": get_spatial_manager,
            "SpatialContext": SpatialContext,
            "SwitchOperation": SwitchOperation,
            "SwitchResult": SwitchResult,
        }
    except ImportError:
        pass

    # Strategy 2: Relative import (fallback for some PYTHONPATH configs)
    try:
        from core.computer_use_bridge import (
            get_current_context,
            switch_to_app_smart,
            get_spatial_manager,
            SpatialContext,
            SwitchOperation,
            SwitchResult,
        )
        logger.debug("[Proprioception] Loaded via relative import (core)")
        return {
            "get_current_context": get_current_context,
            "switch_to_app_smart": switch_to_app_smart,
            "get_spatial_manager": get_spatial_manager,
            "SpatialContext": SpatialContext,
            "SwitchOperation": SwitchOperation,
            "SwitchResult": SwitchResult,
        }
    except ImportError:
        pass

    # Strategy 3: Dynamic path resolution
    try:
        import sys
        from pathlib import Path

        # Add backend to path if not present
        backend_path = Path(__file__).parent.parent.parent
        if str(backend_path) not in sys.path:
            sys.path.insert(0, str(backend_path))

        from core.computer_use_bridge import (
            get_current_context,
            switch_to_app_smart,
            get_spatial_manager,
            SpatialContext,
            SwitchOperation,
            SwitchResult,
        )
        logger.debug("[Proprioception] Loaded via dynamic path resolution")
        return {
            "get_current_context": get_current_context,
            "switch_to_app_smart": switch_to_app_smart,
            "get_spatial_manager": get_spatial_manager,
            "SpatialContext": SpatialContext,
            "SwitchOperation": SwitchOperation,
            "SwitchResult": SwitchResult,
        }
    except ImportError as e:
        logger.warning(f"[Proprioception] All import strategies failed: {e}")
        return None


@dataclass
class SpatialAwarenessConfig:
    """
    Configuration for Spatial Awareness Agent.

    Inherits all base agent configuration from BaseAgentConfig via composition.
    This ensures compatibility with Neural Mesh infrastructure while maintaining
    agent-specific spatial awareness settings.
    """
    # Base agent configuration (inherited attributes)
    # These are required by BaseNeuralMeshAgent
    heartbeat_interval_seconds: float = 10.0  # Heartbeat frequency
    message_queue_size: int = 1000  # Message queue capacity
    message_handler_timeout_seconds: float = 10.0  # Message processing timeout
    enable_knowledge_access: bool = True  # Enable knowledge graph access
    knowledge_cache_size: int = 100  # Local knowledge cache size
    log_messages: bool = True  # Log message traffic
    log_level: str = "INFO"  # Logging level

    # Spatial Awareness specific configuration
    # Cache settings
    context_cache_ttl_seconds: float = 2.0  # How long to cache spatial context
    # Voice narration
    narrate_switches: bool = True  # Speak when switching apps
    # Cross-repo sharing
    share_context_cross_repo: bool = True  # Write to ~/.jarvis/cross_repo/
    # v6.2 Proactive Parallelism: SpaceLock settings
    space_lock_timeout: float = 30.0  # Max time to hold the lock
    space_lock_queue_size: int = 10  # Max concurrent lock requests


# =============================================================================
# SpaceLock - Critical for Proactive Parallelism
# =============================================================================

class SpaceLock:
    """
    Global Space Lock for safe parallel agent execution.

    When multiple agents run in parallel, they may all try to switch
    macOS Spaces simultaneously. This would cause chaos:
    - Agent A switches to Space 1
    - Agent B switches to Space 2 (while A is still executing)
    - Agent A takes screenshot of Space 2 (wrong context!)

    SpaceLock ensures:
    1. Only ONE agent can switch spaces at a time
    2. Other agents queue and wait their turn
    3. Once on target Space, agents work in parallel (different apps)
    4. Timeout protection prevents deadlocks

    v6.0: Uses lazy asyncio primitive initialization to prevent
    "There is no current event loop in thread" errors when instantiated
    from thread pool executors.

    Usage:
        async with space_lock.acquire("Calendar"):
            # Only I control the display now
            await switch_to_app("Calendar")
            await do_calendar_stuff()
        # Lock released, next agent can switch

    Architecture:
        ┌─────────────────────────────────────────────────────────────┐
        │                    Parallel Agents                          │
        │                                                             │
        │  Agent A (Email) ──┐                                        │
        │  Agent B (Code)  ──┼──▶  SpaceLock  ──▶  Yabai Switch      │
        │  Agent C (Jira)  ──┘      (Queue)                          │
        │                                                             │
        │  Execution Order: A→B→C (serial switches)                   │
        │  But once on Space: Parallel work within each Space        │
        └─────────────────────────────────────────────────────────────┘
    """

    _instance: Optional["SpaceLock"] = None

    def __new__(cls):
        """Singleton pattern - one global lock for all agents."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        # v6.0: Lazy asyncio primitive initialization
        self._switch_lock: Optional[asyncio.Lock] = None
        self._queue: Optional[asyncio.Queue] = None
        self._current_holder: Optional[str] = None
        self._current_app: Optional[str] = None
        self._lock_acquired_time: float = 0.0
        self._timeout = 30.0

        # Statistics
        self._total_acquisitions = 0
        self._total_waits = 0
        self._max_wait_time = 0.0
        self._timeouts = 0

        self._initialized = True
        logger.info("SpaceLock initialized (singleton)")

    def _get_switch_lock(self) -> asyncio.Lock:
        """v6.0: Lazy lock getter - creates lock on first async access."""
        if self._switch_lock is None:
            self._switch_lock = asyncio.Lock()
        return self._switch_lock

    def _get_queue(self) -> asyncio.Queue:
        """v6.0: Lazy queue getter - creates queue on first async access."""
        if self._queue is None:
            self._queue = asyncio.Queue(maxsize=10)
        return self._queue

    @classmethod
    def get_instance(cls) -> "SpaceLock":
        """Get the singleton SpaceLock instance."""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    async def acquire(
        self,
        app_name: str,
        holder_id: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> "SpaceLockContext":
        """
        Acquire the space lock for switching to an app.

        Args:
            app_name: Target app to switch to
            holder_id: Identifier for the lock holder (for debugging)
            timeout: Custom timeout (default: 30s)

        Returns:
            SpaceLockContext for use with async with

        Example:
            async with await space_lock.acquire("Calendar", holder_id="email_agent"):
                await switch_to_calendar()
        """
        return SpaceLockContext(
            lock=self,
            app_name=app_name,
            holder_id=holder_id or f"agent_{id(asyncio.current_task())}",
            timeout=timeout or self._timeout,
        )

    async def _acquire_internal(
        self,
        app_name: str,
        holder_id: str,
        timeout: float,
    ) -> bool:
        """Internal lock acquisition with timeout."""
        import time as time_module
        start_time = time_module.time()  # v6.0: Use time.time() instead of deprecated asyncio.get_event_loop().time()

        try:
            # Try to acquire lock with timeout
            acquired = await asyncio.wait_for(
                self._get_switch_lock().acquire(),  # v6.0: Use lazy getter
                timeout=timeout,
            )

            if acquired:
                wait_time = time_module.time() - start_time
                self._total_acquisitions += 1
                self._total_waits += 1 if wait_time > 0.1 else 0
                self._max_wait_time = max(self._max_wait_time, wait_time)
                self._current_holder = holder_id
                self._current_app = app_name
                self._lock_acquired_time = time_module.time()

                logger.debug(
                    f"SpaceLock acquired by {holder_id} for {app_name} "
                    f"(waited {wait_time:.2f}s)"
                )
                return True

        except asyncio.TimeoutError:
            self._timeouts += 1
            logger.warning(
                f"SpaceLock timeout for {holder_id} trying to switch to {app_name} "
                f"(current holder: {self._current_holder})"
            )
            return False

        return False

    def _release_internal(self, holder_id: str) -> None:
        """Internal lock release."""
        import time as time_module
        if self._current_holder == holder_id:
            hold_time = time_module.time() - self._lock_acquired_time
            logger.debug(
                f"SpaceLock released by {holder_id} (held for {hold_time:.2f}s)"
            )
            self._current_holder = None
            self._current_app = None
            self._lock_acquired_time = 0.0

            # v6.0: Use lazy getter and check if lock exists
            switch_lock = self._get_switch_lock()
            if switch_lock.locked():
                switch_lock.release()
        else:
            logger.warning(
                f"SpaceLock release mismatch: {holder_id} tried to release "
                f"but {self._current_holder} holds the lock"
            )

    def get_stats(self) -> Dict[str, Any]:
        """Get SpaceLock statistics."""
        # v6.0: Safe check for lock status
        is_locked = False
        if self._switch_lock is not None:
            is_locked = self._switch_lock.locked()

        return {
            "total_acquisitions": self._total_acquisitions,
            "total_waits": self._total_waits,
            "max_wait_time_seconds": self._max_wait_time,
            "timeouts": self._timeouts,
            "is_locked": is_locked,
            "current_holder": self._current_holder,
            "current_app": self._current_app,
        }


class SpaceLockContext:
    """Context manager for SpaceLock acquisition."""

    def __init__(
        self,
        lock: SpaceLock,
        app_name: str,
        holder_id: str,
        timeout: float,
    ):
        self.lock = lock
        self.app_name = app_name
        self.holder_id = holder_id
        self.timeout = timeout
        self.acquired = False

    async def __aenter__(self) -> "SpaceLockContext":
        self.acquired = await self.lock._acquire_internal(
            self.app_name,
            self.holder_id,
            self.timeout,
        )
        if not self.acquired:
            raise asyncio.TimeoutError(
                f"Failed to acquire SpaceLock for {self.app_name}"
            )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.acquired:
            self.lock._release_internal(self.holder_id)


# Global SpaceLock instance
_space_lock: Optional[SpaceLock] = None


def get_space_lock() -> SpaceLock:
    """Get the global SpaceLock instance."""
    global _space_lock
    if _space_lock is None:
        _space_lock = SpaceLock.get_instance()
    return _space_lock


class SpatialAwarenessAgent(BaseNeuralMeshAgent):
    """
    Spatial Awareness Agent - The "Body" of JARVIS.

    Provides 3D OS Awareness (Proprioception) to all Neural Mesh agents:
    - Knows which macOS Space is active (1-16)
    - Knows which Window is focused
    - Can teleport to any app across Spaces via Yabai
    - Shares spatial state with other repos (Prime, Reactor Core)

    Capabilities:
    - get_spatial_context: Get current spatial awareness
    - switch_to_app: Smart switch to any app
    - find_window: Locate a window
    - get_app_locations: Get map of all apps -> Spaces

    Usage from other agents:
        result = await coordinator.request(
            to_agent="spatial_awareness_agent",
            payload={"action": "switch_to_app", "app_name": "Calendar"}
        )

    Example flow:
        User: "Check my calendar"
        1. GoogleWorkspaceAgent receives query
        2. GoogleWorkspaceAgent requests spatial_awareness_agent to switch to Calendar
        3. SpatialAwarenessAgent uses Yabai to teleport to Calendar's Space
        4. SpatialAwarenessAgent narrates: "Switching to Calendar on Space 3"
        5. GoogleWorkspaceAgent continues with Calendar operations
    """

    def __init__(self, config: Optional[SpatialAwarenessConfig] = None) -> None:
        """Initialize the Spatial Awareness Agent."""
        super().__init__(
            agent_name="spatial_awareness_agent",
            agent_type="spatial",  # New agent type for spatial awareness
            capabilities={
                "get_spatial_context",
                "switch_to_app",
                "find_window",
                "get_app_locations",
                "proprioception",  # Meta capability
                "3d_os_awareness",  # Meta capability
            },
            version="1.0.0",
        )

        self.config = config or SpatialAwarenessConfig()
        self._proprioception = None  # Lazy load
        self._initialized = False

        # Statistics
        self._context_queries = 0
        self._app_switches = 0
        self._successful_switches = 0
        self._failed_switches = 0
        self._space_teleports = 0

        # Cache
        self._last_context = None
        self._last_context_time = 0.0

    async def on_initialize(self) -> None:
        """Initialize agent resources."""
        logger.info("Initializing SpatialAwarenessAgent v1.0.0 (Grand Unification)")

        # Load proprioception functions
        self._proprioception = _get_proprioception_functions()

        if self._proprioception:
            logger.info("Proprioception functions loaded successfully")
            # Initialize the spatial manager
            try:
                manager = await self._proprioception["get_spatial_manager"]()
                if manager:
                    self._initialized = True
                    logger.info("Spatial Manager initialized - 3D OS Awareness active")
            except Exception as e:
                logger.warning(f"Spatial Manager init failed: {e}")
        else:
            logger.warning(
                "Proprioception not available - SpatialAwarenessAgent limited"
            )

        # Subscribe to spatial-related messages (only if connected to message bus)
        if self.message_bus:
            try:
                await self.subscribe(
                    MessageType.CUSTOM,
                    self._handle_spatial_message,
                )
            except RuntimeError:
                logger.debug("Message bus not available for subscription")

        # Announce availability to other agents (only if connected)
        if self.message_bus:
            try:
                await self.broadcast(
                    message_type=MessageType.ANNOUNCEMENT,
                    payload={
                        "agent": self.agent_name,
                        "event": "agent_ready",
                        "capabilities": list(self.capabilities),
                        "proprioception_available": self._initialized,
                    },
                )
            except RuntimeError:
                logger.debug("Message bus not available for broadcast")

        logger.info(
            f"SpatialAwarenessAgent initialized - "
            f"Proprioception: {'ACTIVE' if self._initialized else 'INACTIVE'}"
        )

    async def on_start(self) -> None:
        """Called when agent starts."""
        logger.info("SpatialAwarenessAgent started - ready for spatial operations")

        # Get initial spatial context
        if self._initialized:
            try:
                context = await self._get_spatial_context()
                if context:
                    logger.info(
                        f"Initial context: Space {context.get('current_space_id')}, "
                        f"App: {context.get('focused_app')}"
                    )
            except Exception as e:
                logger.debug(f"Initial context fetch failed: {e}")

    async def on_stop(self) -> None:
        """Cleanup when agent stops."""
        logger.info(
            f"SpatialAwarenessAgent stopping - "
            f"Switches: {self._app_switches} "
            f"(Success: {self._successful_switches}, "
            f"Failed: {self._failed_switches}), "
            f"Teleports: {self._space_teleports}"
        )

    async def execute_task(self, payload: Dict[str, Any]) -> Any:
        """Run the spatial action *payload* names -- one declared below
        (``@agent_action``; ``action_contract.dispatch_action``). Those
        declarations are the only list of what this agent does."""
        return await dispatch_action(self, payload)

    @agent_action(
        "get_spatial_context",
        summary="Where things are on the desktop now: the focused app and window, the current Space, every app's Spaces.",
        returns="focused_app, focused_window, current_space_id, total_spaces, app_locations",
    )
    async def _action_get_spatial_context(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._get_spatial_context()

    @agent_action(
        "switch_to_app",
        summary="Bring an application to the front, moving to the Space it is on (launching it if needed).",
        requires={"app_name": "the application to switch to"},
        optional={"narrate": {"type": "boolean", "description": "say the switch aloud"}},
        returns="success, app_name (the app now in front), from_space, to_space",
        confirms={"app_name": "app_name"},
        names={"app_name": "app"},
        # One step that does "bring X to the front" whole: the conversational
        # brain may run it itself. Measured 2026-11-23 (core.brain_benchmark,
        # the recorded turn "bring text edit to the front"): with only
        # ``delegate`` able to do it, two models delegated it four times in
        # four -- a planner call before and after a 0.6 s switch.
        reflex=True,
    )
    async def _action_switch_to_app(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        result = await self._switch_to_app(str(payload.get("app_name") or ""),
                                           narrate=payload.get("narrate", self.config.narrate_switches))
        if isinstance(result, dict) and result.get("success") is True and str(result.get("app_name") or "").strip():
            # The whole of what was asked, by one native step: said in its own
            # words (step_speech decides whether they are SAFE to say).
            from backend.core import step_speech
            step_speech.attach(result, f"{str(result['app_name']).strip()} is in front.", is_user_ready=True)
        return result

    @agent_action(
        "find_window",
        summary="Which Space(s) an application's windows are on, and whether it is focused.",
        requires={"app_name": "the application to find"},
        returns="found, app_name, spaces, is_focused, current_space",
        confirms={"app_name": "app_name"},
        names={"app_name": "app"},
    )
    async def _action_find_window(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._find_window(str(payload.get("app_name") or ""))

    @agent_action(
        "get_app_locations",
        summary="Every running application and the Spaces its windows are on.",
        returns="app_locations, total_spaces, current_space",
    )
    async def _action_get_app_locations(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._get_app_locations()

    async def _get_spatial_context(self) -> Dict[str, Any]:
        """Get current spatial context (proprioception)."""
        self._context_queries += 1

        if not self._proprioception:
            return {
                "error": "Proprioception not available",
                "proprioception_active": False,
            }

        # Check cache
        import time
        now = time.time()
        if (
            self._last_context
            and (now - self._last_context_time) < self.config.context_cache_ttl_seconds
        ):
            return self._last_context

        try:
            get_context = self._proprioception["get_current_context"]
            context = await get_context()

            if context:
                # Convert to dict for serialization
                result = {
                    "current_space_id": context.current_space_id,
                    "current_display_id": context.current_display_id,
                    "total_spaces": context.total_spaces,
                    "focused_app": context.focused_app,
                    "focused_window": (
                        asdict(context.focused_window)
                        if context.focused_window
                        else None
                    ),
                    "app_locations": dict(context.app_locations),
                    "timestamp": context.timestamp,
                    "proprioception_active": True,
                    "context_prompt": context.get_context_prompt(),
                }

                # Cache
                self._last_context = result
                self._last_context_time = now

                # Store in knowledge graph
                if self.knowledge_graph:
                    self.note_knowledge(
                        knowledge_type=KnowledgeType.OBSERVATION,
                        data={
                            "type": "spatial_context",
                            "space_id": context.current_space_id,
                            "focused_app": context.focused_app,
                            "total_windows": sum(
                                len(spaces) for spaces in context.app_locations.values()
                            ),
                            "timestamp": context.timestamp,
                        },
                        confidence=1.0,
                        ttl_seconds=60,  # Short TTL - spatial context changes often
                    )

                return result
            else:
                return {
                    "error": "Failed to get spatial context",
                    "proprioception_active": False,
                }

        except Exception as e:
            logger.exception(f"Error getting spatial context: {e}")
            return {
                "error": str(e),
                "proprioception_active": False,
            }

    async def _switch_to_app(
        self,
        app_name: str,
        narrate: bool = True,
    ) -> Dict[str, Any]:
        """
        Smart switch to an app using Yabai teleportation.

        This is the key capability that other agents use to navigate the OS.
        """
        self._app_switches += 1

        if not app_name:
            return {"error": "app_name is required", "success": False}

        if not self._proprioception:
            return {
                "error": "Proprioception not available",
                "success": False,
                "proprioception_active": False,
            }

        try:
            switch_fn = self._proprioception["switch_to_app_smart"]
            SwitchResult = self._proprioception["SwitchResult"]

            result = await switch_fn(app_name, narrate=narrate)

            # Check success
            is_success = result.result in (
                SwitchResult.SUCCESS,
                SwitchResult.ALREADY_FOCUSED,
                SwitchResult.SWITCHED_SPACE,
                SwitchResult.LAUNCHED_APP,
            )

            if is_success:
                self._successful_switches += 1
                if result.from_space != result.to_space:
                    self._space_teleports += 1

            else:
                self._failed_switches += 1

            # Invalidate context cache (we just moved)
            self._last_context = None

            response = {
                "success": is_success,
                "result": result.result.value,
                "app_name": result.app_name,
                "from_space": result.from_space,
                "to_space": result.to_space,
                "window_id": result.window_id,
                "execution_time_ms": result.execution_time_ms,
                "narration": result.narration,
                "space_changed": result.from_space != result.to_space,
                # How it was done, and what could not be -- beside the outcome,
                # never instead of it (``computer_use_bridge.SwitchOperation``).
                "transport": getattr(result, "transport", ""),
                "note": getattr(result, "degraded_note", ""),
            }
            # yabai's state, ONLY when the app's windows were on another Space:
            # a field beside the reason, never in it (computer_use_bridge).
            if getattr(result, "cross_space_mover", ""):
                response["cross_space_mover"] = result.cross_space_mover
            if not is_success:
                response["error"] = getattr(result, "degraded_note", "") or result.narration or result.result.value

            # Log for observability
            if is_success:
                logger.info(
                    f"Switched to {app_name}: {result.result.value} "
                    f"(Space {result.from_space} -> {result.to_space})"
                )

                # Store in knowledge graph
                if self.knowledge_graph:
                    self.note_knowledge(
                        knowledge_type=KnowledgeType.OBSERVATION,
                        data={
                            "type": "app_switch",
                            "app_name": app_name,
                            "from_space": result.from_space,
                            "to_space": result.to_space,
                            "result": result.result.value,
                            "timestamp": datetime.now().isoformat(),
                        },
                        confidence=1.0,
                    )
            else:
                logger.warning(f"Failed to switch to {app_name}: {result.result.value} "
                               f"(via {getattr(result, 'transport', '?')}): {response['error']}")

            return response

        except Exception as e:
            self._failed_switches += 1
            logger.exception(f"Error switching to {app_name}: {e}")
            return {
                "success": False,
                "error": str(e),
                "app_name": app_name,
            }

    async def _find_window(self, app_name: str) -> Dict[str, Any]:
        """Find which Space(s) an app is on."""
        if not app_name:
            return {"error": "app_name is required"}

        context = await self._get_spatial_context()

        if context.get("error"):
            return context

        app_locations = context.get("app_locations", {})

        # Case-insensitive search
        for app, spaces in app_locations.items():
            if app.lower() == app_name.lower():
                return {
                    "app_name": app,
                    "spaces": spaces,
                    "found": True,
                    "is_focused": context.get("focused_app", "").lower() == app_name.lower(),
                    "current_space": context.get("current_space_id"),
                }

        return {
            "app_name": app_name,
            "spaces": [],
            "found": False,
            "is_running": False,
        }

    async def _get_app_locations(self) -> Dict[str, Any]:
        """Get map of all apps and their Spaces."""
        context = await self._get_spatial_context()

        if context.get("error"):
            return context

        return {
            "app_locations": context.get("app_locations", {}),
            "total_spaces": context.get("total_spaces", 0),
            "current_space": context.get("current_space_id"),
        }

    async def _handle_spatial_message(self, message: AgentMessage) -> None:
        """Handle incoming spatial-related messages from other agents."""
        payload = message.payload

        # Check if this is a spatial request
        if payload.get("type") != "spatial_request":
            return

        action = payload.get("action")
        if not action:
            return

        logger.info(
            f"Received spatial request from {message.from_agent}: {action}"
        )

        try:
            # Execute the action
            result = await self.execute_task(payload)

            # Send response
            if self.message_bus:
                await self.message_bus.respond(
                    message,
                    payload={
                        "type": "spatial_response",
                        "action": action,
                        "result": result,
                    },
                    from_agent=self.agent_name,
                )

        except Exception as e:
            logger.exception(f"Error handling spatial message: {e}")
            if self.message_bus:
                await self.message_bus.respond(
                    message,
                    payload={
                        "type": "spatial_response",
                        "action": action,
                        "error": str(e),
                    },
                    from_agent=self.agent_name,
                )

    # =========================================================================
    # Convenience methods for direct access
    # =========================================================================

    async def get_context(self) -> Dict[str, Any]:
        """Quick method to get current spatial context."""
        return await self.execute_task({"action": "get_spatial_context"})

    async def switch_to(
        self,
        app_name: str,
        narrate: bool = True,
    ) -> Dict[str, Any]:
        """Quick method to switch to an app."""
        return await self.execute_task({
            "action": "switch_to_app",
            "app_name": app_name,
            "narrate": narrate,
        })

    async def where_is(self, app_name: str) -> Dict[str, Any]:
        """Quick method to find an app."""
        return await self.execute_task({
            "action": "find_window",
            "app_name": app_name,
        })

    def get_stats(self) -> Dict[str, Any]:
        """Get agent statistics."""
        return {
            "context_queries": self._context_queries,
            "app_switches": self._app_switches,
            "successful_switches": self._successful_switches,
            "failed_switches": self._failed_switches,
            "space_teleports": self._space_teleports,
            "success_rate": (
                self._successful_switches / self._app_switches
                if self._app_switches > 0
                else 1.0
            ),
            "proprioception_active": self._initialized,
            "capabilities": list(self.capabilities),
            "version": "1.0.0",
        }


# =============================================================================
# Factory function for agent registration
# =============================================================================

async def create_spatial_awareness_agent(
    config: Optional[SpatialAwarenessConfig] = None,
) -> SpatialAwarenessAgent:
    """
    Create a Spatial Awareness Agent.

    This is the factory function used by AgentInitializer.

    Args:
        config: Optional configuration

    Returns:
        Configured SpatialAwarenessAgent
    """
    return SpatialAwarenessAgent(config=config)
