"""Vision Bridge -- the brainstem's way onto the screen: the ONE vision loop.

A vision task from the cloud (``vision_task`` events) is carried out by
``backend.vision.lean_loop.LeanVisionLoop`` -- the loop the assistant's task
runner and the HUD use -- after the shared capture pipeline
(``backend.vision.vision_activator.VisionActivator``: ScreenCaptureKit into
shared memory) has been started. The bridge had a JARVIS-CU orchestrator and a
capture pipeline of its own.

Activation: lazy -- on the first vision task, or at boot when
JARVIS_VISION_LOOP_ENABLED=true.
"""

import logging
import os
import time
from typing import Optional

logger = logging.getLogger("jarvis.brainstem.vision")


class VisionBridge:
    """Starts the shared capture pipeline and hands goals to the vision loop."""

    def __init__(self) -> None:
        self._active: bool = False

    @property
    def is_active(self) -> bool:
        return self._active

    async def activate(self) -> bool:
        """Start the capture pipeline on demand. The loop works without it
        (its other capture tiers), so a failure here is said, not fatal."""
        if self._active:
            return True
        logger.info("[Vision] Activating vision pipeline...")
        try:
            self._active = await self._start_pipeline()
        except Exception as e:  # noqa: BLE001
            logger.error("[Vision] Activation failed: %s", e)
            self._active = False
        return self._active

    async def deactivate(self) -> None:
        """Stop the shared capture pipeline."""
        if not self._active:
            return
        try:
            from backend.vision.vision_activator import VisionActivator
            await VisionActivator.get_instance().shutdown()
        except Exception as e:  # noqa: BLE001
            logger.warning("[Vision] capture pipeline stop error: %s", e)
        self._active = False
        logger.info("[Vision] Vision pipeline deactivated")

    async def execute_goal(self, goal: str, screenshot_b64: Optional[str] = None) -> Optional[dict]:
        """Carry out *goal* on the screen. The loop looks at the screen itself
        each turn, so the HUD's picture (*screenshot_b64*) is not handed to it.
        The result carries ``steps_completed`` / ``steps_total`` /
        ``layers_used`` / ``elapsed_s`` / ``error`` (``lean_loop.task_summary``).
        None when the loop could not be reached."""
        if not self._active:
            await self.activate()
        try:
            from backend.vision.lean_loop import LeanVisionLoop, task_summary
        except ImportError as e:
            logger.error("[Vision] the vision loop is not available: %s", e)
            return None
        logger.info("[Vision] Executing goal: %s", goal[:80])
        started = time.monotonic()
        try:
            result = await LeanVisionLoop.get_instance().run(goal)
        except Exception as e:  # noqa: BLE001
            logger.error("[Vision] Goal execution failed: %s", e)
            return None
        return task_summary(result, time.monotonic() - started)

    async def _start_pipeline(self) -> bool:
        from backend.vision.vision_activator import VisionActivator
        return await VisionActivator.get_instance().ensure_vision()

    def should_auto_activate(self) -> bool:
        """Check if vision should start automatically at boot."""
        return os.environ.get(
            "JARVIS_VISION_LOOP_ENABLED", "false"
        ).lower() in ("true", "1", "yes")
