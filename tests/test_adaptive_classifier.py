# [Ouroboros] Modified by Ouroboros (op=op-01a16c17-) at 2026-10-24 04:10 UTC
# Reason: `backend/core/intent/adaptive_classifier.py` has no corresponding test module. CREATE `tests/test_adaptive_classifier.py

import asyncio
import pytest
from unittest.mock import MagicMock, AsyncMock

# Import the module being tested
from backend.core.intent.adaptive_classifier import (
    IntentSignal,
    IntentResult,
    IntentClassifier,
    LexicalClassifier,
    SemanticEmbeddingClassifier,
    ContextAwareClassifier,
    EnsembleStrategy,
    WeightedVotingStrategy,
    ConfidenceThresholdStrategy,
    AdaptiveIntentEngine,
)


class TestIntentSignal:
    def test_intent_signal_creation_valid(self):
        signal = IntentSignal("greeting", 0.85, "lexical")
        assert signal.label == "greeting"
        assert signal.confidence == 0.85
        assert signal.source == "lexical"

    def test_intent_signal_creation_invalid_confidence(self):
        with pytest.raises(ValueError, match="Confidence must be 0-1"):
            IntentSignal("greeting", 1.5, "lexical")


class TestIntentResult:
    def test_intent_result_add_signal(self):
        result = IntentResult("greeting", 0.9)
        signal = IntentSignal("greeting", 0.85, "lexical")
        result.add_signal(signal)
        assert len(result.all_signals) == 1
        assert result.all_signals[0] == signal

    def test_intent_result_get_signals_by_label(self):
        result = IntentResult("greeting", 0.9)
        signal1 = IntentSignal("greeting", 0.85, "lexical")
        signal2 = IntentSignal("goodbye", 0.75, "lexical")
        result.add_signal(signal1)
        result.add_signal(signal2)
        
        greeting_signals = result.get_signals_by_label("greeting")
        assert len(greeting_signals) == 1
        assert greeting_signals[0] == signal1


class TestLexicalClassifier:
    def test_lexical_classifier_init(self):
        patterns = {"greeting": ["hello", "hi"]}
        classifier = LexicalClassifier("test_lexical", patterns)
        assert classifier.name == "test_lexical"
        assert classifier.priority == 50

    def test_lexical_classifier_classify_no_match(self):
        patterns = {"greeting": ["hello", "hi"]}
        classifier = LexicalClassifier("test_lexical", patterns)
        signals = classifier.classify("goodbye world", {})
        assert len(signals) == 0

    def test_lexical_classifier_classify_with_match(self):
        patterns = {"greeting": ["hello", "hi"]}
        classifier = LexicalClassifier("test_lexical", patterns)
        signals = classifier.classify("hello there", {})
        assert len(signals) == 1
        assert signals[0].label == "greeting"
        assert signals[0].source == "test_lexical"

    def test_lexical_classifier_classify_with_case_sensitive(self):
        patterns = {"GREETING": ["HELLO", "HI"]}
        classifier = LexicalClassifier("test_lexical", patterns, case_sensitive=True)
        signals = classifier.classify("hello there", {})
        assert len(signals) == 0

    def test_lexical_classifier_classify_with_word_boundary_false(self):
        patterns = {"greeting": ["hi"]}
        classifier = LexicalClassifier("test_lexical", patterns, word_boundary=False)
        signals = classifier.classify("this is hi there", {})
        assert len(signals) == 1


class TestSemanticEmbeddingClassifier:
    async def test_semantic_classifier_async_capable(self):
        mock_embedding_fn = AsyncMock(return_value=[0.1, 0.2, 0.3])
        intent_embeddings = {"greeting": [[0.1, 0.2, 0.3]]}
        classifier = SemanticEmbeddingClassifier(
            "test_semantic", mock_embedding_fn, intent_embeddings
        )
        assert classifier.async_capable is True


    def test_semantic_classifier_sync_not_implemented(self):
        async def mock_embedding_fn(text):
            return [0.1, 0.2, 0.3]
        
        intent_embeddings = {"greeting": [[0.1, 0.2, 0.3]]}
        classifier = SemanticEmbeddingClassifier(
            "test_semantic", mock_embedding_fn, intent_embeddings
        )
        with pytest.raises(NotImplementedError):
            classifier.classify("hello world", {})


class TestContextAwareClassifier:
    def test_context_aware_classifier_init(self):
        base_classifier = LexicalClassifier("base", {"greeting": ["hello"]})
        boosters = {"context_key": {"greeting": 1.2}}
        classifier = ContextAwareClassifier(
            "test_context", base_classifier, boosters
        )
        assert classifier.name == "test_context"
        assert classifier.priority == 70

    def test_context_aware_classifier_async_capable(self):
        base_classifier = LexicalClassifier("base", {"greeting": ["hello"]})
        boosters = {"context_key": {"greeting": 1.2}}
        classifier = ContextAwareClassifier(
            "test_context", base_classifier, boosters
        )
        assert classifier.async_capable is False  # Lexical classifier is not async

    def test_context_aware_classifier_classify(self):
        base_classifier = LexicalClassifier("base", {"greeting": ["hello"]})
        boosters = {"context_key": {"greeting": 1.2}}
        classifier = ContextAwareClassifier(
            "test_context", base_classifier, boosters
        )
        signals = classifier.classify("hello world", {})
        assert len(signals) == 1

    async def test_context_aware_classifier_classify_async(self):
        # Create a mock async base classifier
        mock_base = MagicMock()
        mock_base.classify_async = AsyncMock(return_value=[IntentSignal("greeting", 0.8, "base")])
        
        boosters = {"context_key": {"greeting": 1.2}}
        classifier = ContextAwareClassifier(
            "test_context", mock_base, boosters
        )
        signals = await classifier.classify_async("hello world", {})
        assert len(signals) == 1


class TestAdaptiveIntentEngine:


    def test_engine_get_classifier(self):
        classifier = LexicalClassifier("test", {"greeting": ["hello"]})
        engine = AdaptiveIntentEngine([classifier])
        retrieved = engine.get_classifier("test")
        assert retrieved is classifier




