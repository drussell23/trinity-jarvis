"""Tests for frame pipeline with motion detection."""
import asyncio
import time
import pytest
import numpy as np
from backend.vision.realtime.frame_pipeline import (
    MotionDetector,
    FramePipeline,
    FrameData,
)


class TestMotionDetector:
    def test_detects_change(self):
        detector = MotionDetector()
        frame_a = np.zeros((100, 100, 3), dtype=np.uint8)
        frame_b = np.ones((100, 100, 3), dtype=np.uint8) * 255
        assert detector.detect_change(frame_a) is True  # first frame always "changed"
        assert detector.detect_change(frame_b) is True  # drastically different

    def test_ignores_identical(self):
        detector = MotionDetector()
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        detector.detect_change(frame)  # first
        assert detector.detect_change(frame.copy()) is False  # identical

    def test_threshold_configurable(self):
        detector = MotionDetector(threshold=0.0)  # any change triggers
        frame_a = np.zeros((100, 100, 3), dtype=np.uint8)
        frame_b = frame_a.copy()
        frame_b[0, 0] = [1, 1, 1]  # tiny change
        detector.detect_change(frame_a)
        assert detector.detect_change(frame_b) is True

    def test_debounce_suppresses_rapid(self):
        detector = MotionDetector(debounce_ms=200)
        frame_a = np.zeros((100, 100, 3), dtype=np.uint8)
        frame_b = np.ones((100, 100, 3), dtype=np.uint8) * 255
        detector.detect_change(frame_a)
        # Change within debounce window should be suppressed
        assert detector.detect_change(frame_b) is False  # within 200ms


class TestFrameData:
    def test_frame_data_fields(self):
        frame = FrameData(
            data=np.zeros((100, 100, 3), dtype=np.uint8),
            width=100,
            height=100,
            timestamp=time.time(),
            frame_number=1,
        )
        assert frame.width == 100
        assert frame.frame_number == 1


class TestFramePipeline:
    @pytest.mark.asyncio
    async def test_start_stop_lifecycle(self):
        pipeline = FramePipeline(use_sck=False)  # mock capture
        await pipeline.start()
        assert pipeline.is_running
        await pipeline.stop()
        assert not pipeline.is_running

    @pytest.mark.asyncio
    async def test_motion_filter_skips_unchanged(self):
        pipeline = FramePipeline(use_sck=False, motion_detect=True)
        frame = FrameData(
            data=np.zeros((100, 100, 3), dtype=np.uint8),
            width=100, height=100,
            timestamp=time.time(), frame_number=1,
        )
        # First frame passes
        assert pipeline._should_process(frame) is True
        # Identical frame does not pass
        frame2 = FrameData(
            data=np.zeros((100, 100, 3), dtype=np.uint8),
            width=100, height=100,
            timestamp=time.time(), frame_number=2,
        )
        assert pipeline._should_process(frame2) is False
