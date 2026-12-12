"""Core wake-word primitives."""

from .audio_processor import AudioFrame, AudioProcessor
from .detector import Detection, DetectionState, WakeWordDetector

__all__ = [
    "AudioFrame",
    "AudioProcessor",
    "Detection",
    "DetectionState",
    "WakeWordDetector",
]

