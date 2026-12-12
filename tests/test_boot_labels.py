# [Ouroboros] Modified by Ouroboros (op=op-01a16a66-) at 2026-10-23 20:16 UTC
# Reason: `backend/core/ouroboros/ui/boot_labels.py` has no corresponding test module. CREATE `tests/test_boot_labels.py` containi

import unittest
from unittest.mock import patch

# Import the module under test
from backend.core.ouroboros.ui.boot_labels import (
    ui_label,
    humanize_mark,
    resolve_label,
    reset_label_cache_for_tests,
)


class TestBootLabels(unittest.TestCase):
    def setUp(self):
        # Reset cache before each test
        reset_label_cache_for_tests()

    def tearDown(self):
        # Reset cache after each test
        reset_label_cache_for_tests()



    def test_humanize_mark_basic(self):
        """Test basic humanization of a mark."""
        result = humanize_mark("boot_governed_loop_service")
        self.assertEqual(result, "governed loop service")

    def test_humanize_mark_with_prefix_removal(self):
        """Test that structural prefixes are removed from marks."""
        result = humanize_mark("harness_run_test_phase")
        self.assertEqual(result, "test phase")

    def test_humanize_mark_no_change(self):
        """Test that marks without structural prefixes remain unchanged."""
        result = humanize_mark("test_phase")
        self.assertEqual(result, "test phase")

    def test_humanize_mark_empty_string(self):
        """Test humanization with empty string input."""
        result = humanize_mark("")
        self.assertEqual(result, "")

    def test_humanize_mark_none_input(self):
        """Test humanization with None input."""
        result = humanize_mark(None)
        self.assertEqual(result, "None")

    def test_resolve_label_with_reflection_hit(self):
        """Test that resolve_label finds labels via reflection."""
        # Mock the BattleTestHarness to return a function with __ui_label__
        with patch("backend.core.ouroboros.battle_test.harness.BattleTestHarness") as mock_harness:
            # Create a mock function with __ui_label__
            mock_func = lambda: None
            mock_func.__ui_label__ = "mocked label"
            
            # Set up the mock to return our function when getattr is called
            mock_harness.__dict__["test_mark"] = mock_func
            
            result = resolve_label("test_mark")
            self.assertEqual(result, "mocked label")


    def test_resolve_label_cache_works(self):
        """Test that resolve_label uses caching."""
        # First call should populate cache
        with patch("backend.core.ouroboros.battle_test.harness.BattleTestHarness") as mock_harness:
            mock_func = lambda: None
            mock_func.__ui_label__ = "cached label"
            mock_harness.__dict__["test_mark"] = mock_func
            
            result1 = resolve_label("test_mark")
            
            # Second call should use cached value
            result2 = resolve_label("test_mark")
            
            self.assertEqual(result1, "cached label")
            self.assertEqual(result2, "cached label")


    def test_resolve_label_handles_exception_in_humanize(self):
        """Test that resolve_label handles exceptions in humanize_mark gracefully."""
        # Mock the humanize_mark function to raise an exception
        with patch("backend.core.ouroboros.ui.boot_labels.humanize_mark", side_effect=Exception("test error")):
            result = resolve_label("some_mark")
            self.assertEqual(result, "some_mark")  # Should fall back to str(mark)

    def test_reset_label_cache_for_tests(self):
        """Test that reset_label_cache_for_tests clears the cache."""
        # Populate cache
        with patch("backend.core.ouroboros.battle_test.harness.BattleTestHarness") as mock_harness:
            mock_func = lambda: None
            mock_func.__ui_label__ = "test label"
            mock_harness.__dict__["test_mark"] = mock_func
            
            resolve_label("test_mark")
            
            # Check that cache is populated
            self.assertIn("test_mark", resolve_label.__globals__["_CACHE"])
            
            # Reset cache
            reset_label_cache_for_tests()
            
            # Check that cache is empty
            self.assertNotIn("test_mark", resolve_label.__globals__["_CACHE"])

    def test_import_smoke_test(self):
        """Test that all public functions can be imported."""
        from backend.core.ouroboros.ui.boot_labels import (
            ui_label,
            humanize_mark,
            resolve_label,
            reset_label_cache_for_tests,
        )
        
        # Just check they are callable
        self.assertTrue(callable(ui_label))
        self.assertTrue(callable(humanize_mark))
        self.assertTrue(callable(resolve_label))
        self.assertTrue(callable(reset_label_cache_for_tests))