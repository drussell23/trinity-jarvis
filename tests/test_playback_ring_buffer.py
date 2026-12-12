# [Ouroboros] Modified by Ouroboros (op=op-01a127c7-) at 2026-10-10 21:46 UTC
# Reason: `backend/audio/playback_ring_buffer.py` has no corresponding test module. CREATE `tests/test_playback_ring_buffer.py` co

from __future__ import annotations
import numpy as np
import pytest
from backend.audio.playback_ring_buffer import PlaybackRingBuffer

def _chunk(n=512, amp=0.5):
    return (np.sin(np.arange(n) / 5.0) * amp).astype(np.float32)

def test_import_smoke_test():
    """Verify the module can be imported and class is accessible."""
    assert PlaybackRingBuffer is not None

def test_initial_state():
    """Test initial buffer state and properties."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    assert buf.capacity == 1000
    assert buf.available == 0
    assert buf.free_space == 999

def test_write_empty_data():
    """Test writing empty data returns 0."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    result = buf.write(np.array([], dtype=np.float32))
    assert result == 0
    assert buf.available == 0

def test_write_single_chunk():
    """Test writing a single chunk of audio data."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    data = _chunk(512)
    written = buf.write(data)
    assert written == 512
    assert buf.available == 512
    assert buf.free_space == 487

def test_write_multiple_chunks():
    """Test writing multiple chunks sequentially."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    data1 = _chunk(300)
    data2 = _chunk(400)
    
    written1 = buf.write(data1)
    written2 = buf.write(data2)
    
    assert written1 == 300
    assert written2 == 400
    assert buf.available == 700

def test_write_overflow():
    """Test that writing more than capacity results in partial write."""
    buf = PlaybackRingBuffer(capacity_frames=100)
    data = _chunk(200)  # More than capacity
    written = buf.write(data)
    assert written == 99  # Should only write what fits (capacity - 1)
    assert buf.available == 99

def test_read_empty_buffer():
    """Test reading from empty buffer returns zeros."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    out = np.empty(512, dtype=np.float32)
    read = buf.read(out)
    assert read == 0
    assert np.all(out == 0.0)

def test_read_partial_data():
    """Test reading less than available data."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    data = _chunk(512)
    buf.write(data)
    
    out = np.empty(256, dtype=np.float32)
    read = buf.read(out)
    assert read == 256
    assert not np.all(out == 0.0)
    # First 256 samples should match original data
    assert np.array_equal(out, data[:256])

def test_read_full_data():
    """Test reading all available data."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    data = _chunk(512)
    buf.write(data)
    
    out = np.empty(512, dtype=np.float32)
    read = buf.read(out)
    assert read == 512
    assert np.array_equal(out, data)

def test_read_wraparound():
    """Test reading when buffer wraps around."""
    buf = PlaybackRingBuffer(capacity_frames=100)
    # Fill nearly full
    data1 = _chunk(90)
    buf.write(data1)
    
    # Read some data
    out1 = np.empty(40, dtype=np.float32)
    buf.read(out1)
    
    # Write more to cause wraparound
    data2 = _chunk(50)
    buf.write(data2)
    
    # Read remaining
    out2 = np.empty(50, dtype=np.float32)
    read = buf.read(out2)
    assert read == 50

def test_peek_functionality():
    """Test peek functionality without advancing read pointer."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    data = _chunk(256)
    buf.write(data)
    
    # Peek at first 128 samples
    peeked = buf.peek(128)
    assert len(peeked) == 128
    assert np.array_equal(peeked, data[:128])
    
    # Verify original data is still there
    assert buf.available == 256
    
    # Peek at more than available
    peeked_full = buf.peek(512)
    assert len(peeked_full) == 256
    assert np.array_equal(peeked_full, data)

def test_flush_functionality():
    """Test flush discards all buffered audio."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    data = _chunk(512)
    buf.write(data)
    
    discarded = buf.flush()
    assert discarded == 512
    assert buf.available == 0
    assert buf.free_space == 999


def test_edge_case_empty_buffer_peek():
    """Test peek on empty buffer."""
    buf = PlaybackRingBuffer(capacity_frames=1000)
    peeked = buf.peek(100)
    assert len(peeked) == 0
    assert np.array_equal(peeked, np.zeros(0, dtype=np.float32))
