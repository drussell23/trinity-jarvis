"""Frame-delta gate: is this frame different enough from the one the vision
model last saw to be worth another inference?

Every full screen analysis is a request against the local vision model, which
shares the GPU with the 30B. On a static screen the answer cannot have
changed, so the request is pure lease contention. This gate measures change
cheaply and lets the analyzer skip the model when nothing moved.

Measurement, in one vectorized pass per frame:

* The frame is reduced to a small grayscale *signature* (area-averaged, so
  each cell is the mean of a block of real pixels and single-pixel noise is
  already damped).
* A cell has *changed* when its value moved by more than ``cell_noise``.
* Cells that change in most recent frames -- a playing video, an animated
  icon, a blinking cursor -- are *ambient churn*: a per-cell exponential
  change rate marks them volatile, and they are left out of the score until
  they settle. Without this a video in one corner would re-trigger the model
  every cycle.
* The score is the share of non-volatile cells that changed. It is computed
  twice: against the previous frame (``frame_change``, "is the screen moving
  now") and against the frame last handed to the model (``pending_change``,
  "has enough accumulated since the model looked"). The second is the gate:
  slow change -- typing, a scrolling log -- accumulates until it is worth a
  look, and a static screen never is.

A frame the model failed to describe stays pending, so the next frame would ask
again at once -- a lane that is down would be asked every frame. Each failure
holds the gate back for twice as long as the last, starting at the measured
interval between frames and capped at ``retry_max_s``; a success clears it.

``observe`` is synchronous numpy/Pillow work; callers run it off the event
loop. All tunables are environment-driven (``VISION_DELTA_*``).
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

import numpy as np
from PIL import Image


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class DeltaConfig:
    #: Long side of the signature in cells; the short side follows the frame.
    signature_cells: int
    #: A cell moved by less than this (0..1 of full brightness) is noise.
    cell_noise: float
    #: Share of stable cells that must change before the model looks again.
    change_fraction: float
    #: Frames for a cell's change rate to decay by half.
    volatility_halflife: float
    #: A cell changing in more than this share of recent frames is churn.
    volatile_rate: float
    #: Longest hold after repeated failed analyses, in seconds.
    retry_max_s: float

    @classmethod
    def from_env(cls) -> "DeltaConfig":
        return cls(
            signature_cells=max(8, int(_env_float("VISION_DELTA_SIGNATURE_CELLS", 160))),
            cell_noise=_env_float("VISION_DELTA_CELL_NOISE", 0.04),
            change_fraction=_env_float("VISION_DELTA_CHANGE_FRACTION", 0.004),
            volatility_halflife=max(1.0, _env_float("VISION_DELTA_VOLATILITY_HALFLIFE", 8.0)),
            volatile_rate=_env_float("VISION_DELTA_VOLATILE_RATE", 0.6),
            retry_max_s=max(0.0, _env_float("VISION_DELTA_RETRY_MAX_S", 300.0)),
        )


@dataclass(frozen=True)
class FrameDelta:
    """One frame's measurement. ``pending_change`` is 1.0 until the model has
    seen a frame of this geometry."""

    fingerprint: str
    frame_change: float
    pending_change: float
    threshold: float
    volatile_fraction: float
    _signature: np.ndarray = field(repr=False, compare=False)
    #: Seconds the gate is still holding back after failed analyses.
    held_for_s: float = 0.0

    @property
    def changed(self) -> bool:
        """The screen moved since the previous frame."""
        return self.frame_change >= self.threshold

    @property
    def held(self) -> bool:
        """Recent analyses failed and the retry hold has not elapsed."""
        return self.held_for_s > 0.0

    @property
    def worth_analysis(self) -> bool:
        """Enough changed since the model last looked to ask it again, and
        the gate is not holding back after failures."""
        return self.pending_change >= self.threshold and not self.held


class FrameDeltaGate:
    """Stateful per-stream gate. ``observe`` each frame; ``mark_analyzed``
    the frame whose analysis the model actually produced."""

    def __init__(self, config: Optional[DeltaConfig] = None) -> None:
        self._config = config or DeltaConfig.from_env()
        self._alpha = 1.0 - 0.5 ** (1.0 / self._config.volatility_halflife)
        self._lock = threading.Lock()
        self._previous: Optional[np.ndarray] = None
        self._analyzed: Optional[np.ndarray] = None
        self._volatility: Optional[np.ndarray] = None
        self._last_observed_at: Optional[float] = None
        self._frame_interval_s: Optional[float] = None
        self._failures = 0
        self._hold_until = 0.0
        self._counts = {
            "observed": 0, "worth_analysis": 0, "analyzed": 0,
            "failed": 0, "held": 0,
        }

    @property
    def config(self) -> DeltaConfig:
        return self._config

    def signature(self, frame: Any) -> Optional[np.ndarray]:
        """Area-averaged grayscale signature in [0, 1], or None for a frame
        that is not an image."""
        if isinstance(frame, np.ndarray):
            if frame.ndim not in (2, 3) or frame.size == 0:
                return None
            image = Image.fromarray(np.ascontiguousarray(frame).astype(np.uint8, copy=False))
        elif isinstance(frame, Image.Image):
            image = frame
        else:
            return None
        width, height = image.size
        if width <= 0 or height <= 0:
            return None
        scale = self._config.signature_cells / max(width, height)
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        reduced = image.convert("L").resize(size, Image.BOX)
        return np.asarray(reduced, dtype=np.float32) / 255.0

    def observe(self, frame: Any, now: Optional[float] = None) -> Optional[FrameDelta]:
        """Measure *frame* against the previous frame and the last analyzed
        one. Blocking; run off the event loop. None when *frame* is not an
        image -- the caller has no evidence either way."""
        signature = self.signature(frame)
        if signature is None:
            return None
        now = time.monotonic() if now is None else now
        noise = self._config.cell_noise
        # 16 levels: a fingerprint that survives the noise the score ignores.
        fingerprint = hashlib.sha1(
            np.round(signature * 15).astype(np.uint8).tobytes()
        ).hexdigest()[:20]

        with self._lock:
            previous = self._previous
            if previous is None or previous.shape != signature.shape:
                self._volatility = np.zeros(signature.shape, dtype=np.float32)
                moved = None
            else:
                moved = np.abs(signature - previous) > noise
                self._volatility += self._alpha * (moved - self._volatility)
            stable = self._volatility < self._config.volatile_rate
            stable_cells = int(stable.sum())

            def share(changed: np.ndarray) -> float:
                return float((changed & stable).sum()) / stable_cells if stable_cells else 0.0

            frame_change = share(moved) if moved is not None else 0.0
            analyzed = self._analyzed
            if analyzed is None or analyzed.shape != signature.shape:
                pending = 1.0
            else:
                pending = share(np.abs(signature - analyzed) > noise)

            self._previous = signature
            if self._last_observed_at is not None and now > self._last_observed_at:
                gap = now - self._last_observed_at
                self._frame_interval_s = (
                    gap if self._frame_interval_s is None
                    else self._frame_interval_s + self._alpha * (gap - self._frame_interval_s)
                )
            self._last_observed_at = now
            delta = FrameDelta(
                fingerprint=fingerprint,
                frame_change=frame_change,
                pending_change=pending,
                threshold=self._config.change_fraction,
                volatile_fraction=1.0 - stable_cells / signature.size,
                _signature=signature,
                held_for_s=max(0.0, self._hold_until - now),
            )
            self._counts["observed"] += 1
            if delta.worth_analysis:
                self._counts["worth_analysis"] += 1
            elif delta.held and pending >= delta.threshold:
                self._counts["held"] += 1
        return delta

    def mark_analyzed(self, delta: FrameDelta) -> None:
        """The model produced an analysis of *delta*'s frame: later frames
        are measured against it, and any failure hold is cleared."""
        with self._lock:
            self._analyzed = delta._signature
            self._failures = 0
            self._hold_until = 0.0
            self._counts["analyzed"] += 1

    def mark_failed(self, now: Optional[float] = None) -> float:
        """An analysis was attempted and produced nothing. Hold the gate for
        the measured frame interval, doubled per consecutive failure and
        capped at ``retry_max_s``. Returns the hold in seconds."""
        now = time.monotonic() if now is None else now
        with self._lock:
            self._failures += 1
            base = self._frame_interval_s or 0.0
            hold = min(base * 2 ** (self._failures - 1), self._config.retry_max_s)
            self._hold_until = now + hold
            self._counts["failed"] += 1
        return hold

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            counts = dict(self._counts)
            counts["consecutive_failures"] = self._failures
            counts["frame_interval_s"] = self._frame_interval_s
        counts["culled"] = counts["observed"] - counts["worth_analysis"]
        return counts
