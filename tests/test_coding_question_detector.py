"""
Test Suite for the CodingQuestionDetector
==========================================

The SOP enforcer's coding-task detector (backend/core/governance/
coding_question.py), moved out of the retired jarvis_prime_client.

Author: JARVIS AI System
"""

import pytest
import sys
from pathlib import Path

# Add project paths
sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "backend"))


class TestCodingQuestionDetector:
    """Test the CodingQuestionDetector class."""

    @pytest.fixture
    def detector(self):
        from backend.core.governance.coding_question import CodingQuestionDetector
        return CodingQuestionDetector()

    def test_detects_implementation_question(self, detector):
        """Should detect 'implement' keyword with high confidence."""
        prompt = "How do I implement a new API endpoint for voice authentication?"
        is_coding, confidence, metadata = detector.detect(prompt)

        assert is_coding is True
        assert confidence >= 0.5
        assert "implement" in metadata["detected_keywords"]
        assert "api" in metadata["detected_keywords"]

    def test_detects_fix_bug_question(self, detector):
        """Should detect bug fixing questions."""
        prompt = "Can you fix the bug in the voice unlock code?"
        is_coding, confidence, metadata = detector.detect(prompt)

        assert is_coding is True
        assert confidence >= 0.5
        assert "fix" in metadata["detected_keywords"]
        assert "bug" in metadata["detected_keywords"]

    def test_detects_file_reference(self, detector):
        """Should detect file references and extract paths."""
        prompt = "What does the function in backend/core/jarvis_prime_client.py do?"
        is_coding, confidence, metadata = detector.detect(prompt)

        assert is_coding is True
        assert confidence >= 0.7  # File references boost confidence
        assert len(metadata["mentioned_files"]) > 0

    def test_detects_camel_case_symbols(self, detector):
        """Should detect CamelCase symbols."""
        prompt = "Where is the JarvisPrimeClient class defined?"
        is_coding, confidence, metadata = detector.detect(prompt)

        assert is_coding is True
        assert "JarvisPrimeClient" in metadata["mentioned_symbols"]

    def test_detects_snake_case_symbols(self, detector):
        """Should detect snake_case symbols."""
        prompt = "How does the execute_task function work?"
        is_coding, confidence, metadata = detector.detect(prompt)

        assert is_coding is True
        assert "execute_task" in metadata["mentioned_symbols"]

    def test_detects_relevant_repos(self, detector):
        """Should detect which repos are relevant based on keywords."""
        # JARVIS main repo
        prompt = "How does voice unlock work in JARVIS?"
        _, _, metadata = detector.detect(prompt)
        assert "jarvis" in metadata["relevant_repos"]

        # JARVIS Prime
        prompt = "How does the Cloud Run inference routing work in JARVIS Prime?"
        _, _, metadata = detector.detect(prompt)
        assert "jarvis_prime" in metadata["relevant_repos"]

        # Reactor Core
        prompt = "How does the training pipeline work in Reactor Core?"
        _, _, metadata = detector.detect(prompt)
        assert "reactor_core" in metadata["relevant_repos"]

    def test_non_coding_question(self, detector):
        """Should not flag non-coding questions."""
        prompt = "What's the weather like today?"
        is_coding, confidence, metadata = detector.detect(prompt)

        assert is_coding is False
        assert confidence < 0.4

    def test_edge_case_empty_prompt(self, detector):
        """Should handle empty prompts gracefully."""
        is_coding, confidence, metadata = detector.detect("")

        assert is_coding is False
        assert confidence == 0.0

    def test_question_structure_detection(self, detector):
        """Should boost confidence for question structures."""
        prompt = "How can I refactor the authentication module?"
        is_coding, confidence, _ = detector.detect(prompt)

        assert is_coding is True
        assert confidence >= 0.5  # Question structure + refactor keyword


class TestCrossRepoContext:
    """Test cross-repo context enrichment."""

    @pytest.fixture
    def detector(self):
        from backend.core.governance.coding_question import CodingQuestionDetector
        return CodingQuestionDetector()

    def test_multi_repo_detection(self, detector):
        """Should detect when multiple repos are relevant."""
        prompt = """
        I want to understand how JARVIS voice commands trigger
        training runs in Reactor Core through JARVIS Prime orchestration.
        """
        is_coding, confidence, metadata = detector.detect(prompt)

        relevant = metadata["relevant_repos"]
        assert "jarvis" in relevant
        assert "jarvis_prime" in relevant
        assert "reactor_core" in relevant

    def test_jarvis_voice_detection(self, detector):
        """Should detect JARVIS main repo for voice-related queries."""
        prompt = "How does the voice biometric unlock work?"
        is_coding, _, metadata = detector.detect(prompt)

        # Should detect as JARVIS-related based on repo patterns
        assert "jarvis" in metadata["relevant_repos"]
        # The question should be detected as coding-related
        assert is_coding is True


# =============================================================================
# Run Tests
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
