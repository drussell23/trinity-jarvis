"""Tests for the frame pipeline and its change notice."""
import asyncio
import time
import pytest
import numpy as np
from backend.vision.realtime.frame_pipeline import (
    FramePipeline,
    FrameData,
)


def _frame(data: np.ndarray, number: int = 1) -> FrameData:
    return FrameData(data=data, width=data.shape[1], height=data.shape[0], timestamp=time.time(),
                     frame_number=number)


class TestChangeNotice:
    """The pipeline's gate where the source cannot say what changed: the whole frame, judged
    against the last one kept (change_notice). The dHash gate it replaced missed small changes."""

    def test_the_first_frame_is_new_throughout(self):
        pipeline = FramePipeline(use_sck=False)
        frame = _frame(np.zeros((100, 100, 3), dtype=np.uint8))
        assert pipeline._should_process(frame) is True and frame.regions == ((0, 0, 100, 100),)

    def test_one_changed_pixel_is_a_change(self):
        pipeline = FramePipeline(use_sck=False)
        before = np.zeros((100, 100, 3), dtype=np.uint8)
        after = before.copy()
        after[50, 50] = [3, 3, 3]                       # one character's worth is far more than this
        pipeline._should_process(_frame(before))
        assert pipeline._should_process(_frame(after, 2)) is True

    def test_the_sources_noise_is_not_a_change(self):
        pipeline = FramePipeline(use_sck=False)
        before = np.full((100, 100, 3), 100, dtype=np.uint8)
        noisy = before.copy()
        noisy[::3, ::7] += 2                            # scattered pixels off by 2 levels
        pipeline._should_process(_frame(before))
        frame = _frame(noisy, 2)
        assert pipeline._should_process(frame) is False and frame.regions == ()

    def test_with_motion_detect_off_every_frame_is_kept_changed_throughout(self):
        pipeline = FramePipeline(use_sck=False, motion_detect=False)
        same = np.zeros((10, 20, 3), dtype=np.uint8)
        pipeline._should_process(_frame(same))
        frame = _frame(same, 2)
        assert pipeline._should_process(frame) is True and frame.regions == ((0, 0, 20, 10),)


    @pytest.mark.asyncio
    async def test_a_restarted_pipeline_judges_its_first_frame_as_new(self):
        pipeline = FramePipeline(use_sck=False)
        same = np.zeros((10, 20, 3), dtype=np.uint8)
        pipeline._should_process(_frame(same))
        assert pipeline._should_process(_frame(same.copy(), 2)) is False
        await pipeline.start()
        assert pipeline._should_process(_frame(same.copy(), 3)) is True
        await pipeline.stop()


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
