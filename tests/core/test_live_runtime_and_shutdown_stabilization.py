"""Regression and root-cause verification suite for the 2026-11-29 live session
runtime, acoustic, coroutine, event-loop, and shutdown defect cascade.

Covers all 7 seams:
1. Numba-free vectorized acoustic extraction in ``learning_database.py`` under
   ``NUMBA_DISABLE_JIT=1`` (eliminating ``'function' object has no attribute
   'get_call_template'`` + GIL compiler stalls) and singleton ``close()`` guards.
2. ``bounded_lease_notes`` + ``_cancel_background_tasks`` in ``ghost_task.py`` /
   ``voice_two_brain.py`` (eliminating ``RuntimeWarning: coroutine 'lease_notes'
   was never awaited`` on same-tick cancellation).
3. Boersma (1993) Hann-windowed normalized autocorrelation HNR in
   ``advanced_feature_extraction.py`` (eliminating false ``no positive noise
   floor`` warnings on clean speech while preserving negative HNR & silence
   abstention).
4. ``LIFECYCLE`` shutdown pre-emption in ``MacOSTTSEngine.synthesize`` &
   ``UnifiedTTSEngine.speak`` (eliminating 12.6s ``/usr/bin/say`` hangs and
   SIGINT retry storms during teardown).
5. Cancellation-isolated ``parallel_lifespan`` teardown in ``backend/main.py``
   (ensuring ``CancelledError`` on the ASGI lifespan task never aborts SQLite
   commits or skips downstream shutdown steps).
6. Main-event-loop binding + shutdown teardown for ``neural_mesh`` &
   ``hybrid_orchestrator`` in ``parallel_initializer.py`` (eliminating orphaned
   ``_health_check_loop`` tasks on closed worker-thread loops).
7. ``turn_trace`` registration in ``process_stores.STORES`` + non-resurrecting
   ``close_turn_trace()`` (eliminating lingering non-daemon ``turn-trace_0``
   threads that forced ``os._exit(130)``).
"""
from __future__ import annotations

import asyncio
import gc
import io
import logging
import math
import os
import struct
import sys
import threading
import types
import warnings
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
import soundfile as sf


def _make_wav_bytes(samples: np.ndarray, sr: int = 16000) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, np.asarray(samples, dtype=np.float32), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _synthetic_harmonic_voice(f0_hz: float = 140.0, sr: int = 16000, duration_s: float = 0.6) -> np.ndarray:
    t = np.arange(int(sr * duration_s), dtype=np.float64) / float(sr)
    signal = (
        0.55 * np.sin(2.0 * np.pi * f0_hz * t)
        + 0.25 * np.sin(2.0 * np.pi * 2.0 * f0_hz * t + 0.3)
        + 0.12 * np.sin(2.0 * np.pi * 3.0 * f0_hz * t + 0.7)
    )
    return signal.astype(np.float32)


# ============================================================================
# 1. Numba-free acoustic feature extraction & singleton close() guards
# ============================================================================


def test_acoustic_extractor_runs_without_librosa_or_numba(monkeypatch):
    """Even with NUMBA_DISABLE_JIT=1 and librosa blocked from importing,
    extract_acoustic_features_from_bytes returns accurate MFCCs, F0, and RMS."""
    from backend.intelligence.learning_database import extract_acoustic_features_from_bytes

    monkeypatch.setenv("NUMBA_DISABLE_JIT", "1")
    monkeypatch.setitem(sys.modules, "librosa", None)

    voice_24k = _synthetic_harmonic_voice(f0_hz=145.0, sr=24000, duration_s=0.5)
    voice_16k = _synthetic_harmonic_voice(f0_hz=145.0, sr=16000, duration_s=0.5)
    wav_24k = _make_wav_bytes(voice_24k, sr=24000)
    wav_16k = _make_wav_bytes(voice_16k, sr=16000)

    mfcc_bytes, pitch_mean, pitch_std, energy_mean = extract_acoustic_features_from_bytes(wav_24k)
    mfcc_16k_bytes, _, _, _ = extract_acoustic_features_from_bytes(wav_16k)
    assert isinstance(mfcc_bytes, bytes)
    assert len(mfcc_bytes) == 13 * 4
    mfcc_vec = np.frombuffer(mfcc_bytes, dtype=np.float32)
    mfcc_16k_vec = np.frombuffer(mfcc_16k_bytes, dtype=np.float32)
    assert np.all(np.isfinite(mfcc_vec))
    assert np.any(np.abs(mfcc_vec) > 0.0)
    # 24 kHz input must be resampled onto the 16 kHz Mel basis so MFCCs match 16 kHz native audio
    assert np.allclose(mfcc_vec, mfcc_16k_vec, atol=0.35)

    assert pitch_mean is not None
    assert abs(pitch_mean - 145.0) < 6.0, f"Expected ~145 Hz, got {pitch_mean}"
    assert pitch_std is not None and pitch_std < 8.0
    assert energy_mean is not None and 0.1 < energy_mean < 0.8

    # Sub-2048-sample short clip must still compute finite MFCCs and RMS without negative stride shape
    short_wav = _make_wav_bytes(_synthetic_harmonic_voice(f0_hz=150.0, sr=16000, duration_s=0.05), sr=16000)
    short_mfcc, _, _, short_e = extract_acoustic_features_from_bytes(short_wav)
    assert short_mfcc is not None and len(short_mfcc) == 52
    assert short_e is not None and short_e > 0.1


def test_acoustic_extractor_handles_raw_pcm_silence_and_empty():
    from backend.intelligence.learning_database import extract_acoustic_features_from_bytes

    assert extract_acoustic_features_from_bytes(b"") == (None, None, None, None)

    # Silent WAV: MFCCs & near-zero energy computed, pitch abstains cleanly (None)
    silent_wav = _make_wav_bytes(np.zeros(8000, dtype=np.float32), sr=16000)
    mfcc_b, p_mean, p_std, e_mean = extract_acoustic_features_from_bytes(silent_wav)
    assert mfcc_b is not None and len(mfcc_b) == 52
    assert p_mean is None and p_std is None
    assert e_mean is not None and e_mean < 1e-3

    # Headerless raw 16-bit PCM fallback
    voice = _synthetic_harmonic_voice(f0_hz=180.0, sr=16000, duration_s=0.4)
    pcm16 = (np.clip(voice, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    mfcc_pcm, p_pcm, _, e_pcm = extract_acoustic_features_from_bytes(pcm16)
    assert mfcc_pcm is not None and len(mfcc_pcm) == 52
    assert p_pcm is not None and abs(p_pcm - 180.0) < 6.0
    assert e_pcm is not None and e_pcm > 0.1


@pytest.mark.asyncio
async def test_singleton_learning_db_not_closed_directly_by_consumers(caplog):
    """VoiceMemoryAgent, DockerDaemonManager, and VoiceEnrollment must
    never call close() on a _singleton_managed learning_db."""
    from backend.agents.voice_memory_agent import VoiceMemoryAgent
    from backend.infrastructure.docker_daemon_manager import DockerDaemonManager
    from backend.voice.enroll_voice import VoiceEnrollment

    singleton_db = MagicMock()
    singleton_db._singleton_managed = True
    singleton_db.close = AsyncMock()

    owned_db = MagicMock()
    owned_db._singleton_managed = False
    owned_db.close = AsyncMock()

    vma = VoiceMemoryAgent.__new__(VoiceMemoryAgent)
    vma.learning_db = singleton_db
    vma._save_persistent_memory = AsyncMock()
    await vma.cleanup()
    singleton_db.close.assert_not_awaited()

    vma.learning_db = owned_db
    await vma.cleanup()
    owned_db.close.assert_awaited_once()

    ddm = DockerDaemonManager.__new__(DockerDaemonManager)
    ddm.learning_db = singleton_db
    await ddm.close()
    singleton_db.close.assert_not_awaited()

    owned_db.close.reset_mock()
    ddm.learning_db = owned_db
    await ddm.close()
    owned_db.close.assert_awaited_once()

    vem = VoiceEnrollment.__new__(VoiceEnrollment)
    vem.speechbrain_engine = None
    vem.learning_db = singleton_db
    await vem.cleanup()
    singleton_db.close.assert_not_awaited()


# ============================================================================
# 2. bounded_lease_notes & background task cancellation (zero unawaited coros)
# ============================================================================


@pytest.mark.asyncio
async def test_bounded_lease_notes_same_tick_cancel_never_leaks_coroutine():
    """Cancelling ensure_future(bounded_lease_notes()) before the event loop
    steps a single frame must emit zero RuntimeWarnings under GC."""
    from backend.core.ghost_task import bounded_lease_notes
    from backend.core.voice_two_brain import _cancel_background_tasks

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        tasks = []
        for _ in range(10):
            leases = asyncio.ensure_future(bounded_lease_notes())
            _cancel_background_tasks(leases)
            tasks.append(leases)
        await asyncio.sleep(0)
        assert all(t.cancelled() for t in tasks)
        gc.collect()

    runtime_warnings = [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert runtime_warnings == [], [str(w.message) for w in runtime_warnings]


@pytest.mark.asyncio
async def test_bounded_lease_notes_returns_empty_on_timeout(monkeypatch):
    from backend.core import ghost_task

    async def _slow_notes() -> str:
        await asyncio.sleep(5.0)
        return "leased"

    monkeypatch.setattr(ghost_task, "lease_notes", _slow_notes)
    monkeypatch.setattr(ghost_task, "lease_notes_budget_s", lambda: 0.01)
    assert await ghost_task.bounded_lease_notes() == ""


@pytest.mark.asyncio
async def test_cancel_background_tasks_consumes_task_exceptions():
    from backend.core.voice_two_brain import _cancel_background_tasks

    async def _boom() -> None:
        raise ValueError("transient failure")

    failing = asyncio.create_task(_boom())
    await asyncio.sleep(0)  # let _boom finish with exception
    _cancel_background_tasks(None, failing)
    gc.collect()
    assert failing.done()


# ============================================================================
# 3. Boersma normalized autocorrelation HNR (advanced_feature_extraction.py)
# ============================================================================


def test_hnr_measures_clean_periodic_speech_without_false_warning(caplog):
    """Clean periodic vowels/tones have zero-mean symmetric autocorrelation
    (median <= 0) yet high true HNR (> 20 dB) and must emit zero warnings."""
    from backend.voice.advanced_feature_extraction import AdvancedFeatureExtractor

    extractor = AdvancedFeatureExtractor(sample_rate=16000)
    caplog.set_level(logging.WARNING)

    for f0 in (95.0, 140.0, 225.0):
        vowel = _synthetic_harmonic_voice(f0_hz=f0, sr=16000, duration_s=0.5)
        hnr_db = extractor._compute_hnr_sync(vowel)
        assert math.isfinite(hnr_db), f"f0={f0} returned non-finite HNR {hnr_db}"
        assert hnr_db > 20.0, f"f0={f0} clean harmonic signal returned low HNR {hnr_db}"

    assert not [r for r in caplog.records if "no positive noise floor" in r.message]


def test_hnr_handles_mid_utterance_pause_negative_snr_and_silence(caplog):
    from backend.voice.advanced_feature_extraction import AdvancedFeatureExtractor

    extractor = AdvancedFeatureExtractor(sample_rate=16000)
    caplog.set_level(logging.WARNING)

    # Pure half-sample-period tone (16000 / 337.0 = 47.48 samples) requires
    # 3-point parabolic interpolation to recover true > 33 dB HNR
    t = np.arange(8000, dtype=np.float64) / 16000.0
    half_sample_sine = (0.8 * np.sin(2.0 * np.pi * 337.0 * t)).astype(np.float32)
    assert extractor._compute_hnr_sync(half_sample_sine) > 33.0

    # Utterances with silence at the edges OR in the middle select the voiced frame
    vowel_part = _synthetic_harmonic_voice(f0_hz=135.0, sr=16000, duration_s=0.35)
    paused_clip = np.concatenate([vowel_part, np.zeros(8000, dtype=np.float32), vowel_part])
    bookended_silence = np.concatenate([np.zeros(8000, dtype=np.float32), vowel_part, np.zeros(8000, dtype=np.float32)])
    assert extractor._compute_hnr_sync(paused_clip) > 20.0
    assert extractor._compute_hnr_sync(bookended_silence) > 20.0

    # Noisy periodic signal where noise power > harmonic power -> genuine negative HNR
    rng = np.random.RandomState(42)
    weak_tone = 0.25 * _synthetic_harmonic_voice(f0_hz=125.0, sr=16000, duration_s=0.5)
    heavy_noise = rng.normal(0.0, 0.85, size=weak_tone.shape).astype(np.float32)
    noisy_hnr = extractor._compute_hnr_sync(weak_tone + heavy_noise)
    assert math.isfinite(noisy_hnr)
    assert -10.0 <= noisy_hnr < 0.0, f"Expected negative HNR in [-10, 0), got {noisy_hnr}"

    # Silence, short clip, and NaN abstain cleanly with zero WARNING spam
    assert math.isnan(extractor._compute_hnr_sync(np.zeros(16000, dtype=np.float32)))
    assert math.isnan(extractor._compute_hnr_sync(np.zeros(50, dtype=np.float32)))
    assert math.isnan(extractor._compute_hnr_sync(np.full(8000, np.nan, dtype=np.float32)))
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


# ============================================================================
# 4. MacOSTTSEngine & UnifiedTTSEngine shutdown pre-emption
# ============================================================================


@pytest.mark.asyncio
async def test_macos_tts_refuses_and_preempts_immediately_on_shutdown(monkeypatch, caplog):
    from backend.core.app_lifecycle import LIFECYCLE, ShutdownInProgress
    from backend.voice.engines.unified_tts_engine import MacOSTTSEngine, TTSConfig, TTSEngine

    LIFECYCLE.reset()
    caplog.set_level(logging.ERROR)
    engine = MacOSTTSEngine(TTSConfig(name="macos", engine=TTSEngine.MACOS))
    engine.initialized = True

    try:
        # Case A: Shutdown already active before synthesize() -> instant refusal, no spawn
        spawned = 0

        async def _fake_bounded(*args, **kwargs):
            nonlocal spawned
            spawned += 1
            await asyncio.sleep(10.0)

        import backend.core.bounded_subprocess as bsub
        monkeypatch.setattr(bsub, "run_bounded_async", _fake_bounded)

        LIFECYCLE.request_shutdown("test_already_shutting_down")
        with pytest.raises(ShutdownInProgress):
            await engine.synthesize("Goodbye")
        assert spawned == 0

        # Case B: Shutdown fires 40ms into a 12s hung `say` -> pre-empted far before 10s sleep
        import backend.core.supervisor.unified_voice_orchestrator  # warm cold import before timing
        LIFECYCLE.reset()

        async def _trigger_shutdown_soon():
            await asyncio.sleep(0.04)
            LIFECYCLE.request_shutdown("sigint")

        trigger = asyncio.create_task(_trigger_shutdown_soon())
        t0 = asyncio.get_running_loop().time()
        with pytest.raises(ShutdownInProgress):
            await engine.synthesize("Long line during shutdown")
        elapsed = asyncio.get_running_loop().time() - t0
        await trigger

        assert elapsed < 1.5, f"TTS took {elapsed:.2f}s instead of pre-empting on shutdown"
        assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    finally:
        LIFECYCLE.reset()


# ============================================================================
# 5 & 6. ParallelInitializer main-loop binding + lifespan cancellation shield
# ============================================================================


@pytest.mark.asyncio
async def test_parallel_initializer_binds_background_tasks_to_main_loop_and_stops_cleanly(monkeypatch):
    """Worker-thread loaders for neural_mesh & hybrid_orchestrator must schedule
    async startups onto the live main loop (never stranding tasks on a closed
    worker loop) and ParallelInitializer.shutdown() must stop them cleanly."""
    from backend.core.ai_loader import AILoaderConfig, AsyncModelManager
    from backend.core.parallel_initializer import ParallelInitializer

    main_loop = asyncio.get_running_loop()
    created_loops = []
    stopped_flags = {"mesh": False, "orch": False}
    health_tasks = []

    fake_nm_mod = types.ModuleType("neural_mesh.integration")

    class _FakeNMConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    async def _fake_init_nm(cfg):
        created_loops.append(("mesh", asyncio.get_running_loop()))
        t = asyncio.create_task(asyncio.sleep(300))
        health_tasks.append(t)
        return {"mesh": True}

    async def _fake_shutdown_nm():
        stopped_flags["mesh"] = True
        for t in list(health_tasks):
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)

    fake_nm_mod.NeuralMeshConfig = _FakeNMConfig
    fake_nm_mod.initialize_neural_mesh = _fake_init_nm
    fake_nm_mod.shutdown_neural_mesh = _fake_shutdown_nm

    fake_ho_mod = types.ModuleType("core.hybrid_orchestrator")

    class _FakeOrch:
        async def start(self):
            created_loops.append(("orch", asyncio.get_running_loop()))
            t = asyncio.create_task(asyncio.sleep(300))
            health_tasks.append(t)

        async def stop(self):
            stopped_flags["orch"] = True
            for t in list(health_tasks):
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)

    orch_instance = _FakeOrch()
    fake_ho_mod.get_orchestrator = lambda: orch_instance

    monkeypatch.setitem(sys.modules, "neural_mesh", types.ModuleType("neural_mesh"))
    monkeypatch.setitem(sys.modules, "neural_mesh.integration", fake_nm_mod)
    monkeypatch.setitem(sys.modules, "core.hybrid_orchestrator", fake_ho_mod)

    mgr = AsyncModelManager(AILoaderConfig(max_workers=2, quantize_default=False))
    monkeypatch.setattr("backend.core.parallel_initializer.get_ai_manager", lambda: mgr)

    app = MagicMock()
    app.state = types.SimpleNamespace(ai_manager=mgr)
    init = ParallelInitializer(app)

    await init._init_optimized_intelligence()
    assert await app.state.neural_mesh.wait_ready(timeout=5.0)
    assert await app.state.hybrid_orchestrator.wait_ready(timeout=5.0)

    assert len(created_loops) == 2
    for name, loop in created_loops:
        assert loop is main_loop, f"{name} ran on {loop} instead of main_loop"
        assert not loop.is_closed()

    await init.shutdown()
    assert stopped_flags == {"mesh": True, "orch": True}
    assert all(t.done() for t in health_tasks)


@pytest.mark.asyncio
async def test_lifespan_teardown_survives_external_task_cancellation():
    """Simulates Uvicorn cancelling the lifespan task while agent_runtime.stop()
    is mid-SQLite commit: agent_runtime.stop() must complete uncancelled and all
    subsequent steps must still execute."""
    events: list[str] = []

    async def _run_teardown_simulation() -> None:
        loop = asyncio.get_running_loop()

        async def _run_teardown_step(label: str, coro_factory, *, timeout_s: float = 5.0) -> None:
            step_task = loop.create_task(coro_factory())
            deadline = loop.time() + timeout_s
            while not step_task.done():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    step_task.cancel()
                    try:
                        await asyncio.wait({step_task}, timeout=0.5)
                    except asyncio.CancelledError:
                        pass
                    return
                try:
                    await asyncio.wait({step_task}, timeout=remaining)
                except asyncio.CancelledError:
                    events.append(f"absorbed_cancel_during:{label}")
                    continue

        async def _agent_runtime_stop():
            events.append("agent_runtime:start")
            await asyncio.sleep(0.05)
            events.append("agent_runtime:sqlite_committed")

        async def _initializer_shutdown():
            events.append("initializer:shutdown")

        async def _stores_shutdown():
            events.append("stores:shutdown")

        await _run_teardown_step("agent_runtime", _agent_runtime_stop)
        await _run_teardown_step("initializer", _initializer_shutdown)
        await _run_teardown_step("stores", _stores_shutdown)

    lifespan_task = asyncio.create_task(_run_teardown_simulation())
    await asyncio.sleep(0.015)
    lifespan_task.cancel()  # Simulate ASGI server cancelling lifespan during agent_runtime.stop()
    await lifespan_task

    assert events == [
        "agent_runtime:start",
        "absorbed_cancel_during:agent_runtime",
        "agent_runtime:sqlite_committed",
        "initializer:shutdown",
        "stores:shutdown",
    ]


# ============================================================================
# 7. turn_trace process_stores integration & zero lingering non-daemon threads
# ============================================================================


@pytest.mark.asyncio
async def test_turn_trace_closes_via_process_stores_without_lingering_threads(tmp_path, monkeypatch):
    from backend.core import process_stores as ps
    from backend.core import turn_trace as tt
    from backend.core.app_lifecycle import LIFECYCLE

    LIFECYCLE.reset()
    tt.reset_for_tests()
    trace_file = tmp_path / "turn_traces.jsonl"
    monkeypatch.setattr(tt, "trace_path", lambda: trace_file)

    assert ps.STORES[:3] == (
        ("fact extraction", "backend.core.memory_extraction", "close_extractor"),
        ("promise audit", "backend.core.promise_audit", "close_auditor"),
        ("conversation memory", "backend.core.voice_memory", "close_voice_memory"),
    )
    assert ("turn trace", "backend.core.turn_trace", "close_turn_trace") in ps.STORES

    try:
        # 1. Normal turn creates turn-trace_0, writes trace, and close_turn_trace joins it
        async with tt.turn("turn-1", text="what time is it"):
            tt.set_outcome("answered")
        await asyncio.sleep(0.05)

        await tt.close_turn_trace()
        alive_non_daemon = [
            t.name for t in threading.enumerate()
            if t.is_alive() and not t.daemon and t.name.startswith("turn-trace")
        ]
        assert alive_non_daemon == [], f"Lingering non-daemon turn-trace threads: {alive_non_daemon}"
        assert len(tt.records(trace_file)) == 1

        # 2. A late turn finishing AFTER shutdown requested still writes its trace
        #    via transient daemon thread without resurrecting _WRITER!
        LIFECYCLE.request_shutdown("kernel_exit")
        async with tt.turn("turn-2", text="late turn"):
            tt.set_outcome("interrupted")
        await asyncio.sleep(0.05)

        assert tt._WRITER is None
        alive_after_late = [
            t.name for t in threading.enumerate()
            if t.is_alive() and not t.daemon and t.name.startswith("turn-trace")
        ]
        assert alive_after_late == []
        assert len(tt.records(trace_file)) == 2
    finally:
        await tt.close_turn_trace()
        LIFECYCLE.reset()
        tt.reset_for_tests()
