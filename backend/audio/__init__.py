"""
JARVIS Audio Infrastructure
=============================

Layered audio subsystem for real-time voice conversation.

Layers:
    -1: FullDuplexDevice    — Single sounddevice.Stream for synchronized I/O
     0: AudioBus + AEC      — Central routing singleton, echo cancellation
     1: (TTS engines)       — Streaming TTS via Piper, routed through AudioBus
     2: (StreamingSTT)      — Incremental transcription via faster-whisper
     3: TurnDetector        — Adaptive silence-based turn detection
     4: BargeInController   — Interrupt TTS when user speaks
     5: ConversationPipeline — Full conversation orchestrator
     6: ModeDispatcher      — Route between command/conversation/biometric

Usage:
    from backend.audio import get_audio_bus, AudioBus

    bus = get_audio_bus()
    await bus.start()
"""

from importlib import import_module
from typing import Any

#: Each public name and the submodule that defines it. Names load on first
#: use (PEP 562), so importing one submodule, such as the audio daemon's
#: client, never loads the whole voice stack: ``sounddevice`` alone loads
#: PortAudio, which on Linux runs ``ldconfig`` and ``gcc`` to find it.
_EXPORTS = {
    "AudioBus": "audio_bus",
    "AudioSink": "audio_bus",
    "LocalSpeakerSink": "audio_bus",
    "WebSocketSink": "audio_bus",
    "get_audio_bus": "audio_bus",
    "get_audio_bus_safe": "audio_bus",
    "DeviceConfig": "full_duplex_device",
    "FullDuplexDevice": "full_duplex_device",
    "PlaybackRingBuffer": "playback_ring_buffer",
    "TurnDetector": "turn_detector",
    "BargeInController": "barge_in_controller",
    "ConversationPipeline": "conversation_pipeline",
    "ConversationSession": "conversation_pipeline",
    "ConversationTurn": "conversation_pipeline",
    "ModeDispatcher": "mode_dispatcher",
    "VoiceMode": "mode_dispatcher",
    "PipelineHandle": "audio_pipeline_bootstrap",
    "wire_conversation_pipeline": "audio_pipeline_bootstrap",
}

#: Names exported under another name than their module gives them.
_RENAMED = {
    "bootstrap_start_audio_bus": ("audio_pipeline_bootstrap", "start_audio_bus"),
    "bootstrap_shutdown": ("audio_pipeline_bootstrap", "shutdown"),
}


def __getattr__(name: str) -> Any:
    """Load *name* from its submodule the first time it is asked for, and
    keep it here so the next use is a plain attribute."""
    if name in _EXPORTS:
        module, attr = _EXPORTS[name], name
    elif name in _RENAMED:
        module, attr = _RENAMED[name]
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{module}"), attr)
    globals()[name] = value
    return value


__all__ = [
    "AudioBus",
    "AudioSink",
    "BargeInController",
    "ConversationPipeline",
    "ConversationSession",
    "ConversationTurn",
    "DeviceConfig",
    "FullDuplexDevice",
    "LocalSpeakerSink",
    "ModeDispatcher",
    "PlaybackRingBuffer",
    "TurnDetector",
    "VoiceMode",
    "WebSocketSink",
    "get_audio_bus",
    "get_audio_bus_safe",
    "PipelineHandle",
    "bootstrap_shutdown",
    "bootstrap_start_audio_bus",
    "wire_conversation_pipeline",
]
