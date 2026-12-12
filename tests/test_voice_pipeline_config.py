# [Ouroboros] Modified by Ouroboros (op=op-01a135c6-) at 2026-10-13 15:07 UTC
# Reason: [auto] uncovered_module: test_voice_pipeline_config.py  `backend/voice/voice_pipeline_config.py` has no corresponding te

from __future__ import annotations
import os
from unittest.mock import patch

def test_import_smoke_test():
    """Test that the module can be imported without errors."""
    from backend.voice.voice_pipeline_config import (
        VADConfig,
        WindowingConfig,
        StreamingSafeguardConfig,
        WhisperConfig,
        HybridSTTConfig,
        VoicePipelineConfig,
        get_voice_pipeline_config,
        reload_config,
        get_config
    )
    assert VADConfig is not None
    assert WindowingConfig is not None
    assert StreamingSafeguardConfig is not None
    assert WhisperConfig is not None
    assert HybridSTTConfig is not None
    assert VoicePipelineConfig is not None
    assert get_voice_pipeline_config is not None
    assert reload_config is not None
    assert get_config is not None

def test_default_config_values():
    """Test that default configuration values are set correctly."""
    from backend.voice.voice_pipeline_config import get_voice_pipeline_config
    
    config = get_voice_pipeline_config()
    
    # Test VADConfig defaults
    assert config.vad.enabled is True
    assert config.vad.primary_vad == "webrtc"
    assert config.vad.use_secondary_vad is True
    assert config.vad.secondary_vad == "silero"
    assert config.vad.combination_strategy == "sequential"
    assert config.vad.sample_rate == 16000
    assert config.vad.frame_duration_ms == 30
    assert config.vad.webrtc_aggressiveness == 2
    assert config.vad.silero_threshold == 0.5
    assert config.vad.min_speech_duration_ms == 300
    assert config.vad.max_silence_duration_ms == 300
    assert config.vad.padding_duration_ms == 200
    
    # Test WindowingConfig defaults
    assert config.windowing.enabled is True
    assert config.windowing.max_audio_seconds == 5.0
    assert config.windowing.unlock_window_seconds == 2.0
    assert config.windowing.command_window_seconds == 3.0
    assert config.windowing.sample_rate == 16000
    assert config.windowing.keep_strategy == "last"
    
    # Test StreamingSafeguardConfig defaults
    assert config.safeguard.enabled is True
    assert len(config.safeguard.target_commands) == 8
    assert config.safeguard.match_strategy == "word_boundary"
    assert config.safeguard.fuzzy_threshold == 0.8
    assert config.safeguard.case_sensitive is False
    assert config.safeguard.strip_punctuation is True
    assert config.safeguard.min_transcription_confidence == 0.5
    assert config.safeguard.detection_cooldown == 1.0
    assert config.safeguard.enable_logging is True
    
    # Test WhisperConfig defaults
    assert config.whisper.model_size == "base"
    assert config.whisper.device == "cpu"
    assert config.whisper.compute_type == "int8"
    assert config.whisper.cpu_threads == 4
    assert config.whisper.beam_size == 5
    assert config.whisper.language == "en"
    assert config.whisper.initial_prompt is None
    assert config.whisper.vad_filter is False
    
    # Test HybridSTTConfig defaults
    assert config.hybrid_stt.enabled is True
    assert config.hybrid_stt.primary_engine == "whisper"
    assert config.hybrid_stt.fallback_engine == "whisper"
    assert config.hybrid_stt.routing_strategy == "balanced"
    assert config.hybrid_stt.confidence_threshold == 0.7

def test_config_to_dict_method():
    """Test that the to_dict method works correctly."""
    from backend.voice.voice_pipeline_config import get_voice_pipeline_config
    
    config = get_voice_pipeline_config()
    config_dict = config.to_dict()
    
    assert isinstance(config_dict, dict)
    assert "vad" in config_dict
    assert "windowing" in config_dict
    assert "safeguard" in config_dict
    assert "whisper" in config_dict
    assert "hybrid_stt" in config_dict
    
    # Test that all sub-configs are dictionaries
    assert isinstance(config_dict["vad"], dict)
    assert isinstance(config_dict["windowing"], dict)
    assert isinstance(config_dict["safeguard"], dict)
    assert isinstance(config_dict["whisper"], dict)
    assert isinstance(config_dict["hybrid_stt"], dict)

def test_config_string_representation():
    """Test that the string representation works correctly."""
    from backend.voice.voice_pipeline_config import get_voice_pipeline_config
    
    config = get_voice_pipeline_config()
    str_repr = str(config)
    
    assert isinstance(str_repr, str)
    assert "Voice Pipeline Configuration:" in str_repr
    assert "VAD:" in str_repr
    assert "Windowing:" in str_repr
    assert "Safeguard:" in str_repr
    assert "Whisper:" in str_repr
    assert "Hybrid STT:" in str_repr



