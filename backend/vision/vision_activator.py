"""
Vision Activator -- the main display's capture stream, held while a task needs it.

Starts the capture pipeline (ScreenCaptureKit into shared memory, the
vision loop's first capture tier) when a command that acts on the screen
asks for it, and lets it go when no task holds it any more (Memory
Sovereign A1): the stream is a lease
(``backend.core.leases``) tied to the task that asked -- released when that
task ends, however it ends -- and it outlives its last holder by the
policy's ``vision_loop.main_display.linger_s`` (task after task, one
stream). It used to start on the first command and run for the rest of the
session, copying frames nobody read. Not declared (or not a number >= 0):
said, and the stream stops with its last holder.

Usage:
    await VisionActivator.get_instance().ensure_vision()   # held until this task ends
    # then backend.vision.lean_loop.LeanVisionLoop carries out the goal

    pipeline = await VisionActivator.get_instance().stream()   # the same hold, given the stream:
    # a standing reader (VisionCortex's perception loop) reads it and starts none of its own

A stream that failed is started again by the next task that asks -- unless
the user stopped the capture or it is not authorised (said, never retried).
The kernel's shutdown stops it (``leases.stop_every``).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The one key of the main display's stream in the registry.
MAIN = "display:main"


def _linger_s(_key: Any) -> float:
    """The policy's ``vision_loop.main_display.linger_s`` (raises when it is
    not a number >= 0: the registry then stops with the last holder, said)."""
    from backend.core import policy_file

    declared = (policy_file.section("vision_loop").get("main_display") or {}).get("linger_s")
    if isinstance(declared, bool) or not isinstance(declared, (int, float)) or declared < 0:
        raise ValueError(f"vision_loop.main_display.linger_s is not a number >= 0 ({declared!r})")
    return float(declared)


def _refusal(pipeline: Any) -> Optional[BaseException]:
    if getattr(pipeline, "failure_terminal", False):
        return RuntimeError(f"the main display cannot be captured: {pipeline.failure}")
    return None


class VisionActivator:
    """The main display's capture stream, leased per task."""

    _instance: Optional["VisionActivator"] = None

    def __init__(self) -> None:
        from backend.core.leases import Leases

        self._frame_pipeline: Any = None
        self._leases = Leases("VisionActivator", start=self._start, stop=self._stop, linger_s=_linger_s,
                              failed=lambda pipeline: bool(getattr(pipeline, "failure", None)),
                              refuse=_refusal, sight=True)

    @classmethod
    def get_instance(cls) -> "VisionActivator":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def set_instance(cls, inst: "VisionActivator") -> None:
        cls._instance = inst

    @property
    def is_active(self) -> bool:
        return MAIN in self._leases.held

    @property
    def running(self) -> Any:
        """The main display's stream when one runs, else None. Starts nothing."""
        return self._frame_pipeline

    async def stream(self) -> Any:
        """The main display's stream, running and held by the calling task
        until it ends. A task holds it once, so a loop that asks each turn is
        one reader, given the new stream when the old one failed or was
        stopped. Raises, saying why, when it cannot start
        (``leases.SightPaused``: the operator stopped sight)."""
        return (await self._leases.acquire(MAIN)).resource

    async def ensure_vision(self) -> bool:
        """The main display's stream, running and held by the calling task
        until it ends. Idempotent within a task. False (said) when it cannot
        start."""
        try:
            await self.stream()
            return True
        except Exception as exc:  # noqa: BLE001 -- every caller has another capture tier
            logger.error("[VisionActivator] Activation failed: %s", exc)
            return False

    def reading(self) -> None:
        """The calling task is reading the main display's frames (its lease is
        in use). Raises ``leases.LeaseRevokedError`` when the lease was taken
        back -- it stopped reading for too long, or the screens went to sleep
        or memory ran short; a task holding no lease: nothing."""
        self._leases.touch(MAIN)

    async def _start(self, _key: Any) -> Any:
        from backend.vision.realtime.frame_pipeline import FramePipeline

        logger.info("[VisionActivator] On-demand vision activation starting...")
        pipeline = FramePipeline(use_sck=True, window_id=0, motion_detect=True)
        await pipeline.start()
        # Its cadence is the policy's, said by the pipeline itself (vision_loop.capture).
        logger.info("[VisionActivator] FramePipeline: STARTED (SHM)")
        self._frame_pipeline = pipeline
        logger.info("[VisionActivator] Vision pipeline ACTIVE")
        return pipeline

    async def _stop(self, pipeline: Any) -> None:
        if self._frame_pipeline is pipeline:
            self._frame_pipeline = None
        await pipeline.stop()
        logger.info("[VisionActivator] Vision pipeline stopped")

    async def shutdown(self) -> None:
        """Stop the stream now, whoever holds it."""
        await self._leases.stop_all()
