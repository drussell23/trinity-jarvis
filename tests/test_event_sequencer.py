# [Ouroboros] Modified by Ouroboros (op=op-01a169fb-) at 2026-10-23 18:19 UTC
# Reason: `backend/core/ouroboros/event_sequencer.py` has no corresponding test module. CREATE `tests/test_event_sequencer.py` con

from __future__ import annotations
import threading
import pytest
from backend.core.ouroboros.event_sequencer import (
    GlobalEventSequencer,
    get_global_event_sequencer,
    next_seq,
    current_seq,
)

def test_import_smoke():
    """Test that the module can be imported and basic functions are accessible."""
    assert callable(next_seq)
    assert callable(current_seq)
    assert callable(get_global_event_sequencer)


def test_global_event_sequencer_basic():
    """Test basic functionality of GlobalEventSequencer."""
    sequencer = GlobalEventSequencer(start=1)
    
    # Test next() returns sequential numbers
    assert sequencer.next() == 1
    assert sequencer.next() == 2
    assert sequencer.next() == 3
    
    # Test current() returns the last issued number
    assert sequencer.current() == 3
    
    # Test reset functionality
    sequencer.reset(10)
    assert sequencer.next() == 10
    assert sequencer.next() == 11
    assert sequencer.current() == 11


def test_global_event_sequencer_thread_safety():
    """Test that GlobalEventSequencer is thread-safe."""
    sequencer = GlobalEventSequencer(start=1)
    
    results = []
    
    def worker():
        for _ in range(10):
            results.append(sequencer.next())
    
    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    
    # All numbers should be sequential and unique
    assert len(results) == 50
    assert len(set(results)) == 50
    assert sorted(results) == list(range(1, 51))


def test_module_level_functions():
    """Test module-level functions next_seq and current_seq."""
    # Reset to known state
    get_global_event_sequencer().reset(1)
    
    # Test next_seq returns increasing numbers
    assert next_seq() == 1
    assert next_seq() == 2
    
    # Test current_seq returns last issued number
    assert current_seq() == 2


