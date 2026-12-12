"""Wake-word detector contract implementation with safe defaults."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Optional

from ..config import get_config

logger = logging.getLogger(__name__)


class DetectionState(str, Enum):
    """Wake-word detector lifecycle state."""

    IDLE = "idle"
    LISTENING = "listening"
    ACTIVATED = "activated"


@dataclass
class Detection:
    """Wake-word detection event payload."""

    wake_word: str
    confidence: float
    timestamp: float
    engine: str = "fallback"
    metadata: Dict[str, Any] = field(default_factory=dict)


class WakeWordDetector:
    """
    Contract-compatible wake-word detector.

    Default behavior is conservative: no spontaneous detections, preventing
    false positives when high-quality detector dependencies are unavailable.
    """

    def __init__(self) -> None:
        self._config = get_config().detection
        self._state = DetectionState.IDLE
        self._detection_cb: Optional[Callable[[Detection], None]] = None
        self._state_cb: Optional[Callable[[DetectionState], None]] = None
        self._stats: Dict[str, Any] = {
            "processed_frames": 0,
            "detections": 0,
            "false_positives": 0,
            "last_detection_at": None,
            "engine": "fallback",
        }
        self._cooldown_until = 0.0

    def set_callbacks(
        self,
        detection_callback: Optional[Callable[[Detection], None]] = None,
        state_callback: Optional[Callable[[DetectionState], None]] = None,
    ) -> None:
        self._detection_cb = detection_callback
        self._state_cb = state_callback
        self._set_state(DetectionState.LISTENING)

    def process_audio(self, _audio_data: Any, _timestamp: Optional[float] = None) -> None:
        """Process an audio frame (conservative no-trigger default)."""
        self._stats["processed_frames"] += 1

    def confirm_activation(self) -> None:
        self._cooldown_until = time.time() + max(1.0, float(self._config.wake_word_timeout))

    def report_false_positive(self) -> None:
        self._stats["false_positives"] += 1

    def get_statistics(self) -> Dict[str, Any]:
        return dict(self._stats)

    def cleanup(self) -> None:
        self._set_state(DetectionState.IDLE)

    def trigger_test_detection(self, wake_word: Optional[str] = None, confidence: float = 0.99) -> bool:
        """
        Deterministic manual trigger for diagnostics/tests.

        Returns False when in cooldown window.
        """
        now = time.time()
        if now < self._cooldown_until:
            return False

        ww = wake_word or (self._config.wake_words[0] if self._config.wake_words else "hey jarvis")
        detection = Detection(
            wake_word=ww,
            confidence=float(confidence),
            timestamp=now,
            engine="fallback",
            metadata={"manual_trigger": True},
        )
        self._stats["detections"] += 1
        self._stats["last_detection_at"] = now
        self._set_state(DetectionState.ACTIVATED)
        if self._detection_cb:
            self._detection_cb(detection)
        return True

    def _set_state(self, state: DetectionState) -> None:
        if self._state == state:
            return
        self._state = state
        if self._state_cb:
            self._state_cb(state)

