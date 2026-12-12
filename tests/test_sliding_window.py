# [Ouroboros] Modified by Ouroboros (op=op-01a16e52-) at 2026-10-24 14:33 UTC
# Reason: `backend/vision/sliding_window.py` has no corresponding test module. CREATE `tests/test_sliding_window.py` containing fo

from __future__ import annotations
import pytest
import time
import hashlib
from collections import deque
from unittest.mock import patch, MagicMock

from backend.vision.sliding_window import SlidingWindow


def test_sliding_window_import_smoke() -> None:
    """Test that SlidingWindow can be imported and instantiated."""
    window = SlidingWindow(window_size=10, overlap_threshold=0.8)
    assert window.window_size == 10
    assert window.overlap_threshold == 0.8
    assert len(window.frames) == 0
    assert len(window.frame_hashes) == 0


def test_sliding_window_init_defaults() -> None:
    """Test SlidingWindow initialization with default values."""
    window = SlidingWindow()
    assert window.window_size == 30
    assert window.overlap_threshold == 0.9


def test_add_frame_basic() -> None:
    """Test basic add_frame functionality."""
    window = SlidingWindow(window_size=5)
    
    # Add first frame
    result1 = window.add_frame(b'frame1_data', 1.0)
    assert result1['is_duplicate'] is False
    assert result1['confidence'] == 0.0
    assert result1['window_size'] == 1
    assert 'frame_hash' in result1
    
    # Add second frame (different)
    result2 = window.add_frame(b'frame2_data', 2.0)
    assert result2['is_duplicate'] is False
    assert result2['confidence'] == 0.0
    
    # Add third frame (same as first)
    result3 = window.add_frame(b'frame1_data', 3.0)
    assert result3['is_duplicate'] is True
    assert result3['confidence'] == 1.0
    
    # Test window size limit
    for i in range(3):  # Add 3 more frames to fill the window
        window.add_frame(f'frame{i}_data'.encode(), float(i + 4))
    
    assert len(window.frames) == 5


def test_add_frame_with_dict_data() -> None:
    """Test add_frame with dictionary frame data."""
    window = SlidingWindow()
    
    # Test with base64 string data
    frame_data = {
        'data': 'ZnJhbWUxX2RhdGE=',  # base64 for 'frame1_data'
        'width': 640,
        'height': 480
    }
    
    result = window.add_frame(frame_data, 1.0)
    assert result['is_duplicate'] is False
    assert result['window_size'] == 1
    assert result['confidence'] == 0.0
    assert result['frame_hash'] is not None
    



def test_compute_hash_large_data() -> None:
    """Test that _compute_hash handles large data by sampling."""
    window = SlidingWindow()
    
    # Large data (should be sampled)
    large_data = b'x' * 15000
    hash1 = window._compute_hash(large_data)
    
    # Same data, different object
    large_data2 = b'x' * 15000
    hash2 = window._compute_hash(large_data2)
    
    assert hash1 == hash2
    
    # Different data should have different hash
    different_data = b'y' * 15000
    hash3 = window._compute_hash(different_data)
    assert hash1 != hash3


def test_compute_similarity() -> None:
    """Test _compute_similarity function."""
    window = SlidingWindow()
    
    # Same hashes should have 1.0 similarity
    hash1 = 'a' * 64
    hash2 = 'a' * 64
    similarity = window._compute_similarity(hash1, hash2)
    assert similarity == 1.0
    
    # Different hashes should have < 1.0 similarity
    hash3 = 'b' * 64
    similarity = window._compute_similarity(hash1, hash3)
    assert similarity < 1.0
    
    # Partially matching hashes
    hash4 = 'a' * 32 + 'b' * 32
    similarity = window._compute_similarity(hash1, hash4)
    assert 0.5 <= similarity <= 0.5  # This should be exactly 0.5 since 32/64 = 0.5


def test_get_window_frames() -> None:
    """Test get_window_frames method."""
    window = SlidingWindow()
    
    # Empty window
    frames = window.get_window_frames()
    assert frames == []
    
    # Add some frames
    window.add_frame(b'frame1', 1.0)
    window.add_frame(b'frame2', 2.0)
    
    frames = window.get_window_frames()
    assert len(frames) == 2
    assert frames[0]['data'] == b'frame1'
    assert frames[1]['data'] == b'frame2'


def test_get_stats() -> None:
    """Test get_stats method."""
    window = SlidingWindow()
    
    # Empty stats
    stats = window.get_stats()
    assert stats['total_frames'] == 0
    assert stats['duplicates_found'] == 0
    assert stats['average_process_time'] == 0.0
    assert stats['current_window_size'] == 0
    assert stats['duplicate_rate'] == 0.0
    
    # Add a few frames with duplicates
    window.add_frame(b'frame1', 1.0)
    window.add_frame(b'frame1', 2.0)  # Duplicate
    window.add_frame(b'frame2', 3.0)
    
    stats = window.get_stats()
    assert stats['total_frames'] == 3
    assert stats['duplicates_found'] == 1
    assert stats['current_window_size'] == 3
    assert stats['duplicate_rate'] == 1/3


def test_clear() -> None:
    """Test clear method."""
    window = SlidingWindow()
    
    # Add some frames
    window.add_frame(b'frame1', 1.0)
    window.add_frame(b'frame2', 2.0)
    
    assert len(window.frames) == 2
    
    # Clear the window
    window.clear()
    
    assert len(window.frames) == 0
    assert len(window.frame_hashes) == 0




def test_edge_case_empty_frame_data() -> None:
    """Test behavior with empty frame data."""
    window = SlidingWindow()
    
    result = window.add_frame(b'', 1.0)
    assert result['is_duplicate'] is False
    assert result['confidence'] == 0.0
    assert len(result['frame_hash']) == 64  # SHA256 hash length


def test_edge_case_large_window_size() -> None:
    """Test behavior with large window size."""
    window = SlidingWindow(window_size=1000)
    
    assert window.window_size == 1000
    
    # Add a few frames
    for i in range(5):
        window.add_frame(f'frame{i}'.encode(), float(i))
    
    assert len(window.frames) == 5
