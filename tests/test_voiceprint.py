# [Ouroboros] Modified by Ouroboros (op=op-01a127ab-) at 2026-10-10 21:16 UTC
# Reason: `backend/voice_unlock/core/voiceprint.py` has no corresponding test module. CREATE `tests/test_voiceprint.py` containing

import pytest
from backend.voice_unlock.core.voiceprint import VoiceFeatures, Voiceprint


class TestVoiceFeatures:
    def test_to_dict(self):
        features = VoiceFeatures(
            pitch=1.0,
            jitter=2.0,
            shimmer=3.0,
            hnr=4.0,
            formants=[1, 2, 3],
            mfcc=[4, 5, 6],
            spectral_centroid=7.0
        )
        result = features.to_dict()
        expected = {
            "pitch": 1.0,
            "jitter": 2.0,
            "shimmer": 3.0,
            "hnr": 4.0,
            "formants": [1, 2, 3],
            "mfcc": [4, 5, 6],
            "spectral_centroid": 7.0
        }
        assert result == expected

    def test_from_dict(self):
        data = {
            "pitch": 1.0,
            "jitter": 2.0,
            "shimmer": 3.0,
            "hnr": 4.0,
            "formants": [1, 2, 3],
            "mfcc": [4, 5, 6],
            "spectral_centroid": 7.0
        }
        features = VoiceFeatures.from_dict(data)
        assert features.pitch == 1.0
        assert features.jitter == 2.0
        assert features.shimmer == 3.0
        assert features.hnr == 4.0
        assert features.formants == [1, 2, 3]
        assert features.mfcc == [4, 5, 6]
        assert features.spectral_centroid == 7.0

    def test_from_dict_defaults(self):
        data = {}
        features = VoiceFeatures.from_dict(data)
        assert features.pitch == 0.0
        assert features.jitter == 0.0
        assert features.shimmer == 0.0
        assert features.hnr == 0.0
        assert features.formants == []
        assert features.mfcc == []
        assert features.spectral_centroid == 0.0


class TestVoiceprint:
    def test_to_dict(self):
        features = VoiceFeatures(
            pitch=1.0,
            jitter=2.0,
            shimmer=3.0,
            hnr=4.0,
            formants=[1, 2, 3],
            mfcc=[4, 5, 6],
            spectral_centroid=7.0
        )
        voiceprint = Voiceprint(
            speaker_id="speaker1",
            speaker_name="John Doe",
            embedding=[0.1, 0.2, 0.3],
            features=features,
            sample_count=5,
            confidence=0.9,
            is_primary_user=True,
            metadata={"source": "mic1"}
        )
        result = voiceprint.to_dict()
        expected = {
            "speaker_id": "speaker1",
            "speaker_name": "John Doe",
            "embedding": [0.1, 0.2, 0.3],
            "features": {
                "pitch": 1.0,
                "jitter": 2.0,
                "shimmer": 3.0,
                "hnr": 4.0,
                "formants": [1, 2, 3],
                "mfcc": [4, 5, 6],
                "spectral_centroid": 7.0
            },
            "created_at": voiceprint.created_at,
            "updated_at": voiceprint.updated_at,
            "sample_count": 5,
            "confidence": 0.9,
            "is_primary_user": True,
            "metadata": {"source": "mic1"}
        }
        assert result == expected

    def test_from_dict(self):
        data = {
            "speaker_id": "speaker1",
            "speaker_name": "John Doe",
            "embedding": [0.1, 0.2, 0.3],
            "features": {
                "pitch": 1.0,
                "jitter": 2.0,
                "shimmer": 3.0,
                "hnr": 4.0,
                "formants": [1, 2, 3],
                "mfcc": [4, 5, 6],
                "spectral_centroid": 7.0
            },
            "created_at": 1234567890.0,
            "updated_at": 1234567891.0,
            "sample_count": 5,
            "confidence": 0.9,
            "is_primary_user": True,
            "metadata": {"source": "mic1"}
        }
        voiceprint = Voiceprint.from_dict(data)
        assert voiceprint.speaker_id == "speaker1"
        assert voiceprint.speaker_name == "John Doe"
        assert voiceprint.embedding == [0.1, 0.2, 0.3]
        assert voiceprint.features.pitch == 1.0
        assert voiceprint.features.jitter == 2.0
        assert voiceprint.features.shimmer == 3.0
        assert voiceprint.features.hnr == 4.0
        assert voiceprint.features.formants == [1, 2, 3]
        assert voiceprint.features.mfcc == [4, 5, 6]
        assert voiceprint.features.spectral_centroid == 7.0
        assert voiceprint.created_at == 1234567890.0
        assert voiceprint.updated_at == 1234567891.0
        assert voiceprint.sample_count == 5
        assert voiceprint.confidence == 0.9
        assert voiceprint.is_primary_user is True
        assert voiceprint.metadata == {"source": "mic1"}

    def test_from_dict_defaults(self):
        data = {}
        voiceprint = Voiceprint.from_dict(data)
        assert voiceprint.speaker_id == ""
        assert voiceprint.speaker_name == "Unknown"
        assert voiceprint.embedding == []
        assert voiceprint.features is None
        assert voiceprint.sample_count == 1
        assert voiceprint.confidence == 1.0
        assert voiceprint.is_primary_user is False
        assert voiceprint.metadata == {}

    def test_similarity(self):
        voiceprint = Voiceprint(
            speaker_id="speaker1",
            speaker_name="John Doe",
            embedding=[1.0, 0.0, 0.0]
        )
        other_embedding = [1.0, 0.0, 0.0]
        similarity = voiceprint.similarity(other_embedding)
        assert similarity == 1.0

    def test_similarity_different_vectors(self):
        voiceprint = Voiceprint(
            speaker_id="speaker1",
            speaker_name="John Doe",
            embedding=[1.0, 0.0, 0.0]
        )
        other_embedding = [0.0, 1.0, 0.0]
        similarity = voiceprint.similarity(other_embedding)
        assert similarity == 0.0

    def test_similarity_zero_vectors(self):
        voiceprint = Voiceprint(
            speaker_id="speaker1",
            speaker_name="John Doe",
            embedding=[0.0, 0.0, 0.0]
        )
        other_embedding = [1.0, 0.0, 0.0]
        similarity = voiceprint.similarity(other_embedding)
        assert similarity == 0.0

    def test_similarity_empty_embeddings(self):
        voiceprint = Voiceprint(
            speaker_id="speaker1",
            speaker_name="John Doe",
            embedding=[]
        )
        other_embedding = []
        similarity = voiceprint.similarity(other_embedding)
        assert similarity == 0.0

    def test_similarity_none_embeddings(self):
        voiceprint = Voiceprint(
            speaker_id="speaker1",
            speaker_name="John Doe",
            embedding=None
        )
        other_embedding = [1.0, 0.0, 0.0]
        similarity = voiceprint.similarity(other_embedding)
        assert similarity == 0.0