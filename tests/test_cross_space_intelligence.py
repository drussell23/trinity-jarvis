# [Ouroboros] Modified by Ouroboros (op=op-01a16c90-) at 2026-10-24 06:22 UTC
# Reason: `backend/core/intelligence/cross_space_intelligence.py` has no corresponding test module. CREATE `tests/test_cross_space

import asyncio
import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

# Import the classes we're testing from cross_space_intelligence
from backend.core.intelligence.cross_space_intelligence import (
    RelationshipType,
    CorrelationDimension,
    KeywordSignature,
    ActivitySignature,
    CorrelationScore,
    CrossSpaceRelationship,
    KeywordExtractor,
    SemanticCorrelator,
    ActivityCorrelationEngine,
    MultiSourceSynthesizer,
    RelationshipGraph,
    WorkspaceQueryResolver,
    CrossSpaceIntelligence,
)


class TestKeywordSignature:
    def test_similarity_empty(self):
        """Test similarity with empty signatures."""
        sig1 = KeywordSignature(
            technical_terms=set(),
            error_indicators=set(),
            action_verbs=set(),
            file_references=set(),
            command_names=set(),
            domain_concepts=set()
        )
        
        sig2 = KeywordSignature(
            technical_terms=set(),
            error_indicators=set(),
            action_verbs=set(),
            file_references=set(),
            command_names=set(),
            domain_concepts=set()
        )
        
        assert sig1.similarity(sig2) == 0.0
    
    def test_similarity_with_content(self):
        """Test similarity with actual content."""
        sig1 = KeywordSignature(
            technical_terms={'npm', 'error'},
            error_indicators={'failed', 'error'},
            action_verbs={'install', 'run'},
            file_references={'.js', '.json'},
            command_names={'npm', 'git'},
            domain_concepts={'database', 'server'}
        )
        
        sig2 = KeywordSignature(
            technical_terms={'npm', 'install'},
            error_indicators={'failed'},
            action_verbs={'run', 'build'},
            file_references={'.js', '.py'},
            command_names={'npm', 'docker'},
            domain_concepts={'database', 'api'}
        )
        
        score = sig1.similarity(sig2)
        assert 0.0 <= score <= 1.0
    
    def test_is_empty_true(self):
        """Test is_empty returns True for empty signature."""
        sig = KeywordSignature(
            technical_terms=set(),
            error_indicators=set(),
            action_verbs=set(),
            file_references=set(),
            command_names=set(),
            domain_concepts=set()
        )
        assert sig.is_empty() is True
    
    def test_is_empty_false(self):
        """Test is_empty returns False for non-empty signature."""
        sig = KeywordSignature(
            technical_terms={'npm'},
            error_indicators=set(),
            action_verbs=set(),
            file_references=set(),
            command_names=set(),
            domain_concepts=set()
        )
        assert sig.is_empty() is False


class TestActivitySignature:
    def test_temporal_distance(self):
        """Test temporal distance calculation."""
        time1 = datetime(2023, 1, 1, 10, 0, 0)
        time2 = datetime(2023, 1, 1, 10, 5, 0)
        
        act1 = ActivitySignature(
            space_id=1,
            app_name='terminal',
            timestamp=time1,
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='terminal',
            content_summary='test'
        )
        
        act2 = ActivitySignature(
            space_id=2,
            app_name='browser',
            timestamp=time2,
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='browser',
            content_summary='test'
        )
        
        distance = act1.temporal_distance(act2)
        assert distance == 300.0
    
    def test_is_temporally_close_true(self):
        """Test is_temporally_close returns True for close activities."""
        time1 = datetime(2023, 1, 1, 10, 0, 0)
        time2 = datetime(2023, 1, 1, 10, 2, 0)  # 2 minutes apart
        
        act1 = ActivitySignature(
            space_id=1,
            app_name='terminal',
            timestamp=time1,
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='terminal',
            content_summary='test'
        )
        
        act2 = ActivitySignature(
            space_id=2,
            app_name='browser',
            timestamp=time2,
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='browser',
            content_summary='test'
        )
        
        assert act1.is_temporally_close(act2) is True
    
    def test_is_temporally_close_false(self):
        """Test is_temporally_close returns False for distant activities."""
        time1 = datetime(2023, 1, 1, 10, 0, 0)
        time2 = datetime(2023, 1, 1, 10, 10, 0)  # 10 minutes apart
        
        act1 = ActivitySignature(
            space_id=1,
            app_name='terminal',
            timestamp=time1,
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='terminal',
            content_summary='test'
        )
        
        act2 = ActivitySignature(
            space_id=2,
            app_name='browser',
            timestamp=time2,
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='browser',
            content_summary='test'
        )
        
        assert act1.is_temporally_close(act2) is False


class TestCorrelationScore:
    def test_overall_score(self):
        """Test overall score calculation with sample values."""
        score = CorrelationScore(
            temporal_score=0.8,
            semantic_score=0.6,
            behavioral_score=0.7,
            causal_score=0.5
        )
        
        # Using weights from the class: 0.25, 0.35, 0.20, 0.20
        expected = (0.8 * 0.25) + (0.6 * 0.35) + (0.7 * 0.20) + (0.5 * 0.20)
        actual = score.overall_score
        assert abs(actual - expected) < 0.01
    
    def test_is_significant_true(self):
        """Test is_significant returns True for significant scores."""
        score = CorrelationScore(
            temporal_score=0.8,
            semantic_score=0.6,
            behavioral_score=0.7,
            causal_score=0.5
        )
        
        assert score.is_significant() is True  # default threshold is 0.5
    
    def test_is_significant_false(self):
        """Test is_significant returns False for insignificant scores."""
        score = CorrelationScore(
            temporal_score=0.2,
            semantic_score=0.3,
            behavioral_score=0.1,
            causal_score=0.1
        )
        
        assert score.is_significant() is False  # default threshold is 0.5
    


class TestCrossSpaceRelationship:
    def test_involves_space_true(self):
        """Test involves_space returns True when space is involved."""
        act1 = ActivitySignature(
            space_id=1,
            app_name='terminal',
            timestamp=datetime.now(),
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='terminal',
            content_summary='test'
        )
        
        rel = CrossSpaceRelationship(
            relationship_id='123',
            relationship_type=RelationshipType.DEBUGGING,
            activities=[act1],
            correlation_score=CorrelationScore(0.5, 0.5, 0.5, 0.5),
            first_detected=datetime.now(),
            last_updated=datetime.now(),
            confidence=0.8,
            evidence=[],
            description='test'
        )
        
        assert rel.involves_space(1) is True
    
    def test_involves_space_false(self):
        """Test involves_space returns False when space is not involved."""
        act1 = ActivitySignature(
            space_id=1,
            app_name='terminal',
            timestamp=datetime.now(),
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='terminal',
            content_summary='test'
        )
        
        rel = CrossSpaceRelationship(
            relationship_id='123',
            relationship_type=RelationshipType.DEBUGGING,
            activities=[act1],
            correlation_score=CorrelationScore(0.5, 0.5, 0.5, 0.5),
            first_detected=datetime.now(),
            last_updated=datetime.now(),
            confidence=0.8,
            evidence=[],
            description='test'
        )
        
        assert rel.involves_space(2) is False
    
    def test_involves_app_true(self):
        """Test involves_app returns True when app is involved."""
        act1 = ActivitySignature(
            space_id=1,
            app_name='terminal',
            timestamp=datetime.now(),
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='terminal',
            content_summary='test'
        )
        
        rel = CrossSpaceRelationship(
            relationship_id='123',
            relationship_type=RelationshipType.DEBUGGING,
            activities=[act1],
            correlation_score=CorrelationScore(0.5, 0.5, 0.5, 0.5),
            first_detected=datetime.now(),
            last_updated=datetime.now(),
            confidence=0.8,
            evidence=[],
            description='test'
        )
        
        assert rel.involves_app('terminal') is True
    
    def test_involves_app_false(self):
        """Test involves_app returns False when app is not involved."""
        act1 = ActivitySignature(
            space_id=1,
            app_name='terminal',
            timestamp=datetime.now(),
            keywords=KeywordSignature(
                technical_terms=set(), error_indicators=set(), action_verbs=set(),
                file_references=set(), command_names=set(), domain_concepts=set()
            ),
            activity_type='terminal',
            content_summary='test'
        )
        
        rel = CrossSpaceRelationship(
            relationship_id='123',
            relationship_type=RelationshipType.DEBUGGING,
            activities=[act1],
            correlation_score=CorrelationScore(0.5, 0.5, 0.5, 0.5),
            first_detected=datetime.now(),
            last_updated=datetime.now(),
            confidence=0.8,
            evidence=[],
            description='test'
        )
        
        assert rel.involves_app('browser') is False


class TestKeywordExtractor:
    def test_extract_empty_text(self):
        """Test extract with empty text."""
        extractor = KeywordExtractor()
        signature = extractor.extract('')
        
        assert signature.is_empty() is True
    
    def test_extract_with_content(self):
        """Test extract with actual content."""
        extractor = KeywordExtractor()
        text = 'npm install failed with error in package.json'
        signature = extractor.extract(text)
        
        # Check that we got some keywords extracted
        assert len(signature.error_indicators) > 0 or len(signature.command_names) > 0 or len(signature.file_references) > 0


class TestCrossSpaceIntelligence:
    def test_import_smoke(self):
        """Test that all key classes can be imported."""
        # This test ensures the module imports without error
        assert CrossSpaceIntelligence is not None
        assert KeywordSignature is not None
        assert ActivitySignature is not None
        assert CorrelationScore is not None
        assert CrossSpaceRelationship is not None
        assert KeywordExtractor is not None
        assert SemanticCorrelator is not None
        assert RelationshipGraph is not None
        assert WorkspaceQueryResolver is not None
    
    def test_initialize_cross_space_intelligence(self):
        """Test that we can create an instance of CrossSpaceIntelligence."""
        # This tests the basic instantiation - no complex logic
        cs_intel = CrossSpaceIntelligence()
        assert cs_intel is not None
