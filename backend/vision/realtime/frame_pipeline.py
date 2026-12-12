"""
Frame pipeline for the Real-Time Vision Action Loop.

Wraps an SCK capture stream with:
- the latest changed frame (``latest_frame``) and its subscribers -- no queue:
  every reader asks for the newest picture, never for a backlog of old ones
- the ring's own word on whether a frame changed, asked BEFORE a pixel is
  copied (``ShmFrameReader.changes_since``): an unchanged frame costs nothing
- dhash-based motion detection (configurable threshold + debounce)
- each stream's cadence from the policy (``vision_loop.capture``)
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

import numpy as np

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Environment-driven defaults (no hardcoding)
# ---------------------------------------------------------------------------
_DEFAULT_MOTION_THRESHOLD = float(os.environ.get("VISION_MOTION_THRESHOLD", "0.05"))
_DEFAULT_DEBOUNCE_MS = int(os.environ.get("VISION_MOTION_DEBOUNCE_MS", "0"))
_DEFAULT_HASH_SIZE = int(os.environ.get("VISION_DHASH_SIZE", "8"))

#: Settings the policy's ``vision_loop.capture`` replaced (the frame queue is
#: gone): still set, they are said once and change nothing.
RETIRED_KNOBS = ("VISION_CAPTURE_FPS", "VISION_WINDOWS_CAPTURE_FPS", "VISION_FRAME_QUEUE_SIZE")
_retired_said = False


def _say_retired() -> None:
    global _retired_said
    if _retired_said:
        return
    _retired_said = True
    still = [name for name in RETIRED_KNOBS if os.environ.get(name)]
    if still:
        logger.warning("[FramePipeline] %s no longer set anything: a stream's cadence is the policy's "
                       "vision_loop.capture", ", ".join(still))


def capture_setting(name: str, stream_class: Optional[str] = None) -> float:
    """The policy's ``vision_loop.capture.<name>`` (``.<stream_class>`` within
    it), a positive number. Raises RuntimeError -- the stream then does not
    start, and says why -- when it is not declared as one."""
    from backend.core import policy_file

    _say_retired()
    value: Any = policy_file.section("vision_loop").get("capture")
    for step in (name, stream_class) if stream_class is not None else (name,):
        value = value.get(step) if isinstance(value, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        where = name if stream_class is None else f"{name}.{stream_class}"
        raise RuntimeError(f"vision_loop.capture.{where} is not a positive number in the policy ({value!r}): "
                           f"the capture stream does not start")
    return float(value)


# ---------------------------------------------------------------------------
# FrameData
# ---------------------------------------------------------------------------

@dataclass
class FrameData:
    """A single captured video frame with metadata."""

    data: np.ndarray          # RGB pixel array, shape (H, W, 3)
    width: int
    height: int
    timestamp: float          # time.time() at capture
    frame_number: int
    scale_factor: float = 1.0


# ---------------------------------------------------------------------------
# dhash helper
# ---------------------------------------------------------------------------

def _dhash(frame: np.ndarray, hash_size: int = _DEFAULT_HASH_SIZE) -> int:
    """
    Compute a perceptual difference hash (dhash) for a frame.

    Pure numpy — no PIL. Uses block-mean downsampling instead of
    PIL LANCZOS resize. 50x faster: ~0.5ms vs ~30ms at 1440x900.

    Divides the frame into (hash_size x hash_size+1) blocks, computes
    the mean luminance of each block, then encodes left/right brightness
    relationships into a 64-bit integer.
    """
    h, w = frame.shape[:2]
    rows, cols = hash_size, hash_size + 1

    # Trim frame to evenly divisible dimensions
    bh = h // rows
    bw = w // cols
    trimmed_h = rows * bh
    trimmed_w = cols * bw

    if len(frame.shape) == 3:
        # Multichannel: use green channel (fastest single-channel approx of luma)
        # Green contributes ~59% of perceived luminance — good enough for dhash
        gray = frame[:trimmed_h, :trimmed_w, 1]
    else:
        gray = frame[:trimmed_h, :trimmed_w]

    # Block-mean: reshape into (rows, bh, cols, bw) then mean over block dims
    # This is pure numpy — vectorized, no Python loops, no PIL
    blocks = gray.reshape(rows, bh, cols, bw).mean(axis=(1, 3))

    # Difference hash: compare adjacent columns
    diff = blocks[:, 1:] > blocks[:, :-1]
    return int.from_bytes(np.packbits(diff.flatten()[:64]).tobytes(), "big")


def _hamming_distance(a: int, b: int) -> int:
    """Count differing bits between two 64-bit integers."""
    return bin(a ^ b).count("1")


def _mean_luminance(frame: np.ndarray) -> float:
    """Return mean luminance in [0, 1] for a frame.

    Uses subsampled mean (every 8th pixel) instead of full-frame mean.
    ~8x faster for 1440x900: ~0.4ms vs ~3ms.
    """
    # Subsample every 8th pixel in both dimensions — 64x fewer pixels
    sampled = frame[::8, ::8]
    return float(np.mean(sampled)) / 255.0


# ---------------------------------------------------------------------------
# MotionDetector
# ---------------------------------------------------------------------------

class MotionDetector:
    """
    Per-stream motion detector using dhash.

    Parameters
    ----------
    threshold : float
        Fraction of hash bits that must differ to consider a frame "changed"
        (Hamming distance / 64).  Range 0.0–1.0; default from env
        VISION_MOTION_THRESHOLD (0.05).
    debounce_ms : int
        Minimum milliseconds between reported motion events.  Frames arriving
        within this window after a change are suppressed.  Default from env
        VISION_MOTION_DEBOUNCE_MS (0: every change is reported).
    hash_size : int
        Side length of the dhash grid (produces hash_size² bits).  Default 8.
    """

    def __init__(
        self,
        threshold: float = _DEFAULT_MOTION_THRESHOLD,
        debounce_ms: int = _DEFAULT_DEBOUNCE_MS,
        hash_size: int = _DEFAULT_HASH_SIZE,
    ) -> None:
        self._threshold = threshold
        self._debounce_s = debounce_ms / 1000.0
        self._hash_size = hash_size
        self._prev_hash: Optional[int] = None
        self._prev_luminance: Optional[float] = None
        self._last_change_ts: float = 0.0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def detect_change(self, frame: np.ndarray) -> bool:
        """
        Return True if the frame represents meaningful motion relative to the
        previous call.

        - First call always returns True (no baseline yet).
        - Subsequent calls return True only when:
          1. The dhash Hamming distance exceeds the threshold, AND
          2. The debounce window has elapsed since the last reported change.
        """
        now = time.monotonic()
        current_hash = _dhash(frame, self._hash_size)
        current_luminance = _mean_luminance(frame)

        # First frame — establish baseline and report as changed
        if self._prev_hash is None:
            self._prev_hash = current_hash
            self._prev_luminance = current_luminance
            self._last_change_ts = now
            return True

        # Debounce: suppress if we just reported a change
        if (now - self._last_change_ts) < self._debounce_s:
            # Still update the baseline so we track the latest frame
            self._prev_hash = current_hash
            self._prev_luminance = current_luminance
            return False

        # --- Primary signal: dhash Hamming distance ---
        distance = _hamming_distance(current_hash, self._prev_hash)
        hash_fraction = distance / (self._hash_size * self._hash_size)

        # --- Secondary signal: mean-luminance delta ---
        # dhash encodes *structure* but is blind to uniform brightness shifts
        # (e.g. all-black vs all-white both hash to 0).  The luminance delta
        # catches that class of change regardless of threshold.
        lum_delta = abs(current_luminance - (self._prev_luminance or 0.0))

        # A frame is "changed" if *either* signal exceeds the threshold
        changed = (hash_fraction > self._threshold) or (lum_delta > self._threshold)

        if changed:
            self._last_change_ts = now

        self._prev_hash = current_hash
        self._prev_luminance = current_luminance
        return changed

    def reset(self) -> None:
        """Clear baseline — next frame will always be reported as changed."""
        self._prev_hash = None
        self._prev_luminance = None
        self._last_change_ts = 0.0


# ---------------------------------------------------------------------------
# FramePipeline
# ---------------------------------------------------------------------------

class FramePipeline:
    """
    Async frame pipeline that bridges an SCK capture stream to downstream
    vision consumers: the latest changed frame, and its subscribers.

    Features
    --------
    - Latest frame only -- a reader asks for what the screen shows now.
    - The ring says whether a frame changed before it is copied; dhash
      motion detection then filters static frames before they are kept.
    - use_sck=False mode — SCK capture is skipped entirely; frames are
      injected directly via _keep_frame() / _deliver() for test environments.

    Parameters
    ----------
    use_sck : bool
        When True, start() launches a capture task via AsyncCaptureStream.
        When False, no capture task is started (test / mock mode).
    motion_detect : bool
        When True, frames identical to the previous one (per dhash) are
        filtered out and never kept.  Default True.
    window_id : int
        SCK window ID to capture (only used when use_sck=True); 0 captures a
        whole display.
    display_id : int
        With window_id 0: the CGDirectDisplayID to capture (0 = the main
        display). Each display streams into its own shared-memory ring, so a
        pipeline on JARVIS's ghost display and one on the user's screen run
        side by side.
    motion_threshold : float
        Forwarded to MotionDetector.  Default from env.
    motion_debounce_ms : int
        Forwarded to MotionDetector.  Default from env.
    """

    def __init__(
        self,
        use_sck: bool = True,
        motion_detect: bool = True,
        window_id: int = 0,
        motion_threshold: float = _DEFAULT_MOTION_THRESHOLD,
        motion_debounce_ms: int = _DEFAULT_DEBOUNCE_MS,
        display_id: int = 0,
        skip_idle_frames: bool = False,
        granted_apps: Iterable[str] = (),
    ) -> None:
        from backend.vision.shm_frame_reader import ring_name
        #: Applications this stream's owner was granted for the stream's
        #: lifetime, beside the policy's allow list (capture_scope.may_be_seen).
        #: Never a protected one; gone when the stream is.
        self._granted_apps = tuple(granted_apps)
        self._use_sck = use_sck
        self._motion_detect = motion_detect
        self._window_id = window_id
        self._display_id = int(display_id)
        #: The native stream writes only frames whose picture changed (its
        #: heartbeat still moves): for a reader to whom an unchanged frame is
        #: nothing new. Off by default -- a reader that needs every delivery keeps it.
        self._skip_idle_frames = bool(skip_idle_frames)
        self._ring = ring_name(self._display_id, window_id)
        #: Why the stream ended, when it could not run (a targeted stream never
        #: falls back to capturing the main display).
        self.failure: Optional[str] = None
        #: The failure is one never answered by starting the stream again (the
        #: user stopped the capture, or it is not authorised).
        self.failure_terminal = False
        #: The SHM stream's liveness (stream_liveness), while it runs.
        self.liveness: Any = None
        #: What the stream may see (capture_scope): the scope it started
        #: under, and the keeper that keeps it true while it runs (made with
        #: the native stream; none where there is no native stream).
        self._scope: Any = frozenset()
        self.scope_keeper: Any = None
        self._native_stream: Any = None
        self._start_error = ""
        self._start_state = ""

        self._motion_detector = MotionDetector(
            threshold=motion_threshold,
            debounce_ms=motion_debounce_ms,
        )

        self._capture_task: Optional[asyncio.Task] = None
        #: The capture extension, current (``capture_extension``), once ensured.
        self._extension: Any = None
        self._running: bool = False
        self._frame_counter: int = 0
        #: The one thread a frame is copied out of the ring and gated on (_off_loop).
        self._frame_worker: Any = None
        self._latest_frame: Optional[FrameData] = None
        self._frame_subscribers: list = []
        #: The last ring commit whose word on "changed" was taken (changes_since).
        self._ring_seen = 0
        #: Subscribers whose failure was said (each is said once, then at debug).
        self._failed_subscribers: set = set()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @staticmethod
    def native_capture_available() -> bool:
        """Does this host have a capture backend the pipeline runs on without
        a macOS display stack? Windows: the desktop agent, which renders the
        current virtual desktop with PrintWindow (backend/vision/windows_desktop).
        Every other backend here (SCK, its SHM bridge, `screencapture`) is
        macOS's; without one the pipeline ran in mock mode and produced no
        frames on Windows."""
        return sys.platform == "win32"

    async def start(self) -> None:
        """Start the pipeline.  Idempotent — safe to call multiple times."""
        if self._running:
            return

        self._running = True
        self._motion_detector.reset()

        if self._use_sck:
            self._capture_task = asyncio.get_event_loop().create_task(
                self._run_capture(),
                name="frame_pipeline.sck_capture",
            )
            logger.info(
                "FramePipeline started — capture task launched (%s, window %d)",
                "windows_desktop" if self.native_capture_available() else "SCK",
                self._window_id,
            )
        else:
            logger.info("FramePipeline started — mock mode (no SCK capture)")
        # Hive Step 2: perception state transition (the per-frame hot path
        # emits COALESCED below — this is the semantic start line). Fail-soft.
        try:
            from backend.api.hive_emitter import hive_emit
            hive_emit(actor_id="vision.frame_pipeline", subsystem="perception",
                      intent="stream_state",
                      summary=("frame capture started "
                               + ("(SCK)" if self._use_sck else "(mock)")),
                      severity="info", trace_id="vision")
        except Exception:  # noqa: BLE001
            pass

    async def stop(self) -> None:
        """Stop the pipeline and cancel the capture task if running."""
        if not self._running:
            return

        self._running = False

        # Signal SCK background thread to stop (if SHM mode was used)
        if hasattr(self, "_sck_thread_stop"):
            self._sck_thread_stop.set()

        if self._capture_task is not None and not self._capture_task.done():
            self._capture_task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._capture_task), timeout=2.0
                )
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            self._capture_task = None

        logger.info("FramePipeline stopped")

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def targeted(self) -> bool:
        """A stream of a particular display or window (not the main display)."""
        return bool(self._display_id or self._window_id)

    @property
    def latest_frame(self) -> Optional["FrameData"]:
        """The most recent kept frame (a picture that changed)."""
        return self._latest_frame

    def subscribe(self, callback) -> None:
        """Register a callback to receive every kept frame (one that passed
        the change gates -- never an unchanged one).

        Callback signature: callback(frame: np.ndarray, frame_number: int, timestamp: float)
        Async callbacks (coroutines) are awaited; sync callbacks are called directly.
        Used by VisionIntelligenceHub to feed frames to intelligence modules.
        """
        self._frame_subscribers.append(callback)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ring_changed(self, reader: Any) -> bool:
        """Whether a frame committed since the last one asked about changed
        the picture -- the ring's word, no pixel copied. A ring that cannot
        say, one that lapped (a frame since is gone, so what it changed is
        not known), and a stream with no picture yet all count as changed."""
        asked = getattr(reader, "changes_since", None)
        got = asked(self._ring_seen) if asked is not None else None
        if got is None:
            return True
        self._ring_seen = int(got.counter)
        return self._latest_frame is None or bool(got.lapped) or any(c.changed for c in got.changes)

    def _take_frame(self, reader: Any) -> "tuple[Optional[FrameData], bool]":
        """The newest frame in the ring, copied out (RGB: the reader converts
        as it copies) only when the ring says the picture changed, and
        whether it passes the motion gate. Blocking: run on the frame worker
        (:meth:`_off_loop`), never on the loop."""
        if not self._ring_changed(reader):
            return None, False
        frame_arr, _counter = reader.read_latest(rgb=True)
        if frame_arr is None:
            return None, False
        self._frame_counter += 1
        frame = FrameData(data=frame_arr, width=reader.width, height=reader.height, timestamp=time.time(),
                          frame_number=self._frame_counter, scale_factor=1.0)
        return frame, self._should_process(frame)

    async def _off_loop(self, fn: Callable[..., Any], *args: Any) -> Any:
        """*fn* on this pipeline's ONE frame worker thread (frames are taken
        in order, one at a time). A stop while it runs still waits for it to
        finish -- the ring it reads is closed right after, and a read must
        never outlive its reader -- then the stop goes on."""
        import concurrent.futures

        if self._frame_worker is None:
            self._frame_worker = concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="frame-gate")
        pending = asyncio.get_running_loop().run_in_executor(self._frame_worker, fn, *args)
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            await asyncio.wait({pending})
            raise

    def _stop_frame_worker(self) -> None:
        worker, self._frame_worker = self._frame_worker, None
        if worker is not None:
            worker.shutdown(wait=False)

    def _should_process(self, frame: FrameData) -> bool:
        """
        Gate: return True if the frame should be enqueued.

        When motion_detect is disabled, every frame passes.
        """
        if not self._motion_detect:
            return True
        return self._motion_detector.detect_change(frame.data)

    def _keep_frame(self, frame: FrameData) -> None:
        """*frame* is the latest picture."""
        self._latest_frame = frame
        # Hive Step 2: per-frame emit, COALESCED — the hot path folds into ONE
        # envelope per debounce window ("×N in Wms"), and the adaptive window
        # widens under sustained capture. Cross-thread safe (SCK SHM capture
        # runs on a daemon thread; the emitter marshals). Fail-soft.
        try:
            from backend.api.hive_emitter import hive_emit
            hive_emit(actor_id="vision.frame_pipeline", subsystem="perception",
                      intent="frames", coalesce=True,
                      summary=f"frame #{frame.frame_number} changed → kept",
                      severity="info", trace_id="vision",
                      detail={"frame": frame.frame_number})
        except Exception:  # noqa: BLE001
            pass

    async def _deliver(self, frame: FrameData) -> None:
        """*frame* kept, and handed to every subscriber (async ones awaited).
        A subscriber that fails is said -- once each, then at debug -- and
        never stops the others or the stream."""
        self._keep_frame(frame)
        for sub in list(self._frame_subscribers):
            try:
                if asyncio.iscoroutinefunction(sub):
                    await sub(frame.data, frame.frame_number, frame.timestamp)
                else:
                    sub(frame.data, frame.frame_number, frame.timestamp)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- one subscriber never ends the stream
                self._say_subscriber_failed(sub, exc)

    def _say_subscriber_failed(self, sub: Any, exc: BaseException) -> None:
        name = getattr(sub, "__qualname__", None) or repr(sub)
        if name in self._failed_subscribers:
            logger.debug("[FramePipeline] frame subscriber %s failed again: %s", name, exc)
            return
        self._failed_subscribers.add(name)
        logger.warning("[FramePipeline] frame subscriber %s failed (said once): %s: %s",
                       name, type(exc).__name__, exc)

    # ------------------------------------------------------------------
    # Capture backend selection — Capability Gate (zero dead time)
    # ------------------------------------------------------------------
    #
    # SCK (ScreenCaptureKit) requires a pumped CFRunLoop for its GCD
    # completion handlers. The asyncio event loop does NOT pump a
    # CFRunLoop, so SCK will hang indefinitely when started from
    # asyncio.to_thread() in the supervisor process.
    #
    # CoreGraphics (CGWindowListCreateImage via fast_capture) is
    # synchronous — no GCD callbacks, no run loop needed. Works
    # reliably from any thread in any process context.
    #
    # Capability Gate: detect the execution environment and choose the
    # correct backend IMMEDIATELY. Never attempt a known-doomed path.
    #
    # VISION_CAPTURE_BACKEND env var:
    #   "auto" (default) — SHM bridge (SCK thread → SHM → asyncio poll) in asyncio,
    #                       falls back to CoreGraphics subprocess if SHM fails
    #   "shm"            — force SHM bridge (SCK in thread, poll from asyncio)
    #   "coregraphics"   — force CG subprocess (always safe, ~3fps)
    #   "sck"            — force SCK direct (only for dedicated CFRunLoop thread)

    async def _sck_capture_loop(self) -> None:
        """Capability-gated capture backend selection. Zero dead time."""
        backend = os.environ.get("VISION_CAPTURE_BACKEND", "auto").lower()

        if backend == "windows_desktop" or (backend == "auto" and sys.platform == "win32"):
            await self._windows_desktop_capture_loop()
            return

        if self.targeted and backend not in ("auto", "shm"):
            # The other backends capture the MAIN display whatever was asked
            # (`screencapture -m`; a window-only SCK stream): a stream of
            # JARVIS's own display would have been the user's screen.
            raise RuntimeError(f"the {backend!r} capture backend cannot capture display {self._display_id} / "
                               f"window {self._window_id}: only the SCK shared-memory bridge can")

        if backend == "sck":
            # Explicit SCK override — caller asserts CFRunLoop is available
            logger.info("[FramePipeline] Backend forced to SCK via VISION_CAPTURE_BACKEND")
            await self._sck_stream_loop()
            return

        if backend == "coregraphics":
            # Explicit CG override
            logger.info(
                "[FramePipeline] Backend forced to CoreGraphics via VISION_CAPTURE_BACKEND "
                "(vision_capture_mode=coregraphics)"
            )
            await self._coregraphics_capture_loop()
            return

        if backend == "shm":
            # Explicit SHM override
            logger.info("[FramePipeline] Backend forced to SHM via VISION_CAPTURE_BACKEND")
            await self._shm_capture_loop()
            return

        # --- Auto mode: SHM bridge is the primary path ---
        # SCK runs in a dedicated thread with its own CFRunLoop pump.
        # Frames land in SHM ring buffer. Python polls SHM from asyncio.
        # This completely bypasses the "asyncio can't pump CFRunLoop" problem.
        # Falls back to CoreGraphics subprocess ONLY if SHM fails to start.
        logger.info(
            "[FramePipeline] Auto mode — attempting SHM bridge "
            "(SCK thread → SHM → asyncio poll)"
        )
        try:
            await self._shm_capture_loop()
        except Exception as exc:
            if self.targeted or self.failure_terminal:
                # (A capture the user stopped, or one not authorised, is not
                # resumed by another backend either.)
                # No capture of the main display stands in for the display or
                # window asked for: the stream fails, and says why.
                logger.error("[FramePipeline] the stream of display %s / window %s failed: %s",
                             self._display_id, self._window_id, exc)
                self.failure = str(exc)
                raise
            logger.warning(
                "[FramePipeline] SHM bridge failed (%s), falling back to "
                "CoreGraphics subprocess",
                exc,
            )
            await self._coregraphics_capture_loop()

    async def _run_capture(self) -> None:
        """The pipeline's own capture task. Its outcome is said through
        :attr:`failure` (what every reader of this pipeline asks); nothing
        awaits the task, so an error raised out of it would only go
        unretrieved (live 2026-11-27: "Unhandled task exception ... the
        capture stream did not start"). Cancellation propagates."""
        try:
            await self._sck_capture_loop()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- said through self.failure
            if not self.failure:
                self.failure = str(exc)
            logger.debug("[FramePipeline] the capture task ended: %s", exc)

    async def _sck_stream_loop(self) -> None:
        """SCK streaming loop — only called when CFRunLoop is available."""
        try:
            from backend.native_extensions.macos_sck_stream import (
                AsyncCaptureStream,
                StreamingConfig,
            )
        except ImportError as exc:
            logger.info("[FramePipeline] SCK extension not available: %s", exc)
            return

        config = StreamingConfig(
            target_fps=max(1, round(capture_setting("sck_direct_fps"))),
            max_buffer_size=max(1, round(capture_setting("buffer_frames"))),
            drop_frames_on_overflow=True,
        )

        stream = AsyncCaptureStream(self._window_id, config)

        try:
            started = await stream.start()
            if not started:
                logger.error("[FramePipeline] SCK stream start returned False")
                return

            logger.info(
                "[FramePipeline] SCK capture running (vision_capture_mode=sck, window=%d)",
                self._window_id,
            )

            while self._running:
                raw = await stream.get_frame(timeout_ms=50)
                if raw is None:
                    await asyncio.sleep(0)
                    continue

                self._frame_counter += 1
                frame = FrameData(
                    data=raw.get("data", np.empty((0,), dtype=np.uint8)),
                    width=raw.get("width", 0),
                    height=raw.get("height", 0),
                    timestamp=raw.get("timestamp", time.time()),
                    frame_number=self._frame_counter,
                    scale_factor=raw.get("scale_factor", 1.0),
                )

                if self._should_process(frame):
                    await self._deliver(frame)

        except asyncio.CancelledError:
            logger.debug("SCK capture loop cancelled")
            raise
        except Exception as exc:
            logger.exception("SCK capture loop error: %s", exc)
        finally:
            try:
                await stream.stop()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # SHM Bridge: SCK thread → SHM ring buffer → asyncio poll
    # ------------------------------------------------------------------
    # This is the 60fps path. SCK runs in a dedicated daemon thread with
    # its own CFRunLoop pump. The delegate writes frames to a 5-slot SHM
    # ring buffer (its one layout: shm_frame_bridge.h). Python reads it from
    # asyncio through the native reader: one whole frame per read (seqlock),
    # copied as RGB in the same pass.
    #
    # Architecture:
    #   [SCK thread] → didOutputSampleBuffer → ShmFrameWriter → this stream's ring
    #   [asyncio]    → ShmFrameReader.read_latest(rgb=True) → RGB copy → FrameData
    #
    # Why this works in asyncio:
    #   - SCK's GCD callbacks fire on the SCK thread's CFRunLoop (not asyncio)
    #   - SHM is a shared memory segment — no GCD, no RunLoop, no GIL needed
    #   - Python's mmap.mmap with ACCESS_WRITE gives coherent reads
    #   - numpy.frombuffer is zero-copy — no memcpy, no allocation

    def _stream_class(self) -> str:
        """What this stream's cadence is learned under: a window, the main
        display, or another display (a ghost or external one)."""
        if self._window_id:
            return "window"
        if not self._display_id:
            return "display:main"
        try:
            import Quartz
            if int(self._display_id) == int(Quartz.CGMainDisplayID()):
                return "display:main"
        except Exception:  # noqa: BLE001 -- unknown: not the main display by evidence
            pass
        return "display:other"

    @staticmethod
    def _subscribe_suspensions(liveness: Any) -> Callable[[], None]:
        """Tell *liveness* when the screens sleep or wake, the Space changes or
        the displays change (desktop_watch's events): the gap across one is not
        the stream's cadence. Returns the unsubscribe."""
        try:
            from backend.core import desktop_watch
        except Exception:  # noqa: BLE001 -- no watcher here: nothing to be told
            return lambda: None
        kinds = {desktop_watch.SCREENS_SLEPT, desktop_watch.SCREENS_WOKE, desktop_watch.SPACE_CHANGED,
                 desktop_watch.DISPLAYS_CHANGED}

        def told(event: Any) -> None:
            if getattr(event, "kind", None) in kinds:
                liveness.suspend()

        return desktop_watch.get_desktop_watch().subscribe(told)

    def _native_config(self, target_fps: int, buffer_frames: int) -> Any:
        """The native stream's config: this pipeline's ring, display and cadence."""
        config = self._extension.StreamConfig()
        config.target_fps = target_fps
        config.max_buffer_size = buffer_frames
        config.output_format = "raw"
        config.use_gpu_acceleration = True
        config.drop_frames_on_overflow = True
        config.display_id = self._display_id
        config.shm_name = self._ring.decode()
        config.skip_idle_frames = self._skip_idle_frames
        return config

    def _keep_scope(self) -> None:
        """Start keeping the native stream's capture scope true while it runs:
        an app that starts, quits or becomes off limits changes what the
        stream may see (capture_scope). The keeper was made with the stream,
        by the thread that owns it; none where there is no native stream."""
        if self.scope_keeper is not None:
            self.scope_keeper.start()

    async def _end_native_stream(self) -> None:
        """Stop keeping the stream's scope, then tell its thread to stop it."""
        keeper, self.scope_keeper = self.scope_keeper, None
        if keeper is not None:
            await keeper.stop()
        if hasattr(self, "_sck_thread_stop"):
            self._sck_thread_stop.set()

    def _scoped_stream(self, target_fps: int, buffer_frames: int) -> Any:
        """This pipeline's native stream made with its capture scope, not yet
        started, and that scope. What it may see: only the running apps that
        are named (or granted to this pipeline) and not protected
        (capture_scope). Not decided, no stream starts. Blocking."""
        from backend.vision import capture_scope

        return capture_scope.scoped_stream(self._extension, self._window_id,
                                           self._native_config(target_fps, buffer_frames), self._granted_apps)

    def _start_sck_background_thread(self, target_fps: int, buffer_frames: int) -> bool:
        """Start SCK capture in a dedicated daemon thread, at most
        *target_fps* frames a second (the policy's, read by the caller).

        Returns True if the thread started successfully and SCK is writing
        to SHM. The thread runs until self._running becomes False.
        """
        import threading

        ready_event = threading.Event()
        self._sck_thread_stop = threading.Event()

        def _sck_thread():
            try:
                fast_capture_stream = self._extension          # loaded current (capture_extension)
                from backend.vision import capture_scope
                stream, self._scope = self._scoped_stream(target_fps, buffer_frames)
                if not stream.start():
                    # Said at once, with the stream's own reason and state (a
                    # refused permission is not a failure to retry).
                    states = {int(v): k for k, v in fast_capture_stream.ring_layout()["states"].items()}
                    self._start_state = states.get(int(stream.stream_state()), "stopped_error")
                    self._start_error = stream.last_error() or "the capture stream did not start"
                    logger.error("[FramePipeline] SCK thread: the stream did not start (window=%d, display=%s): "
                                 "%s [%s]", self._window_id, self._display_id or "main", self._start_error,
                                 self._start_state)
                    ready_event.set()
                    return
                self._native_stream = stream
                # Made with the stream it keeps (started on the loop that reads it).
                self.scope_keeper = capture_scope.ScopeKeeper(stream, self._scope, self._granted_apps)

                logger.info(
                    "[FramePipeline] SCK thread running — target %dfps, "
                    "window=%d, SHM writes active",
                    target_fps, self._window_id,
                )
                ready_event.set()

                # Keep the thread (and the stream it owns) until told to stop:
                # SCK delivers into the ring from its own queue.
                self._sck_thread_stop.wait()

                self._native_stream = None
                stream.stop()
                logger.info("[FramePipeline] SCK thread stopped")

            except Exception as exc:
                # Said at once, with what went wrong -- the starter is waiting
                # on ready_event, and must not wait out its bound for nothing.
                logger.error("[FramePipeline] SCK thread error: %s", exc)
                self._start_error = f"the capture stream could not be set up: {type(exc).__name__}: {exc}"
                ready_event.set()

        t = threading.Thread(target=_sck_thread, daemon=True, name="fp-sck-shm")
        t.start()

        # The thread says when the stream started, or why it did not.
        started_within = float(os.environ.get("VISION_SHM_START_S", "5"))
        if not ready_event.wait(timeout=started_within):
            self._start_error = f"the capture stream did not start within {started_within:g}s"
            logger.warning("[FramePipeline] %s", self._start_error)
            self._sck_thread_stop.set()
            return False
        return self._native_stream is not None

    async def _shm_capture_loop(self) -> None:
        """SHM bridge capture loop: the stream's ring, read when its writer wakes it.

        1. Build the capture extension from this tree's sources
        2. Start SCK in a background thread (it creates the ring, or says why not)
        3. Wait on the ring's wake fd: one wake per burst of commits, per
           change of the stream's state, and per answered liveness probe
        4. On each wake: take it, read the stream's state (a stop ends the
           loop with its reason), then drain the new frames
        """
        from backend.vision.shm_frame_reader import ShmFrameReader

        # The extension, current, through its one loader (built when its
        # sources changed, loaded only then; a build newer than the one this
        # process loaded is said as needing a restart -- terminal: no retry
        # of the stream can help).
        from backend.vision import capture_extension
        try:
            self._extension = await capture_extension.ensure_loaded()
        except capture_extension.Unavailable as exc:
            self.failure_terminal = exc.terminal
            raise RuntimeError(exc.reason) from None

        # (A ring a crashed session left is reclaimed by the writer itself:
        # it creates its ring exclusively, and a ring whose writer is dead is
        # unlinked and made anew -- shm_frame_bridge.h.)

        # Phase 1: Start SCK background thread.
        # _start_sck_background_thread() blocks for up to 5s on a threading.Event
        # wait. Run it in a thread executor so it doesn't freeze the event loop
        # (which would starve SSE consumer, voice intake, and other async tasks).
        # Its cadence: the policy's, per kind of stream (read here, before
        # anything is started; not declared, the stream does not start).
        target_fps = max(1, round(capture_setting("fps", self._stream_class())))
        buffer_frames = max(1, round(capture_setting("buffer_frames")))
        started = await asyncio.to_thread(self._start_sck_background_thread, target_fps, buffer_frames)
        if not started:
            from backend.vision import stream_liveness
            self.failure_terminal = self._start_state in stream_liveness.TERMINAL
            raise RuntimeError(self._start_error or "the capture stream did not start")

        # Phase 2: the ring exists once the stream has started (its writer
        # creates it before start returns, or the start fails with why). Open
        # it, and WAIT on its wake: the writer wakes this loop once per burst
        # of commits, and its end of file is the stream ending -- no polling.
        reader = ShmFrameReader(self._ring)
        if not reader.open():
            self._sck_thread_stop.set()
            raise RuntimeError(f"the shared-memory ring {self._ring.decode()} (display "
                               f"{self._display_id or 'main'}) cannot be read: {reader.last_error}")
        wake_fd = reader.wake_fd()
        if wake_fd is None:
            reader.close()
            self._sck_thread_stop.set()
            raise RuntimeError(f"the shared-memory ring {self._ring.decode()}: {reader.last_error}")
        loop = asyncio.get_running_loop()
        woken = asyncio.Event()
        loop.add_reader(wake_fd, woken.set)
        first_frame_s = float(os.environ.get("VISION_SHM_FIRST_FRAME_S", "5"))

        # Its liveness: learned from its deliveries, asked when it is quiet,
        # and told when the screens sleep or wake or the Space changes (a gap
        # across those is not its cadence).
        from backend.vision import stream_liveness
        native = self

        def _running() -> bool:
            stream = native._native_stream
            return bool(stream is not None and stream.is_active())

        self.liveness = stream_liveness.StreamLiveness(reader, self._stream_class(), is_running=_running)
        stream_liveness.register(self._ring, self.liveness)
        # This loop takes the ring's wake; every other reader in this process
        # that waits on its commits is told from here (ring_commits).
        from backend.vision import ring_commits
        ring_commits.opened(self._ring)
        ended_why = "the capture stream stopped"
        unsubscribe = self._subscribe_suspensions(self.liveness)
        self._keep_scope()

        logger.info(
            "[FramePipeline] SHM capture running "
            "(vision_capture_mode=shm, window=%d, woken by the writer, skip_idle=%s, frame=%dx%dx%d)",
            self._window_id, self._skip_idle_frames, reader.width, reader.height, reader.channels,
        )

        try:
            first = True
            while self._running:
                if first:
                    try:
                        await asyncio.wait_for(woken.wait(), timeout=first_frame_s)
                    except asyncio.TimeoutError:
                        raise RuntimeError(f"no frame reached the shared-memory ring {self._ring.decode()} "
                                           f"(display {self._display_id or 'main'}) within {first_frame_s:g}s")
                    first = False
                else:
                    await woken.wait()
                woken.clear()
                alive = reader.ack()                 # taken BEFORE the ring is read
                ring_commits.woke(self._ring)
                self.liveness.observe()
                said = self.liveness.assess()
                if said.terminal or said.state in ("stopped_error", "stopped"):
                    if not self._running:
                        break                        # its own stop: not a failure
                    self.failure = said.reason
                    self.failure_terminal = said.terminal
                    ended_why = said.reason
                    logger.warning("[FramePipeline] %s: %s", self._ring.decode(), said.reason)
                    break
                while self._running:
                    # The ring's word on "changed", the frame's copy out of
                    # it and its motion gate (dhash, mean luminance) run off
                    # the loop: under memory pressure each touched a whole
                    # frame for 0.5-2.3 s ON the loop (live 2026-11-30, 9 of
                    # 23 stall dumps). An unchanged frame is never copied.
                    frame, keep = await self._off_loop(self._take_frame, reader)
                    if frame is None:
                        break
                    if keep:
                        # Kept, and handed to its subscribers (intelligence hub, etc.)
                        await self._deliver(frame)
                if not alive:
                    self.failure = f"the capture stream of {self._ring.decode()} ended"
                    ended_why = self.failure
                    logger.info("[FramePipeline] %s", self.failure)
                    break

        except asyncio.CancelledError:
            logger.debug("SHM capture loop cancelled")
            raise
        except Exception as exc:
            logger.exception("SHM capture loop error: %s", exc)
        finally:
            loop.remove_reader(wake_fd)
            self._stop_frame_worker()
            ring_commits.ended(self._ring, ended_why)
            unsubscribe()
            stream_liveness.unregister(self._ring, self.liveness)
            self.liveness.save()
            reader.close()
            await self._end_native_stream()

    async def _windows_desktop_capture_loop(self) -> None:
        """Frames of the CURRENT Windows virtual desktop, from the desktop agent.

        The agent composites the desktop's windows with PrintWindow in its own
        process (no desktop switch, works in an RDP session); this loop asks
        for one composite per interval (the policy's
        ``vision_loop.capture.windows_desktop_fps``), scaled to ``VISION_WINDOWS_CAPTURE_MAX_DIM`` (default 1920, 0 =
        native), decodes it off the loop, and enqueues it like any frame.
        An agent that is not running is started (agent.ensure_agent); one
        that goes away mid-run is started again on the next frame.
        """
        from backend.vision.windows_desktop.agent import ensure_agent
        from backend.vision.windows_desktop.provider import WindowsDesktopProvider

        fps = capture_setting("windows_desktop_fps")
        interval = 1.0 / fps
        max_dim = int(os.environ.get("VISION_WINDOWS_CAPTURE_MAX_DIM", "1920") or 0) or None
        agent_lost = ("agent_not_running", "agent_unreachable")

        if not await ensure_agent():
            logger.warning(
                "[FramePipeline] Windows desktop agent unavailable -- no frames "
                "(backend/vision/windows_desktop/agent.py)"
            )
            return
        provider = WindowsDesktopProvider()
        logger.info(
            "[FramePipeline] Windows desktop capture running at %.2ffps (max_dim=%s)",
            fps, max_dim or "native",
        )
        try:
            while self._running:
                started = time.monotonic()
                try:
                    spaces = await provider.enumerate_all_spaces_async(include_display_info=False)
                    current = next((sp for sp in spaces if sp.get("is_current")), None)
                    if not spaces and not await ensure_agent():
                        logger.debug("[FramePipeline] desktop agent gone and not restartable")
                    elif current is not None:
                        result = await provider.capture_space_async(current["space_id"], max_dim=max_dim)
                        if result.ok:
                            img_array = await asyncio.to_thread(result.to_array)
                            self._frame_counter += 1
                            frame = FrameData(
                                data=img_array,
                                width=img_array.shape[1],
                                height=img_array.shape[0],
                                timestamp=time.time(),
                                frame_number=self._frame_counter,
                                scale_factor=1.0,
                            )
                            if self._should_process(frame):
                                await self._deliver(frame)
                        elif result.error in agent_lost:
                            await ensure_agent()
                        else:
                            logger.debug("[FramePipeline] desktop capture: %s %s",
                                         result.error, result.detail)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 -- one bad frame never ends capture
                    logger.debug("[FramePipeline] desktop capture error: %s", exc)
                await asyncio.sleep(max(0.0, interval - (time.monotonic() - started)))
        except asyncio.CancelledError:
            logger.debug("Windows desktop capture loop cancelled")
            raise

    async def _coregraphics_capture_loop(self) -> None:
        """Subprocess-based screen capture via macOS screencapture command.

        Native capture APIs (both SCK and CoreGraphics C++ extensions) hang
        when called from thread pool threads in the asyncio process — they
        need framework initialization that thread pool threads lack.

        The screencapture command is a SEPARATE PROCESS with its own framework
        context. It is the structurally correct capture method for an asyncio
        host. Not a fallback — the primary reliable path.

        Captures at ~2-3 FPS (subprocess overhead). Sufficient for VisionCortex
        continuous awareness and the agentic vision loop.
        """
        import tempfile as _tf
        from PIL import Image as _Image

        target_fps = capture_setting("coregraphics_fps")
        interval = 1.0 / target_fps
        tmp_path = os.path.join(_tf.gettempdir(), f"jarvis_capture_{os.getpid()}.png")

        logger.info(
            "[FramePipeline] Subprocess capture running at %gfps "
            "(vision_capture_mode=subprocess)",
            target_fps,
        )

        try:
            while self._running:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        "screencapture", "-x", "-m", "-C", tmp_path,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    await asyncio.wait_for(proc.wait(), timeout=5.0)

                    if proc.returncode == 0:
                        try:
                            img = _Image.open(tmp_path)
                            img_rgb = img.convert("RGB")
                            img_array = np.array(img_rgb)

                            self._frame_counter += 1
                            frame = FrameData(
                                data=img_array,
                                width=img_array.shape[1],
                                height=img_array.shape[0],
                                timestamp=time.time(),
                                frame_number=self._frame_counter,
                                scale_factor=2.0,
                            )

                            if self._should_process(frame):
                                await self._deliver(frame)
                        except Exception as exc:
                            logger.debug("[FramePipeline] Frame read error: %s", exc)

                except asyncio.TimeoutError:
                    logger.debug("[FramePipeline] screencapture timed out (5s)")
                except Exception as exc:
                    logger.debug("[FramePipeline] Capture error: %s", exc)

                await asyncio.sleep(interval)

        except asyncio.CancelledError:
            logger.debug("Subprocess capture loop cancelled")
            raise
        except Exception as exc:
            logger.exception("Subprocess capture loop error: %s", exc)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
