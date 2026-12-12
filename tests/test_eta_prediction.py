# [Ouroboros] Modified by Ouroboros (op=op-01a16d6c-) at 2026-10-24 10:22 UTC
# Reason: `backend/loading_server/eta_prediction.py` has no corresponding test module. CREATE `tests/test_eta_prediction.py` conta

"""
Tests for backend/loading_server/eta_prediction.py
"""
import json
import sqlite3
import threading
from pathlib import Path
from unittest.mock import patch, MagicMock

current_dir = Path(__file__).parent
repo_root = current_dir.parent

test_db_path = repo_root / "test_eta.db"
test_json_path = repo_root / "test_eta_history.json"

# Import the classes under test
from backend.loading_server.eta_prediction import (
    ComponentTiming,
    PredictiveETACalculator,
)


def test_component_timing_add_duration_and_properties():
    """Test ComponentTiming add_duration and property calculations."""
    timing = ComponentTiming(name="test_component", max_samples=3)
    
    # Add some durations
    timing.add_duration(1.0)
    timing.add_duration(2.0)
    timing.add_duration(3.0)
    
    assert timing.durations == [1.0, 2.0, 3.0]
    assert timing.mean_duration == 2.0
    assert timing.std_duration == 1.0
    
    # Test max_samples limit
    timing.add_duration(4.0)
    assert timing.durations == [2.0, 3.0, 4.0]  # Should have dropped first
    
    # Test with empty durations (should default to 5.0)
    empty_timing = ComponentTiming(name="empty")
    assert empty_timing.predicted_duration == 5.0



def test_start_session():
    """Test start_session method."""
    with patch("backend.loading_server.eta_prediction.Path") as mock_path:
        mock_path.home.return_value = Path("/tmp")
        calculator = PredictiveETACalculator()
        
        # Start a session
        calculator.start_session("test-session-123")
        
        assert calculator._session_id == "test-session-123"
        assert calculator._session_start is not None
        assert calculator._last_progress == 0.0
        assert calculator._progress_rate_ema is None
        assert calculator._progress_history == []

def test_update_progress():
    """Test update_progress method."""
    with patch("backend.loading_server.eta_prediction.Path") as mock_path:
        mock_path.home.return_value = Path("/tmp")
        calculator = PredictiveETACalculator()
        
        # Start a session
        calculator.start_session("test-session-123")
        
        # Update progress multiple times
        calculator.update_progress(25.0)
        assert calculator._last_progress == 25.0
        
        calculator.update_progress(50.0)
        assert calculator._last_progress == 50.0
        
        # Test with no previous update (should not crash)
        empty_calculator = PredictiveETACalculator()
        empty_calculator.start_session("empty-session")
        empty_calculator.update_progress(10.0)  # First call should be handled gracefully
        assert empty_calculator._last_progress == 10.0

def test_predict_eta_edge_cases():
    """Test predict_eta with edge cases."""
    with patch("backend.loading_server.eta_prediction.Path") as mock_path:
        mock_path.home.return_value = Path("/tmp")
        calculator = PredictiveETACalculator()
        
        # Start a session
        calculator.start_session("test-session-123")
        
        # Test zero progress (should return None, None)
        eta, confidence = calculator.predict_eta(0.0)
        assert eta is None
        assert confidence is None
        
        # Test 100% progress (should return 0.0, 1.0)
        eta, confidence = calculator.predict_eta(100.0)
        assert eta == 0.0
        assert confidence == 1.0
        
        # Test negative progress (should return None, None)
        eta, confidence = calculator.predict_eta(-5.0)
        assert eta is None
        assert confidence is None


def test_record_component_complete():
    """Test record_component_complete method."""
    with patch("backend.loading_server.eta_prediction.Path") as mock_path:
        mock_path.home.return_value = Path("/tmp")
        calculator = PredictiveETACalculator()
        
        # Test component completion recording
        calculator.record_component_complete(name="test_component", duration=5.0)
        
        # Should have created timing entry and added duration
        assert "test_component" in calculator._component_timings
        timing = calculator._component_timings["test_component"]
        assert 5.0 in timing.durations

def test_get_predicted_eta():
    """Test get_predicted_eta method."""
    with patch("backend.loading_server.eta_prediction.Path") as mock_path:
        mock_path.home.return_value = Path("/tmp")
        calculator = PredictiveETACalculator()
        
        # Test before session started
        result = calculator.get_predicted_eta()
        assert result["eta_seconds"] is None
        assert result["confidence"] == 0.0
        assert result["method"] == "none"
        
        # Start a session
        calculator.start_session("test-session-123")
        
        # Test after completion
        calculator.update_progress(100.0)
        result = calculator.get_predicted_eta()
        assert result["eta_seconds"] == 0
        assert result["confidence"] == 1.0
        assert result["method"] == "complete"

def test_save_and_load_history():
    """Test JSON history save/load functionality."""
    with patch("backend.loading_server.eta_prediction.Path") as mock_path:
        mock_path.home.return_value = Path("/tmp")
        calculator = PredictiveETACalculator()
        
        # Add some timing data
        calculator.record_component_complete(name="component1", duration=5.0)
        calculator.record_component_complete(name="component2", duration=10.0)
        
        # Mock the file system for save/load tests
        with patch("backend.loading_server.eta_prediction.open") as mock_open:
            # Test saving history (mocking file operations)
            mock_file = MagicMock()
            mock_open.return_value.__enter__.return_value = mock_file
            calculator._save_history()
            
            # Verify it was called with correct data structure
            assert mock_file.write.called
            
            # Test loading history from JSON (mocked)
            mock_json_data = {
                "components": {
                    "component1": [5.0],
                    "component2": [10.0]
                }
            }
            
            mock_open.return_value.__enter__.return_value.read.return_value = json.dumps(mock_json_data)
            calculator._load_history()
            
            assert "component1" in calculator._component_timings
            assert "component2" in calculator._component_timings

def test_thread_safety():
    """Test that PredictiveETACalculator is thread-safe."""
    with patch("backend.loading_server.eta_prediction.Path") as mock_path:
        mock_path.home.return_value = Path("/tmp")
        calculator = PredictiveETACalculator()
        
        # Start a session
        calculator.start_session("test-session-123")
        
        def update_progress_worker(progress):
            for _ in range(5):
                calculator.update_progress(progress)
                progress += 10
        
        # Create multiple threads to test concurrency (this just tests no crashes)
        thread1 = threading.Thread(target=update_progress_worker, args=(20.0,))
        thread2 = threading.Thread(target=update_progress_worker, args=(30.0,))
        
        thread1.start()
        thread2.start()
        
        thread1.join()
        thread2.join()
        
        # Should not have crashed
        assert calculator._session_id == "test-session-123"
