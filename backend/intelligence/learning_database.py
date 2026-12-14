#!/usr/bin/env python3
"""
The learning database: the operator's VOICEPRINT -- speaker profiles and the
voice samples the voice gate verifies against -- in one local SQLite file
(``~/.jarvis/learning/jarvis_learning.db``), with the async connection,
retry and hybrid-sync machinery the voice code uses.

It once also held a goal / pattern / workspace learning system (27 tables,
a ChromaDB, batch writers). None of it was read by the assistant -- what
JARVIS remembers lives in ``backend.core.voice_memory`` -- and by 2026-11-15
what still wrote there was kernel boot events and memory-pressure telemetry.
The operator decided that day: voiceprint only. Those tables are archived and
dropped when the database opens (``backend.intelligence.learning_archive``).
"""

from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import functools
import hashlib
import json
import logging
import os
import random
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Dict, List, Optional, Tuple, Union

import aiosqlite

# Try to import Cloud Database Adapter
try:
    from intelligence.cloud_database_adapter import (
        get_database_adapter,
        CloudDatabaseAdapter,
        DatabaseConfig,
    )

    CLOUD_ADAPTER_AVAILABLE = True
except ImportError:
    CLOUD_ADAPTER_AVAILABLE = False
    CloudDatabaseAdapter = None  # Type hint compatibility
    DatabaseConfig = None
    logging.warning("Cloud Database Adapter not available - using SQLite only")

# Async and ML dependencies
try:
    import numpy as np

    NUMPY_AVAILABLE = True
except ImportError:
    NUMPY_AVAILABLE = False
    np = None


from backend.core.async_safety import LazyAsyncLock, LazyAsyncEvent

try:
    from backend.core.robust_file_lock import RobustFileLock
    ROBUST_FILE_LOCK_AVAILABLE = True
except Exception:
    RobustFileLock = None  # type: ignore[assignment]
    ROBUST_FILE_LOCK_AVAILABLE = False

# Biological bounds for the acoustic columns. Imported at module scope
# deliberately: `biological_bounds` depends on nothing beyond the standard
# library — no numpy, no torch, no scipy — so it adds no module-lock contention
# to a boot path that PR #70425 had to rescue from exactly that.
try:  # pragma: no cover - depends on which root is on sys.path
    from backend.voice.biological_bounds import default_validator as _voice_bounds
except ImportError:  # pragma: no cover
    try:
        from voice.biological_bounds import default_validator as _voice_bounds
    except ImportError:
        _voice_bounds = None  # type: ignore[assignment]

# One module object under both import names (backend.intelligence.X and
# intelligence.X): loaded twice, every process-wide instance here existed
# twice, and the supervisor's shutdown closed the copy nobody had used while
# the one in use kept its SQLite thread -- and the process -- alive.
from backend.core.module_identity import unify as _unify_module_identity  # noqa: E402
from backend.core.owner import owner_full_name  # who the owner is, resolved when asked

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

#: Columns of ``speaker_profiles`` that describe the voice itself. Only these
#: are bounds-checked on read; identifiers, counters, blobs and timestamps are
#: not measurements and have no physiological range.
_ACOUSTIC_COLUMNS = (
    "pitch_mean_hz", "pitch_std_hz", "pitch_range_hz", "pitch_min_hz", "pitch_max_hz",
    "formant_f1_hz", "formant_f2_hz", "formant_f3_hz", "formant_f4_hz",
    "spectral_centroid_hz", "spectral_rolloff_hz",
    "speaking_rate_wpm", "speech_rate_wpm", "average_pitch_hz", "pause_ratio",
    "jitter_percent", "shimmer_percent", "harmonic_to_noise_ratio_db",
)


#: (speaker, values) the read gate has already said it read as NULL.
_IMPOSSIBLE_VALUES_SAID: set = set()


def _sanitize_profile_acoustics(profile: Dict[str, Any]) -> List[str]:
    """
    NULL out every stored acoustic value that no human voice can produce.

    Mutates ``profile`` in place and returns a description of each value
    dropped, empty when the profile is clean.

    Absent columns are left alone — a profile that never recorded a formant is
    incomplete, not corrupt, and only a value that is *present* and impossible
    means something wrote a fabrication. Returning NULL rather than deleting the
    key matters: downstream readers use ``.get()`` and treat NULL as "abstain",
    while a missing key would take a different branch in several of them.
    """
    if _voice_bounds is None:  # bounds module unavailable — do not guess
        return []
    validator = _voice_bounds()
    dropped: List[str] = []
    for column in _ACOUSTIC_COLUMNS:
        if column not in profile or profile[column] is None:
            continue
        violation = validator.check(column, profile[column])
        if violation is None:
            continue
        profile[column] = None
        dropped.append(violation.describe())
    return dropped

# Canonicalize module identity so `intelligence.learning_database` and
# `backend.intelligence.learning_database` share one singleton state.
from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

# The LOCAL-FIRST decision is announced once per process.
_LOCAL_FIRST_ANNOUNCED = False

# v18.0: Database operation configuration
DB_QUERY_TIMEOUT = float(os.getenv("DB_QUERY_TIMEOUT_SECONDS", "30.0"))
DB_CIRCUIT_BREAKER_THRESHOLD = int(os.getenv("DB_CIRCUIT_BREAKER_THRESHOLD", "5"))
DB_CIRCUIT_BREAKER_TIMEOUT = float(os.getenv("DB_CIRCUIT_BREAKER_TIMEOUT_SECONDS", "60.0"))


# ============================================================================
# v18.0: DATABASE CIRCUIT BREAKER
# ============================================================================


def kept_voice_sample(audio: Optional[bytes], words: Optional[str], *, keep_audio: bool):
    """What of a voice sample is written down: its audio and its words only
    when *keep_audio* -- an enrollment the operator started, whose samples are
    the owner's own, given for the voiceprint. Every other caller (a voice
    check, a transcription, an unlock attempt) keeps the numbers -- duration,
    quality, scores, a hash -- never the audio or what was said. Live
    2026-11-28: every voice check's audio was kept, 1,064 clips (171 MB) of
    whoever was in the room, with the command spoken. NEVER raises."""
    return (audio, words) if keep_audio else (None, None)


@functools.lru_cache(maxsize=4)
def _mel_filterbank(sr: int, n_fft: int = 512, n_mels: int = 40) -> Any:
    """Slaney-style triangular Mel filterbank matrix ``(n_mels, n_fft // 2 + 1)``."""
    import numpy as np

    def _hz_to_mel(f_hz: Any) -> Any:
        return 2595.0 * np.log10(1.0 + np.asarray(f_hz, dtype=np.float64) / 700.0)

    def _mel_to_hz(m: Any) -> Any:
        return 700.0 * (10.0 ** (np.asarray(m, dtype=np.float64) / 2595.0) - 1.0)

    f_max = float(sr) / 2.0
    mel_points = np.linspace(_hz_to_mel(0.0), _hz_to_mel(f_max), n_mels + 2)
    hz_points = _mel_to_hz(mel_points)
    fft_freqs = np.linspace(0.0, f_max, n_fft // 2 + 1)

    fb = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float64)
    for m in range(n_mels):
        left, center, right = hz_points[m], hz_points[m + 1], hz_points[m + 2]
        if center > left:
            up = (fft_freqs - left) / (center - left)
            down = (right - fft_freqs) / max(right - center, 1e-12)
            fb[m] = np.maximum(0.0, np.minimum(up, down))
        enorm = 2.0 / max(right - left, 1e-12)
        fb[m] *= enorm
    return fb.astype(np.float32)


def extract_acoustic_features_from_bytes(
    audio_data: bytes,
    *,
    target_sr: int = 16000,
    n_mfcc: int = 13,
) -> Tuple[Optional[bytes], Optional[float], Optional[float], Optional[float]]:
    """Extract ``(mfcc_bytes, pitch_mean_hz, pitch_std_hz, energy_mean)`` without librosa/numba.

    Uses pure C/BLAS/PocketFFT primitives (``soundfile``, ``scipy.signal``,
    ``scipy.fft``, ``numpy``) so extraction never touches ``numba`` (which fails
    under ``NUMBA_DISABLE_JIT=1`` inside ``librosa.piptrack`` after holding the
    Python GIL for hundreds of milliseconds).
    """
    if not audio_data:
        return (None, None, None, None)

    import io
    import math
    import numpy as np
    import soundfile as sf
    from scipy.fft import dct
    from scipy.signal import resample_poly, stft

    try:
        samples, sr = sf.read(io.BytesIO(audio_data), dtype="float32", always_2d=True)
        mono = np.mean(samples, axis=1, dtype=np.float32)
    except Exception:
        # Fallback for headerless raw 16-bit mono PCM @ target_sr
        if len(audio_data) < 640 or (len(audio_data) % 2) != 0:
            raise
        mono = np.frombuffer(audio_data, dtype="<i2").astype(np.float32) / 32768.0
        sr = target_sr

    if mono.size == 0:
        return (None, None, None, None)

    mono = np.nan_to_num(mono, nan=0.0, posinf=0.0, neginf=0.0)
    if sr != target_sr and sr > 0:
        g = math.gcd(int(sr), int(target_sr))
        mono = resample_poly(mono, int(target_sr) // g, int(sr) // g).astype(np.float32, copy=False)
        sr = target_sr

    # 1. Framed RMS energy (2048-sample frame, 512 hop)
    rms_frame = 2048
    rms_hop = 512
    if mono.size >= rms_frame:
        n_rms = 1 + (mono.size - rms_frame) // rms_hop
        strides = (mono.strides[0] * rms_hop, mono.strides[0])
        frames_rms = np.lib.stride_tricks.as_strided(mono, shape=(n_rms, rms_frame), strides=strides)
        energy_mean = float(np.mean(np.sqrt(np.mean(frames_rms * frames_rms, axis=1) + 1e-12)))
    else:
        energy_mean = float(np.sqrt(np.mean(mono * mono) + 1e-12))

    # 2. 13-dim MFCC via Hann STFT -> 40-band Mel power -> log -> ortho DCT-II
    n_fft = 512
    padded = np.pad(mono, (0, max(0, n_fft - mono.size)), mode="constant") if mono.size < n_fft else mono
    _, _, zxx = stft(
        padded,
        fs=sr,
        window="hann",
        nperseg=n_fft,
        noverlap=n_fft - 160,
        nfft=n_fft,
        boundary=None,
        padded=False,
    )
    power_spec = (np.abs(zxx) ** 2) / float(n_fft)
    mel_fb = _mel_filterbank(sr, n_fft=n_fft, n_mels=40)
    mel_power = np.maximum(mel_fb @ power_spec, 1e-10)
    log_mel = np.log(mel_power)
    mfccs = dct(log_mel, type=2, axis=0, norm="ortho")[:n_mfcc]
    mfcc_features = np.mean(mfccs, axis=1).astype(np.float32).tobytes()

    # 3. Vectorized Wiener-Khinchin harmonic F0 (60 Hz .. 500 Hz)
    pitch_mean: Optional[float] = None
    pitch_std: Optional[float] = None
    f0_frame = 1024
    f0_hop = 256
    min_lag = max(1, int(sr / 500))
    max_lag = min(f0_frame - 2, int(sr / 60))
    if mono.size >= f0_frame and max_lag > min_lag:
        n_frames = 1 + (mono.size - f0_frame) // f0_hop
        f_strides = (mono.strides[0] * f0_hop, mono.strides[0])
        raw_frames = np.lib.stride_tricks.as_strided(
            mono, shape=(n_frames, f0_frame), strides=f_strides
        ).astype(np.float64)
        centered = raw_frames - np.mean(raw_frames, axis=1, keepdims=True)
        frame_energy = np.sum(centered * centered, axis=1)
        max_frame_energy = float(np.max(frame_energy)) if frame_energy.size else 0.0
        if max_frame_energy > 1e-10:
            spec = np.fft.rfft(centered, n=f0_frame * 2, axis=1)
            acf = np.fft.irfft(spec * np.conj(spec), n=f0_frame * 2, axis=1)[:, :f0_frame]
            r0 = np.maximum(acf[:, 0], 1e-12)
            norm_acf = acf / r0[:, None]
            # Compensate finite-window linear overlap taper (1 - lag / f0_frame)
            taper = np.maximum(1.0 - (np.arange(f0_frame, dtype=np.float64) / float(f0_frame)), 1e-3)
            unbiased = norm_acf / taper[None, :]

            voiced_f0: List[float] = []
            energy_floor = max(1e-8, 0.02 * max_frame_energy)
            for idx in range(n_frames):
                if frame_energy[idx] < energy_floor:
                    continue
                row = unbiased[idx]
                # Start search after the first zero-crossing of the zero-lag lobe
                # (McLeod & Wyvill 2005 NSDF / Praat first-peak rule) so we pick
                # fundamental period 1*T0 rather than subharmonic 2*T0 or 3*T0.
                neg_lags = np.where(row[1:max_lag] <= 0.0)[0]
                start_lag = max(min_lag, int(neg_lags[0]) + 1) if neg_lags.size else min_lag
                if start_lag >= max_lag - 1:
                    continue
                region = row[start_lag:max_lag]
                global_max = float(np.max(region))
                if global_max < 0.35:
                    continue
                key_threshold = max(0.35, 0.85 * global_max)
                # Find the FIRST local maximum >= key_threshold
                lag = start_lag + int(np.argmax(region))
                for cand in range(start_lag + 1, max_lag - 1):
                    val = float(row[cand])
                    if val >= key_threshold and val >= float(row[cand - 1]) and val >= float(row[cand + 1]):
                        lag = cand
                        break
                r_peak = float(row[lag])
                refined_lag = float(lag)
                if min_lag < lag < max_lag - 1:
                    y0, y1, y2 = float(row[lag - 1]), r_peak, float(row[lag + 1])
                    denom = y0 - 2.0 * y1 + y2
                    if denom < -1e-12:
                        delta = 0.5 * (y0 - y2) / denom
                        if abs(delta) <= 1.0:
                            refined_lag = float(lag) + delta
                if refined_lag > 0.0:
                    f0 = float(sr) / refined_lag
                    if 60.0 <= f0 <= 500.0:
                        voiced_f0.append(f0)
            if voiced_f0:
                pitch_mean = float(np.mean(voiced_f0))
                pitch_std = float(np.std(voiced_f0))

    return (mfcc_features, pitch_mean, pitch_std, energy_mean)

class DatabaseCircuitBreaker:
    """
    v18.0: Circuit breaker for database operations to prevent cascading failures.

    When database operations repeatedly fail (e.g., timeouts), the circuit
    opens and fast-fails subsequent requests instead of waiting for timeouts.

    States:
    - CLOSED: Normal operation, requests pass through
    - OPEN: Circuit is open, requests fail immediately
    - HALF_OPEN: Testing if database has recovered

    Features:
    - Configurable failure threshold before opening
    - Automatic recovery testing after timeout
    - Per-operation-type tracking
    - Thread-safe async implementation
    """

    def __init__(
        self,
        name: str = "learning_db",
        failure_threshold: int = DB_CIRCUIT_BREAKER_THRESHOLD,
        recovery_timeout: float = DB_CIRCUIT_BREAKER_TIMEOUT,
    ):
        self._name = name
        self._failure_threshold = failure_threshold
        self._recovery_timeout = recovery_timeout

        self._failures = 0
        self._successes = 0
        self._state = "closed"
        self._last_failure_time = 0.0
        # v117.0: Use LazyAsyncLock - thread-safe, works in background threads without event loop
        self._lock = LazyAsyncLock()

    @property
    def is_open(self) -> bool:
        """Check if circuit is open (failing fast)."""
        if self._state == "closed":
            return False
        if self._state == "open":
            # Check if enough time has passed to try half-open
            if time.time() - self._last_failure_time > self._recovery_timeout:
                return False  # Allow test request
            return True
        return False  # half_open allows requests

    async def record_success(self) -> None:
        """Record a successful operation."""
        async with self._lock:
            self._successes += 1
            if self._state == "half_open":
                self._state = "closed"
                self._failures = 0
                logger.info(f"[v18.0] Circuit breaker {self._name}: CLOSED (recovered)")

    async def record_failure(self) -> None:
        """Record a failed operation."""
        async with self._lock:
            self._failures += 1
            self._last_failure_time = time.time()

            if self._state == "half_open":
                self._state = "open"
                logger.warning(f"[v18.0] Circuit breaker {self._name}: OPEN (recovery failed)")
            elif self._failures >= self._failure_threshold:
                self._state = "open"
                logger.warning(
                    f"[v18.0] Circuit breaker {self._name}: OPEN "
                    f"({self._failures} consecutive failures)"
                )

    async def allow_request(self) -> bool:
        """Check if a request should be allowed."""
        async with self._lock:
            if self._state == "closed":
                return True
            elif self._state == "open":
                # Check if we should try half-open
                if time.time() - self._last_failure_time > self._recovery_timeout:
                    self._state = "half_open"
                    logger.info(f"[v18.0] Circuit breaker {self._name}: HALF_OPEN (testing)")
                    return True
                return False
            else:  # half_open
                return True

    def get_stats(self) -> Dict[str, Any]:
        """Get circuit breaker statistics."""
        return {
            "name": self._name,
            "state": self._state,
            "failures": self._failures,
            "successes": self._successes,
            "time_since_last_failure": time.time() - self._last_failure_time if self._last_failure_time else None,
        }


# Global circuit breaker instance
_db_circuit_breaker: Optional[DatabaseCircuitBreaker] = None


def get_db_circuit_breaker() -> DatabaseCircuitBreaker:
    """Get global database circuit breaker."""
    global _db_circuit_breaker
    if _db_circuit_breaker is None:
        _db_circuit_breaker = DatabaseCircuitBreaker()
    return _db_circuit_breaker


# ============================================================================
# SQLITE ROW HELPER FUNCTIONS
# ============================================================================
# sqlite3.Row objects don't have .get() method like dicts, so we need helpers
# ============================================================================

def _row_to_dict(row) -> Dict[str, Any]:
    """
    Convert a sqlite3.Row or aiosqlite.Row to a dictionary.

    This enables .get() access with default values, which sqlite3.Row doesn't support.
    Works with any row-like object that has keys() method.

    Args:
        row: sqlite3.Row, aiosqlite.Row, or dict-like object

    Returns:
        Dictionary with all row values
    """
    if row is None:
        return {}
    if isinstance(row, dict):
        return row
    # Handle sqlite3.Row and aiosqlite.Row
    try:
        if hasattr(row, 'keys'):
            return {key: row[key] for key in row.keys()}
        # Fallback for tuple-like rows (shouldn't happen with row_factory)
        return dict(row)
    except Exception as e:
        logger.warning(f"Could not convert row to dict: {e}")
        return {}


def _safe_get(row, key: str, default: Any = None) -> Any:
    """
    Safely get a value from a sqlite3.Row or dict with a default.

    This is a robust replacement for row.get() which doesn't exist on sqlite3.Row.

    Args:
        row: sqlite3.Row, dict, or any object with key access
        key: The key to retrieve
        default: Default value if key doesn't exist or access fails

    Returns:
        The value at key, or default if not found
    """
    if row is None:
        return default
    try:
        # Try dict-like .get() first (works for dicts)
        if hasattr(row, 'get'):
            return row.get(key, default)
        # Try direct key access (works for sqlite3.Row)
        if hasattr(row, 'keys') and key in row.keys():
            value = row[key]
            return value if value is not None else default
        # Direct index access
        return row[key] if row[key] is not None else default
    except (KeyError, IndexError, TypeError):
        return default


def _is_connection_drop_error(error: Exception) -> bool:
    """
    Detect transient connection-drop errors across asyncpg/SQLite layers.

    This is intentionally message+type based so it works even when asyncpg
    exception classes are wrapped by adapter layers.
    """
    if isinstance(error, (ConnectionError, OSError, asyncio.InvalidStateError)):
        return True

    error_name = type(error).__name__.lower()
    if any(
        token in error_name
        for token in (
            "connectiondoesnotexisterror",
            "connectionfailureerror",
            "postgresconnectionerror",
            "interfaceerror",
            "operationalerror",
        )
    ):
        return True

    error_text = str(error).lower()
    transient_markers = (
        "connection is closed",
        "connection was closed",
        "connection closed",
        "connection reset by peer",
        "connection reset",
        "server closed the connection",
        "connection does not exist",
        "terminating connection",
        "cannot perform operation: connection is closed",
    )
    return any(marker in error_text for marker in transient_markers)


# ============================================================================
# SQLITE CONNECTION FACTORY WITH CONCURRENCY PROTECTION
# ============================================================================
# These utilities provide robust SQLite connection handling to prevent
# "database is locked" errors in high-concurrency async environments.
#
# Key features:
# - busy_timeout: SQLite waits up to 30s before throwing SQLITE_BUSY
# - WAL mode: Enables concurrent reads during writes
# - Retry with exponential backoff: Handles transient lock failures
# - Proper isolation level for transaction control
# ============================================================================

# Default SQLite connection settings for concurrent access
SQLITE_BUSY_TIMEOUT_MS = 30000  # 30 seconds - wait before SQLITE_BUSY error
SQLITE_RETRY_MAX_ATTEMPTS = 5   # Maximum retry attempts for transient errors
SQLITE_RETRY_BASE_DELAY = 0.1   # Base delay in seconds (100ms)
SQLITE_RETRY_MAX_DELAY = 5.0    # Maximum delay in seconds


async def create_sqlite_connection(
    path: str,
    timeout: float = 30.0,
    isolation_level: Optional[str] = None
) -> aiosqlite.Connection:
    """
    Create an aiosqlite connection with proper concurrency settings.

    This factory function ensures all SQLite connections have:
    - Proper busy_timeout to prevent immediate SQLITE_BUSY errors
    - WAL mode for better concurrent access
    - Row factory for dict-like access
    - Optimized PRAGMA settings for performance

    Args:
        path: Path to the SQLite database file
        timeout: Busy timeout in seconds (default: 30s)
        isolation_level: Transaction isolation level (default: None = autocommit off)

    Returns:
        Configured aiosqlite.Connection ready for concurrent use
    """
    # The file is owner-only before SQLite opens it: SQLite gives the -wal and
    # -shm it creates the database file's own permissions.
    await asyncio.to_thread(_private_sqlite_files, path)
    # Connect with timeout (this is the Python-level timeout). Through the
    # cancellation-safe open: a start cancelled here (its event loop ending)
    # must not leave the connection's thread running forever.
    try:
        from backend.core import aiosqlite_safe
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core import aiosqlite_safe  # type: ignore[no-redef]
    # Its set-up is part of the open: opened but not ready is closed, not leaked.
    return await aiosqlite_safe.connect(
        path, timeout=timeout, isolation_level=isolation_level,
        ready=lambda conn: _configure_sqlite_connection(conn, timeout))


def _private_sqlite_files(path: str) -> None:
    """The database file at *path*, and any -wal / -shm beside it, owner-only
    (``state_dirs.private_file``). An in-memory or URI database has no file."""
    if not path or path == ":memory:" or path.startswith("file:"):
        return
    try:
        from backend.core.state_dirs import private_file
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core.state_dirs import private_file  # type: ignore[no-redef]
    private_file(Path(path))
    for suffix in ("-wal", "-shm"):
        sibling = Path(path + suffix)
        if sibling.exists():
            private_file(sibling)


def _private_dir(path: Path) -> None:
    try:
        from backend.core.state_dirs import private_dir
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core.state_dirs import private_dir  # type: ignore[no-redef]
    private_dir(path)


async def _configure_sqlite_connection(conn: Any, timeout: float) -> None:
    """The PRAGMAs and row factory every connection here is opened with."""
    # Set row factory for convenient access
    conn.row_factory = aiosqlite.Row

    # Configure SQLite for concurrent access with robust settings
    # busy_timeout in milliseconds - SQLite will wait this long before SQLITE_BUSY
    await conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")

    # WAL mode enables concurrent reads during writes
    await conn.execute("PRAGMA journal_mode = WAL")

    # NORMAL sync is faster than FULL and safe with WAL
    await conn.execute("PRAGMA synchronous = NORMAL")

    # Larger cache for better performance
    await conn.execute("PRAGMA cache_size = 10000")

    # Store temp tables in memory for speed
    await conn.execute("PRAGMA temp_store = MEMORY")

    # Enable foreign keys
    await conn.execute("PRAGMA foreign_keys = ON")

    logger.debug(f"SQLite connection created with busy_timeout={timeout}s, WAL mode")


def with_db_retry(
    max_attempts: int = SQLITE_RETRY_MAX_ATTEMPTS,
    base_delay: float = SQLITE_RETRY_BASE_DELAY,
    max_delay: float = SQLITE_RETRY_MAX_DELAY,
    retryable_errors: tuple = (
        "database is locked",
        "database is busy",
        "cannot start a transaction within a transaction",
    )
):
    """
    Decorator that adds retry logic with exponential backoff to async database operations.

    This decorator catches transient SQLite errors (like "database is locked") and
    retries the operation with exponential backoff, preventing spurious failures
    in high-concurrency environments.

    Args:
        max_attempts: Maximum number of retry attempts
        base_delay: Initial delay between retries (doubles each attempt)
        max_delay: Maximum delay between retries
        retryable_errors: Tuple of error message substrings that trigger retry

    Returns:
        Decorated async function with retry logic

    Example:
        @with_db_retry(max_attempts=5)
        async def store_data(self, data):
            async with self._db_lock:
                await self.db.execute(...)
    """
    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            last_error = None

            for attempt in range(max_attempts):
                try:
                    return await func(*args, **kwargs)

                except Exception as e:
                    error_msg = str(e).lower()

                    # Check if this is a retryable error
                    is_retryable = any(
                        retryable_err.lower() in error_msg
                        for retryable_err in retryable_errors
                    )

                    if not is_retryable:
                        # Non-retryable error - re-raise immediately
                        raise

                    last_error = e

                    if attempt < max_attempts - 1:
                        # Calculate delay with exponential backoff
                        delay = min(base_delay * (2 ** attempt), max_delay)
                        # Add jitter to prevent thundering herd
                        jitter = delay * 0.1 * random.random()
                        actual_delay = delay + jitter

                        logger.warning(
                            f"Database operation failed (attempt {attempt + 1}/{max_attempts}): {e}. "
                            f"Retrying in {actual_delay:.2f}s..."
                        )
                        await asyncio.sleep(actual_delay)
                    else:
                        logger.error(
                            f"Database operation failed after {max_attempts} attempts: {e}"
                        )

            # All retries exhausted
            raise last_error

        return wrapper
    return decorator


# ============================================================================
# DATABASE WRAPPER CLASSES
# ============================================================================
# These classes provide a robust, async, dynamic abstraction layer that makes
# Cloud SQL (PostgreSQL) behave like aiosqlite, enabling seamless switching
# between local SQLite and cloud databases without code changes.
#
# Features:
# - Full DB-API 2.0 compatibility (execute, executemany, fetchall, fetchone, etc.)
# - Transaction support with savepoints for nested transactions
# - Connection pooling and resource management
# - Automatic query type detection (SELECT vs DML)
# - Comprehensive error handling and logging
# - Async iteration support
# - Context manager support for RAII pattern
# - No hardcoded values - fully dynamic configuration
# - DetachedCursor for safe result access after connection release
# ============================================================================


class AsyncContextCursor:
    """
    Awaitable async context manager wrapper for execute() operations.

    This class makes execute() both awaitable AND usable as an async context manager,
    supporting both patterns:
        cursor = await db.execute(...)
        async with db.execute(...) as cursor:

    NO HARDCODING - fully dynamic and robust.
    """

    def __init__(self, coro):
        """
        Initialize with coroutine that returns DetachedCursor.

        v19.0: Enhanced with proper CancelledError handling.

        Args:
            coro: Coroutine from execute() method
        """
        self._coro = coro
        self._cursor = None
        self._entered = False

    def __await__(self):
        """Make awaitable - returns DetachedCursor."""
        return self._coro.__await__()

    async def __aenter__(self):
        """
        Async context manager entry - await and return cursor.

        v19.0: Properly handles CancelledError by re-raising after
        marking state (cursor cleanup will happen in __aexit__).
        """
        try:
            self._cursor = await self._coro
            self._entered = True
            return self._cursor
        except asyncio.CancelledError:
            # Re-raise CancelledError - don't suppress it
            # Set _entered to False so __aexit__ knows not to close cursor
            self._entered = False
            raise
        except Exception:
            # On any error, mark as not entered
            self._entered = False
            raise

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """
        Async context manager exit.

        v19.0: Enhanced to handle cleanup even on CancelledError,
        but never suppresses the exception.
        """
        if self._cursor and self._entered:
            try:
                await self._cursor.close()
            except asyncio.CancelledError:
                # Re-raise CancelledError after attempting cleanup
                raise
            except Exception as e:
                # Log but don't suppress other cleanup errors
                import logging
                logging.getLogger(__name__).debug(
                    f"[v19.0] Cursor close error (non-fatal): {e}"
                )
        return False  # Never suppress the exception


class UniversalRow:
    """
    Universal row wrapper supporting both numeric and column name access.

    Works with:
    - asyncpg.Record (PostgreSQL)
    - sqlite3.Row (SQLite)
    - dict (generic)

    Supports:
    - row[0], row[1] (numeric index)
    - row['column'] (column name)
    - row.column (attribute access)
    - dict(row) (conversion to dict)
    """

    def __init__(self, data, columns=None):
        """
        Initialize universal row.

        Args:
            data: Row data (dict, asyncpg.Record, or sqlite3.Row)
            columns: Optional column names (if data is tuple/list)
        """
        self._data = data
        self._columns = columns

        # Extract column names if not provided
        if self._columns is None:
            if hasattr(data, 'keys'):
                # dict or Record object
                self._columns = list(data.keys())
            elif isinstance(data, (tuple, list)):
                # tuple/list without column names
                self._columns = [f"col_{i}" for i in range(len(data))]
            else:
                self._columns = []

    def __getitem__(self, key):
        """Support both numeric and column name access."""
        if isinstance(key, int):
            # Numeric index - convert to column name
            if 0 <= key < len(self._columns):
                col_name = self._columns[key]
                return self._data[col_name] if hasattr(self._data, '__getitem__') else getattr(self._data, col_name)
            raise IndexError(f"Row index {key} out of range (0-{len(self._columns)-1})")
        else:
            # Column name access
            return self._data[key] if hasattr(self._data, '__getitem__') else getattr(self._data, key)

    def __getattr__(self, name):
        """Support attribute access (row.column)."""
        if name.startswith('_'):
            # Avoid infinite recursion with internal attributes
            raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")
        return self[name]

    def __iter__(self):
        """Iterate over column values."""
        for col in self._columns:
            yield self[col]

    def __len__(self):
        """Return number of columns."""
        return len(self._columns)

    def __repr__(self):
        """String representation."""
        return f"UniversalRow({dict(self)})"

    def keys(self):
        """Return column names."""
        return self._columns

    def values(self):
        """Return column values."""
        return [self[col] for col in self._columns]

    def items(self):
        """Return (column, value) pairs."""
        return [(col, self[col]) for col in self._columns]

    def __dict__(self):
        """Convert to dict."""
        return {col: self[col] for col in self._columns}


class DetachedCursor:
    """
    A cursor that holds query results without maintaining a connection reference.

    This class is returned from execute() methods to allow safe access to results
    after the underlying connection has been released back to the pool.

    This fixes the "connection has been released back to the pool" error by
    ensuring no operations are attempted on a released connection.

    INTELLIGENT FEATURES:
    - UniversalRow wrapper for results (supports both row[0] and row['column'])
    - Works with both asyncpg.Record and dict results
    """

    def __init__(
        self,
        results: List[Any],
        row_count: int = -1,
        description: Optional[List[Tuple]] = None,
        lastrowid: Optional[int] = None,
        query: Optional[str] = None,
        params: Optional[Tuple] = None,
    ):
        """
        Initialize detached cursor with query results.

        Args:
            results: Query result rows (UniversalRow, dict, or Record objects)
            row_count: Number of affected rows
            description: Column descriptions
            lastrowid: Last inserted row ID
            query: The executed query
            params: Query parameters
        """
        # Wrap results in UniversalRow if not already wrapped
        self._results = []
        for row in (results or []):
            if isinstance(row, UniversalRow):
                self._results.append(row)
            elif hasattr(row, 'keys'):
                # dict or Record - wrap it
                self._results.append(UniversalRow(row))
            else:
                # Unknown type - wrap as-is
                self._results.append(row)

        self._row_count = row_count
        self._description = description
        self._lastrowid = lastrowid
        self._query = query
        self._params = params
        self._current_index = 0
        self._arraysize = 1

    @property
    def rowcount(self) -> int:
        """Return number of rows affected by last operation."""
        return self._row_count

    @property
    def description(self) -> Optional[List[Tuple]]:
        """Return column descriptions for last query result."""
        return self._description

    @property
    def lastrowid(self) -> Optional[int]:
        """Return last inserted row ID."""
        return self._lastrowid

    @property
    def arraysize(self) -> int:
        """Number of rows to fetch at a time with fetchmany()."""
        return self._arraysize

    @arraysize.setter
    def arraysize(self, size: int):
        """Set arraysize for fetchmany() operations."""
        if size < 1:
            raise ValueError("arraysize must be >= 1")
        self._arraysize = size

    @property
    def rownumber(self) -> Optional[int]:
        """Current 0-based index of cursor in result set."""
        if self._current_index == 0:
            return None
        return self._current_index - 1

    @property
    def query(self) -> Optional[str]:
        """Return last executed query."""
        return self._query

    async def fetchone(self) -> Optional[Dict[str, Any]]:
        """Fetch next row from results."""
        if self._current_index >= len(self._results):
            return None
        row = self._results[self._current_index]
        self._current_index += 1
        return row

    async def fetchall(self) -> List[Dict[str, Any]]:
        """Fetch all remaining rows from results."""
        remaining = self._results[self._current_index:]
        self._current_index = len(self._results)
        return remaining

    async def fetchmany(self, size: Optional[int] = None) -> List[Dict[str, Any]]:
        """Fetch next batch of rows."""
        if size is None:
            size = self._arraysize
        end_index = min(self._current_index + size, len(self._results))
        rows = self._results[self._current_index:end_index]
        self._current_index = end_index
        return rows

    def __aiter__(self):
        """Async iterator support."""
        return self

    async def __anext__(self) -> Dict[str, Any]:
        """Get next row for async iteration."""
        row = await self.fetchone()
        if row is None:
            raise StopAsyncIteration
        return row

    async def close(self):
        """No-op for detached cursor (no connection to close)."""
        pass

    async def __aenter__(self):
        """Context manager entry."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        return False


class DatabaseCursorWrapper:
    """
    Advanced wrapper that makes Cloud SQL adapter look like aiosqlite cursor.
    Provides robust, async, dynamic database operations with comprehensive error handling.
    """

    def __init__(self, adapter_conn, connection_wrapper=None):
        """
        Initialize cursor wrapper.

        Args:
            adapter_conn: Cloud SQL adapter connection instance
            connection_wrapper: Parent connection wrapper for context
        """
        self.adapter_conn = adapter_conn
        self.connection_wrapper = connection_wrapper
        self._last_results: List[Dict[str, Any]] = []
        self._last_query: Optional[str] = None
        self._last_params: Optional[Tuple] = None
        self._current_index: int = 0
        self._row_count: int = -1  # DB-API 2.0: -1 means "not available"
        self._description: Optional[List[Tuple]] = None
        self._lastrowid: Optional[int] = None
        self._arraysize: int = 1  # DB-API 2.0 default
        self._rownumber: Optional[int] = None  # Current row position
        self._column_metadata: Dict[str, Dict[str, Any]] = {}  # Extended metadata

    @property
    def rowcount(self) -> int:
        """
        Return number of rows affected by last operation.

        DB-API 2.0 compliant:
        - For SELECT: number of rows returned
        - For INSERT/UPDATE/DELETE: number of rows affected
        - Returns -1 if not available or not applicable

        Returns:
            int: Row count or -1 if unavailable
        """
        return self._row_count

    @property
    def description(self) -> Optional[List[Tuple]]:
        """
        Return column descriptions for last query result.

        DB-API 2.0 format - 7-item sequence per column:
        (name, type_code, display_size, internal_size, precision, scale, null_ok)

        Enhanced with dynamic type inference from result data:
        - Automatically detects Python types from results
        - Provides basic size estimates
        - Supports NULL detection

        Returns:
            Optional[List[Tuple]]: Column descriptions or None for non-SELECT queries
        """
        if not self._description and self._last_results:
            # Dynamically build description from results
            self._build_description_from_results()
        return self._description

    @property
    def lastrowid(self) -> Optional[int]:
        """
        Return last inserted row ID.

        Advanced implementation:
        - PostgreSQL: Uses RETURNING id clause (must be in query)
        - SQLite: Returns last inserted rowid
        - Auto-detects 'id' column from RETURNING results

        Note: For PostgreSQL, query must include RETURNING clause:
            INSERT INTO table (col) VALUES (?) RETURNING id

        Returns:
            Optional[int]: Last row ID or None if unavailable
        """
        if self._lastrowid is not None:
            return self._lastrowid

        # Try to extract from RETURNING results
        if self._last_results and self._last_query:
            query_upper = self._last_query.strip().upper()
            if "RETURNING" in query_upper and self._last_results:
                # Check for common ID column names
                first_row = self._last_results[0]
                for id_col in ["id", "ID", "Id", "rowid", "ROWID"]:
                    if id_col in first_row:
                        try:
                            self._lastrowid = int(first_row[id_col])
                            return self._lastrowid
                        except (ValueError, TypeError):
                            pass

                # If only one column returned, assume it's the ID
                if len(first_row) == 1:
                    try:
                        self._lastrowid = int(next(iter(first_row.values())))
                        return self._lastrowid
                    except (ValueError, TypeError):
                        pass

        return None

    @property
    def arraysize(self) -> int:
        """
        Number of rows to fetch at a time with fetchmany().
        DB-API 2.0 compliant (default: 1)
        """
        return self._arraysize

    @arraysize.setter
    def arraysize(self, size: int):
        """Set arraysize for fetchmany() operations"""
        if size < 1:
            raise ValueError("arraysize must be >= 1")
        self._arraysize = size

    @property
    def rownumber(self) -> Optional[int]:
        """
        Current 0-based index of cursor in result set.
        None if no query executed or before first row.
        """
        if self._current_index == 0:
            return None
        return self._current_index - 1

    @property
    def connection(self):
        """Return parent connection wrapper (DB-API 2.0 optional)"""
        return self.connection_wrapper

    @property
    def query(self) -> Optional[str]:
        """Return last executed query (extension)"""
        return self._last_query

    @property
    def query_parameters(self) -> Optional[Tuple]:
        """Return last query parameters (extension)"""
        return self._last_params

    def _build_description_from_results(self):
        """
        Dynamically build column description from result data.
        Infers types and sizes from actual values.
        """
        if not self._last_results:
            self._description = None
            return

        first_row = self._last_results[0]
        descriptions = []

        for col_name in first_row.keys():
            # Infer type and properties from all rows
            col_type = None
            max_size = 0
            has_null = False

            for row in self._last_results:
                value = row.get(col_name)

                if value is None:
                    has_null = True
                    continue

                # Detect Python type
                value_type = type(value)
                if col_type is None:
                    col_type = value_type

                # Estimate size
                if isinstance(value, str):
                    max_size = max(max_size, len(value))
                elif isinstance(value, (int, float)):
                    max_size = max(max_size, len(str(value)))
                elif isinstance(value, bytes):
                    max_size = max(max_size, len(value))

            # Build DB-API 2.0 description tuple
            # (name, type_code, display_size, internal_size, precision, scale, null_ok)
            descriptions.append(
                (
                    col_name,  # name
                    col_type,  # type_code (Python type)
                    max_size if max_size > 0 else None,  # display_size
                    None,  # internal_size (not available)
                    None,  # precision (not available)
                    None,  # scale (not available)
                    has_null,  # null_ok
                )
            )

            # Store extended metadata
            self._column_metadata[col_name] = {
                "python_type": col_type,
                "max_size": max_size,
                "nullable": has_null,
                "samples": min(len(self._last_results), 5),
            }

        self._description = descriptions

    def _should_retry_statement_replay(self, query_type: str, query_upper: str) -> bool:
        """
        Allow one-shot replay only for idempotent/read operations.

        We explicitly avoid automatic replay for INSERT/UPDATE/DELETE because a
        transport drop can occur after the server already applied the mutation.
        """
        if query_type in ("SELECT", "RETURNING"):
            return True

        if query_type in ("DDL", "OTHER"):
            query_upper_compact = " ".join(query_upper.split())
            if " IF NOT EXISTS " in f" {query_upper_compact} ":
                return True
            safe_prefixes = (
                "CREATE TABLE IF NOT EXISTS",
                "CREATE INDEX IF NOT EXISTS",
                "CREATE UNIQUE INDEX IF NOT EXISTS",
                "CREATE VIEW IF NOT EXISTS",
                "PRAGMA",
            )
            if any(query_upper_compact.startswith(prefix) for prefix in safe_prefixes):
                return True

        return False

    def _can_retry_with_fresh_connection(
        self,
        error: Exception,
        query_type: str,
        query_upper: str,
    ) -> bool:
        """Check whether a fresh-connection replay is safe and applicable."""
        if not _is_connection_drop_error(error):
            return False

        if self.connection_wrapper is None:
            return False

        # Replay is only safe in non-transactional cloud operations where we can
        # reacquire a fresh pooled connection.
        if not getattr(self.connection_wrapper, "is_cloud", False):
            return False
        if getattr(self.connection_wrapper, "in_transaction", False):
            return False

        return self._should_retry_statement_replay(query_type, query_upper)

    async def execute(self, sql: str, parameters: Tuple = ()) -> "DatabaseCursorWrapper":
        """
        v18.0: Execute SQL with parameters and timeout protection.

        Advanced features:
        - Automatic query type detection (SELECT, INSERT, UPDATE, DELETE, etc.)
        - RETURNING clause support for PostgreSQL
        - Rowcount tracking for affected rows
        - Lastrowid extraction from RETURNING results
        - Dynamic column description generation
        - v18.0: Query timeout protection (default 30s)
        - v18.0: Circuit breaker integration for cascading failure prevention

        Args:
            sql: SQL query string (with %s or $1 style placeholders)
            parameters: Query parameters tuple

        Returns:
            Self for chaining

        Raises:
            asyncio.TimeoutError: Query exceeded timeout
            Exception: Database errors with detailed logging
        """
        # v18.0: Get circuit breaker
        circuit_breaker = get_db_circuit_breaker()

        # v18.0: Check circuit breaker before executing
        if not await circuit_breaker.allow_request():
            logger.warning(f"[v18.0] Circuit breaker OPEN - fast-failing query: {sql[:50]}...")
            raise RuntimeError("Database circuit breaker is open - too many recent failures")

        # Convert %s placeholders to $1, $2, etc. for PostgreSQL/asyncpg
        if "%s" in sql:
            i = 1
            while "%s" in sql:
                sql = sql.replace("%s", f"${i}", 1)
                i += 1

        # Reset state for new query
        self._last_query = sql
        self._last_params = parameters
        self._current_index = 0
        self._lastrowid = None
        self._column_metadata.clear()

        # Skip PRAGMA commands for PostgreSQL
        if sql.strip().upper().startswith("PRAGMA"):
            logger.debug(f"Skipping PRAGMA command: {sql}")
            self._last_results = []
            self._row_count = 0
            self._description = None
            return self

        query_upper = sql.strip().upper()
        query_type = self._detect_query_type(query_upper)
        query_timeout = DB_QUERY_TIMEOUT

        async def _execute_with_connection(adapter_conn) -> None:
            if query_type in ("SELECT", "RETURNING"):
                try:
                    results = await asyncio.wait_for(
                        adapter_conn.fetch(sql, *parameters),
                        timeout=query_timeout
                    )
                except asyncio.TimeoutError:
                    logger.warning(f"[v18.0] Query timeout ({query_timeout}s): {sql[:80]}...")
                    await circuit_breaker.record_failure()
                    raise

                self._last_results = results if results else []
                self._row_count = len(self._last_results)

                if self._last_results:
                    self._build_description_from_results()
                else:
                    self._description = None

                if query_type == "RETURNING" and self._last_results:
                    self._extract_lastrowid()

            elif query_type in ("INSERT", "UPDATE", "DELETE"):
                try:
                    result = await asyncio.wait_for(
                        adapter_conn.execute(sql, *parameters),
                        timeout=query_timeout
                    )

                    if hasattr(result, "decode"):
                        result = result.decode("utf-8")

                    if isinstance(result, str):
                        self._row_count = self._parse_rowcount_from_status(result)
                    else:
                        self._row_count = -1

                except asyncio.TimeoutError:
                    logger.warning(f"[v18.0] Query timeout ({query_timeout}s): {sql[:80]}...")
                    await circuit_breaker.record_failure()
                    raise
                except Exception as e:
                    logger.debug(f"Could not determine rowcount: {e}")
                    try:
                        await asyncio.wait_for(
                            adapter_conn.execute(sql, *parameters),
                            timeout=query_timeout
                        )
                    except asyncio.TimeoutError:
                        await circuit_breaker.record_failure()
                        raise
                    self._row_count = -1

                self._last_results = []
                self._description = None

            else:
                try:
                    await asyncio.wait_for(
                        adapter_conn.execute(sql, *parameters),
                        timeout=query_timeout
                    )
                except asyncio.TimeoutError:
                    logger.warning(f"[v18.0] Query timeout ({query_timeout}s): {sql[:80]}...")
                    await circuit_breaker.record_failure()
                    raise

                self._last_results = []
                self._row_count = -1
                self._description = None

        try:
            await _execute_with_connection(self.adapter_conn)

            # v18.0: Record success
            await circuit_breaker.record_success()
            return self

        except asyncio.TimeoutError:
            # Re-raise timeout errors (already logged above)
            raise
        except Exception as e:
            if self._can_retry_with_fresh_connection(e, query_type, query_upper):
                replay_attempts = max(
                    1,
                    int(os.getenv("LEARNING_DB_FRESH_CONN_REPLAY_ATTEMPTS", "3"))
                )
                replay_base_delay = float(
                    os.getenv("LEARNING_DB_FRESH_CONN_REPLAY_BASE_DELAY", "0.25")
                )

                logger.warning(
                    "[LearningDB] Transient connection drop detected for idempotent query; "
                    f"replaying on fresh pooled connection (max_attempts={replay_attempts})"
                )

                for replay_idx in range(1, replay_attempts + 1):
                    try:
                        async with self.connection_wrapper.adapter.connection() as fresh_conn:
                            self.adapter_conn = fresh_conn
                            await _execute_with_connection(fresh_conn)
                        await circuit_breaker.record_success()
                        if replay_idx > 1:
                            logger.info(
                                f"[LearningDB] Query replay succeeded on attempt {replay_idx}/{replay_attempts}"
                            )
                        return self
                    except Exception as replay_error:
                        should_retry_replay = (
                            replay_idx < replay_attempts
                            and self._can_retry_with_fresh_connection(
                                replay_error, query_type, query_upper
                            )
                        )
                        if should_retry_replay:
                            delay = min(replay_base_delay * (2 ** (replay_idx - 1)), 2.0)
                            logger.warning(
                                "[LearningDB] Fresh-connection replay failed "
                                f"(attempt {replay_idx}/{replay_attempts}): "
                                f"{type(replay_error).__name__}: {replay_error}. "
                                f"Retrying in {delay:.2f}s..."
                            )
                            await asyncio.sleep(delay)
                            continue

                        logger.error(
                            f"Error replaying query after transient disconnect: {sql[:100]}... "
                            f"original={type(e).__name__}: {e}, replay={type(replay_error).__name__}: {replay_error}"
                        )
                        e = replay_error
                        break

            logger.error(f"Error executing query: {sql[:100]}... with params {parameters}: {e}")
            # Reset state on error
            self._row_count = -1
            self._description = None
            self._last_results = []
            raise

    def _detect_query_type(self, query_upper: str) -> str:
        """
        Dynamically detect SQL query type.

        Args:
            query_upper: Uppercase SQL query

        Returns:
            str: Query type ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'RETURNING', etc.)
        """
        # Check for RETURNING clause (takes precedence)
        if "RETURNING" in query_upper:
            return "RETURNING"

        # Check for standard DML/DDL commands
        query_start = query_upper.split()[0] if query_upper.split() else ""

        if query_start in ("SELECT", "WITH"):  # WITH for CTEs
            return "SELECT"
        elif query_start == "INSERT":
            return "INSERT"
        elif query_start == "UPDATE":
            return "UPDATE"
        elif query_start == "DELETE":
            return "DELETE"
        elif query_start in ("CREATE", "DROP", "ALTER", "TRUNCATE"):
            return "DDL"
        else:
            return "OTHER"

    def _parse_rowcount_from_status(self, status: str) -> int:
        """
        Parse rowcount from PostgreSQL status string.

        Examples:
            "INSERT 0 1" -> 1
            "UPDATE 5" -> 5
            "DELETE 10" -> 10

        Args:
            status: PostgreSQL command status string

        Returns:
            int: Number of affected rows or -1 if unavailable
        """
        try:
            parts = status.split()
            if len(parts) >= 2:
                # Last part is usually the row count
                return int(parts[-1])
        except (ValueError, IndexError):
            pass
        return -1

    def _extract_lastrowid(self):
        """
        Extract last inserted row ID from RETURNING results.
        Checks common ID column names and patterns.
        """
        if not self._last_results:
            return

        first_row = self._last_results[0]

        # Priority order for ID column detection
        id_candidates = ["id", "ID", "Id", "rowid", "ROWID", "RowId", "_id", "_ID", "pk", "PK"]

        # Try known column names first
        for col_name in id_candidates:
            if col_name in first_row:
                try:
                    self._lastrowid = int(first_row[col_name])
                    logger.debug(f"Extracted lastrowid={self._lastrowid} from column '{col_name}'")
                    return
                except (ValueError, TypeError) as e:
                    logger.debug(f"Could not convert {col_name} to int: {e}")

        # If RETURNING has exactly one column, assume it's the ID
        if len(first_row) == 1:
            try:
                value = next(iter(first_row.values()))
                self._lastrowid = int(value)
                logger.debug(f"Extracted lastrowid={self._lastrowid} from single RETURNING column")
            except (ValueError, TypeError, StopIteration) as e:
                logger.debug(f"Could not extract lastrowid from single column: {e}")

    async def upsert(
        self, table: str, unique_cols: List[str], data: Dict[str, Any]
    ) -> "DatabaseCursorWrapper":
        """
        Database-agnostic UPSERT with robust fallback implementation.

        Tries to delegate to adapter connection's upsert method first.
        Falls back to manual UPSERT SQL if adapter doesn't have upsert.

        Args:
            table: Table name
            unique_cols: List of columns that form the unique constraint
            data: Dictionary of column_name: value to insert/update

        Returns:
            Self for method chaining
        """
        # Try to use adapter's upsert if available
        if hasattr(self.adapter_conn, 'upsert') and callable(getattr(self.adapter_conn, 'upsert')):
            try:
                await self.adapter_conn.upsert(table, unique_cols, data)
                self._row_count = 1  # UPSERT affects 1 row
                return self
            except Exception as e:
                logger.debug(f"adapter_conn.upsert failed, falling back to manual UPSERT: {e}")

        # Fallback: Construct UPSERT SQL manually
        logger.debug(f"Using fallback UPSERT for table {table}")

        cols = list(data.keys())
        values = tuple(data.values())

        # Detect database type by checking for asyncpg/psycopg methods
        is_postgresql = hasattr(self.adapter_conn, 'fetch') or hasattr(self.adapter_conn, 'fetchrow')

        if is_postgresql:
            # PostgreSQL: INSERT ... ON CONFLICT DO UPDATE
            placeholders = ",".join([f"${i+1}" for i in range(len(cols))])
            col_names = ",".join(cols)
            conflict_target = ",".join(unique_cols)
            update_cols = [col for col in cols if col not in unique_cols]

            if update_cols:
                update_set = ",".join([f"{col} = EXCLUDED.{col}" for col in update_cols])
                query = f"""
                    INSERT INTO {table} ({col_names})
                    VALUES ({placeholders})
                    ON CONFLICT ({conflict_target})
                    DO UPDATE SET {update_set}
                """
            else:
                # No non-unique columns, just ignore conflicts
                query = f"""
                    INSERT INTO {table} ({col_names})
                    VALUES ({placeholders})
                    ON CONFLICT ({conflict_target}) DO NOTHING
                """
        else:
            # SQLite: INSERT OR REPLACE
            placeholders = ",".join(["?" for _ in cols])
            col_names = ",".join(cols)
            query = f"INSERT OR REPLACE INTO {table} ({col_names}) VALUES ({placeholders})"

        # Execute the UPSERT
        try:
            if is_postgresql:
                # PostgreSQL uses $1, $2, etc
                await self.adapter_conn.execute(query, *values)
            else:
                # SQLite uses ?
                await self.execute(query, values)

            self._row_count = 1  # UPSERT affects 1 row
            return self
        except Exception as e:
            logger.error(f"Fallback UPSERT failed for table {table}: {e}")
            logger.error(f"Query: {query}")
            logger.error(f"Values: {values}")
            raise

    async def executemany(self, sql: str, parameters_list: List[Tuple]) -> "DatabaseCursorWrapper":
        """
        Execute SQL with multiple parameter sets.

        Args:
            sql: SQL query string
            parameters_list: List of parameter tuples

        Returns:
            Self for chaining
        """
        try:
            total_affected = 0
            for parameters in parameters_list:
                await self.execute(sql, parameters)
                total_affected += self._row_count

            self._row_count = total_affected
            return self

        except Exception as e:
            logger.error(f"Error in executemany: {e}")
            raise

    async def fetchall(self) -> List[Dict[str, Any]]:
        """
        Fetch all remaining results from last query.

        Returns:
            List of result dictionaries
        """
        try:
            results = self._last_results[self._current_index :]
            self._current_index = len(self._last_results)
            return results

        except Exception as e:
            logger.error(f"Error in fetchall: {e}")
            return []

    async def fetchone(self) -> Optional[Dict[str, Any]]:
        """
        Fetch next result from last query.

        Returns:
            Single result dictionary or None
        """
        try:
            if self._current_index < len(self._last_results):
                result = self._last_results[self._current_index]
                self._current_index += 1
                return result
            return None

        except Exception as e:
            logger.error(f"Error in fetchone: {e}")
            return None

    async def fetchmany(self, size: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Fetch multiple results from last query.

        DB-API 2.0 compliant:
        - If size is None, uses cursor.arraysize (default: 1)
        - Returns up to size rows
        - Returns empty list when no more rows

        Args:
            size: Number of rows to fetch (None = use arraysize)

        Returns:
            List of result dictionaries (up to size items)
        """
        try:
            # Use arraysize if size not specified (DB-API 2.0 behavior)
            fetch_size = size if size is not None else self._arraysize

            if fetch_size < 1:
                raise ValueError("fetchmany size must be >= 1")

            results = self._last_results[self._current_index : self._current_index + fetch_size]
            self._current_index += len(results)
            return results

        except Exception as e:
            logger.error(f"Error in fetchmany: {e}")
            return []

    async def fetchval(self) -> Optional[Any]:
        """
        Fetch first column of next result.

        Returns:
            Single value or None
        """
        try:
            row = await self.fetchone()
            if row:
                # Get first value from dict
                return next(iter(row.values())) if row else None
            return None

        except Exception as e:
            logger.error(f"Error in fetchval: {e}")
            return None

    async def scroll(self, value: int, mode: str = "relative"):
        """
        Scroll cursor position (DB-API 2.0 optional extension).

        Args:
            value: Number of rows to move
            mode: 'relative' (default) or 'absolute'

        Raises:
            IndexError: If scrolling beyond result bounds
        """
        if mode == "relative":
            new_index = self._current_index + value
        elif mode == "absolute":
            new_index = value
        else:
            raise ValueError(f"Invalid scroll mode: {mode}. Use 'relative' or 'absolute'")

        if new_index < 0 or new_index > len(self._last_results):
            raise IndexError(f"Scroll out of range: {new_index}")

        self._current_index = new_index

    def setinputsizes(self, sizes):
        """DB-API 2.0 required method (no-op for our implementation)"""

    def setoutputsize(self, size, column=None):
        """DB-API 2.0 required method (no-op for our implementation)"""

    def get_column_metadata(self, column_name: Optional[str] = None) -> Dict[str, Any]:
        """
        Get extended column metadata (custom extension).

        Args:
            column_name: Specific column or None for all columns

        Returns:
            Dict with column metadata including types, sizes, nullability
        """
        if column_name:
            return self._column_metadata.get(column_name, {})
        return self._column_metadata.copy()

    async def close(self):
        """Close cursor and release resources"""
        self._last_results.clear()
        self._current_index = 0
        self._row_count = -1
        self._description = None
        self._lastrowid = None
        self._column_metadata.clear()

    def detach(self) -> "DetachedCursor":
        """
        Create a detached cursor with current results.

        This allows safe access to query results after the underlying
        connection has been released back to the pool.

        Returns:
            DetachedCursor: A cursor that holds results without connection reference
        """
        return DetachedCursor(
            results=list(self._last_results),  # Copy the results
            row_count=self._row_count,
            description=self._description,
            lastrowid=self._lastrowid,
            query=self._last_query,
            params=self._last_params,
        )

    def __aiter__(self):
        """Make cursor iterable"""
        return self

    async def __anext__(self) -> Dict[str, Any]:
        """Async iteration support"""
        row = await self.fetchone()
        if row is None:
            raise StopAsyncIteration
        return row

    async def __aenter__(self):
        """Async context manager entry"""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit"""
        await self.close()
        return False

    def __repr__(self) -> str:
        """String representation for debugging"""
        status = "closed" if self._row_count == -1 and not self._last_results else "open"
        return (
            f"<DatabaseCursorWrapper status={status} "
            f"rowcount={self._row_count} "
            f"rownumber={self.rownumber}>"
        )

    def __str__(self) -> str:
        """User-friendly string representation"""
        if self._last_query:
            query_preview = (
                self._last_query[:50] + "..." if len(self._last_query) > 50 else self._last_query
            )
            return f"Cursor(query='{query_preview}', rowcount={self._row_count})"
        return "Cursor(no query)"


class DatabaseConnectionWrapper:
    """
    Advanced wrapper that makes Cloud SQL adapter look like aiosqlite connection.
    Provides transaction support, connection pooling, and comprehensive error handling.

    INTELLIGENT FEATURES:
    - Automatic type conversion (datetime strings -> datetime objects for PostgreSQL)
    - SQL dialect translation (SQLite -> PostgreSQL syntax)
    - Result normalization (asyncpg Records -> dict-like with numeric indices)
    """

    def __init__(self, adapter):
        """
        Initialize connection wrapper.

        Args:
            adapter: Cloud SQL database adapter instance
        """
        self.adapter = adapter
        self.row_factory = None  # For aiosqlite compatibility
        self._in_transaction: bool = False
        self._transaction_savepoint: Optional[str] = None
        self._current_connection = None
        # v117.0: Use LazyAsyncLock - thread-safe, works in background threads without event loop
        self._connection_lock = LazyAsyncLock()
        self._closed: bool = False

    @property
    def is_cloud(self) -> bool:
        """Check if using cloud database backend"""
        return self.adapter.is_cloud if hasattr(self.adapter, "is_cloud") else False

    @property
    def in_transaction(self) -> bool:
        """Check if currently in a transaction"""
        return self._in_transaction

    def _convert_parameters_for_db(self, parameters: Tuple) -> Tuple:
        """
        Intelligently convert parameters based on database type.

        For PostgreSQL (asyncpg):
        - Convert ISO datetime strings to datetime objects
        - Keep everything else as-is

        For SQLite:
        - Keep datetime strings as strings
        - Keep everything else as-is

        Args:
            parameters: Tuple of query parameters

        Returns:
            Converted tuple suitable for target database
        """
        if not self.is_cloud:
            # SQLite - no conversion needed, handles strings fine
            return parameters

        # PostgreSQL - convert datetime strings to datetime objects
        from datetime import datetime
        import re

        converted = []
        # ISO format pattern: YYYY-MM-DDTHH:MM:SS.ffffff or YYYY-MM-DDTHH:MM:SS
        iso_pattern = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$')

        for param in parameters:
            if isinstance(param, str) and iso_pattern.match(param):
                # Convert ISO string to datetime object
                try:
                    converted.append(datetime.fromisoformat(param))
                except (ValueError, TypeError):
                    # If conversion fails, keep as string
                    converted.append(param)
            else:
                # Keep as-is
                converted.append(param)

        return tuple(converted)

    def _translate_sql_dialect(self, sql: str) -> str:
        """
        Translate SQL from SQLite dialect to PostgreSQL dialect.

        Translations:
        - ? placeholders -> $1, $2, $3... (PostgreSQL positional)
        - json_extract(column, '$.path') -> column->>'path' (PostgreSQL jsonb)
        - Other SQLite-specific functions -> PostgreSQL equivalents

        Args:
            sql: SQL query string (SQLite dialect)

        Returns:
            Translated SQL for target database
        """
        if not self.is_cloud:
            # SQLite - no translation needed
            return sql

        # PostgreSQL translation
        translated = sql

        # 1. Convert ? placeholders to $1, $2, $3...
        param_count = 0
        result = []
        i = 0
        in_string = False
        string_char = None

        while i < len(translated):
            char = translated[i]

            # Track string literals to avoid replacing ? inside them
            if char in ('"', "'") and (i == 0 or translated[i-1] != '\\'):
                if not in_string:
                    in_string = True
                    string_char = char
                elif char == string_char:
                    in_string = False
                    string_char = None

            # Replace ? with $N outside of strings
            if char == '?' and not in_string:
                param_count += 1
                result.append(f'${param_count}')
            else:
                result.append(char)

            i += 1

        translated = ''.join(result)

        # 2. Convert SQLite json_extract() to PostgreSQL jsonb operators
        # json_extract(metadata, '$.key') -> metadata->>'key'
        import re
        json_extract_pattern = re.compile(
            r"json_extract\s*\(\s*(\w+)\s*,\s*['\"]?\$\.(\w+)['\"]?\s*\)",
            re.IGNORECASE
        )
        translated = json_extract_pattern.sub(r"\1->>'\2'", translated)

        # 3. Handle json_extract with nested paths ($.path)
        # json_extract(metadata, '$.path') -> metadata->>'path' for text extraction
        json_extract_nested = re.compile(
            r"json_extract\s*\(\s*(\w+)\s*,\s*['\"]([^'\"]+)['\"]\s*\)",
            re.IGNORECASE
        )

        def replace_nested(match):
            column = match.group(1)
            path = match.group(2).replace('$.', '')
            # Use ->> for text extraction (not >> which returns jsonb)
            # This avoids "operator does not exist: jsonb >> unknown" errors
            return f"{column}->>'{path}'"

        translated = json_extract_nested.sub(replace_nested, translated)

        return translated

    def _convert_insert_to_upsert(self, sql: str, table_primary_keys: Dict[str, List[str]] = None) -> str:
        """
        Intelligently convert INSERT to UPSERT (INSERT ON CONFLICT).

        This method is fully dynamic - automatically detects table name,
        columns, and generates appropriate UPSERT for PostgreSQL or SQLite.

        For PostgreSQL:
            INSERT INTO table (col1, col2) VALUES ($1, $2)
            -> INSERT INTO table (col1, col2) VALUES ($1, $2)
               ON CONFLICT (pk_col) DO UPDATE SET col1=$1, col2=$2

        For SQLite:
            INSERT INTO table (col1, col2) VALUES (?, ?)
            -> INSERT INTO table (col1, col2) VALUES (?, ?)
               ON CONFLICT (pk_col) DO UPDATE SET col1=excluded.col1, col2=excluded.col2

        Args:
            sql: Original INSERT statement
            table_primary_keys: Optional dict mapping table names to primary key columns
                               If None, will use intelligent defaults

        Returns:
            UPSERT statement for target database
        """
        import re

        # Don't convert if already UPSERT
        if 'ON CONFLICT' in sql.upper() or 'ON DUPLICATE' in sql.upper():
            return sql

        # Don't convert if not INSERT
        if not sql.strip().upper().startswith('INSERT'):
            return sql

        # Extract table name and columns
        insert_pattern = re.compile(
            r'INSERT\s+INTO\s+(\w+)\s*\(([^)]+)\)\s*VALUES',
            re.IGNORECASE
        )
        match = insert_pattern.search(sql)

        if not match:
            # Can't parse - return unchanged
            return sql

        table_name = match.group(1)
        columns_str = match.group(2)
        columns = [col.strip() for col in columns_str.split(',')]

        # Define primary keys for known tables (fully dynamic - easy to extend)
        if table_primary_keys is None:
            table_primary_keys = {
                'workspace_usage': ['usage_id'],
                'app_usage_patterns': ['pattern_id'],
                'user_workflows': ['workflow_id'],
                'space_transitions': ['transition_id'],
                'behavioral_patterns': ['behavior_id'],
                'temporal_patterns': ['temporal_id'],
                'proactive_suggestions': ['suggestion_id'],
                'voice_samples': ['sample_id'],
                'speaker_profiles': ['speaker_id'],
                'voice_transcriptions': ['transcription_id'],
                'misheard_queries': ['misheard_id'],
                'query_retries': ['retry_id'],
                'acoustic_adaptations': ['adaptation_id'],
                'display_patterns': ['pattern_id'],
                'user_preferences': ['preference_id'],
                'actions': ['action_id'],
                'goal_action_mappings': ['mapping_id'],
                'conversation_history': ['interaction_id'],
                'interaction_corrections': ['correction_id'],
                'conversation_embeddings': ['embedding_id'],
                'ml_training_history': ['training_id'],
            }

        # Get primary key for this table
        pk_columns = table_primary_keys.get(table_name)

        if not pk_columns:
            # Unknown table - use intelligent default: assume first column is PK
            # or look for columns with '_id' suffix
            id_columns = [col for col in columns if col.endswith('_id')]
            if id_columns:
                pk_columns = [id_columns[0]]
            else:
                # Use first column as PK
                pk_columns = [columns[0]] if columns else None

        if not pk_columns:
            # Can't determine PK - return unchanged
            return sql

        # Build UPSERT statement based on database type
        if self.is_cloud:
            # PostgreSQL: INSERT ... ON CONFLICT ... DO UPDATE
            pk_clause = ', '.join(pk_columns)

            # Build UPDATE SET clause (all columns except auto-increment PKs)
            update_pairs = []
            for i, col in enumerate(columns, start=1):
                # Don't update auto-increment primary keys
                if col not in pk_columns or not col.endswith('_id'):
                    update_pairs.append(f"{col}=${i}")

            update_clause = ', '.join(update_pairs)

            # Append ON CONFLICT clause
            upsert_sql = sql.rstrip(';').rstrip()
            upsert_sql += f"\n    ON CONFLICT ({pk_clause}) DO UPDATE SET {update_clause}"

            return upsert_sql
        else:
            # SQLite: INSERT ... ON CONFLICT ... DO UPDATE with excluded
            pk_clause = ', '.join(pk_columns)

            # Build UPDATE SET clause using excluded
            update_pairs = []
            for col in columns:
                # Don't update auto-increment primary keys
                if col not in pk_columns or not col.endswith('_id'):
                    update_pairs.append(f"{col}=excluded.{col}")

            update_clause = ', '.join(update_pairs)

            # Append ON CONFLICT clause
            upsert_sql = sql.rstrip(';').rstrip()
            upsert_sql += f"\n    ON CONFLICT ({pk_clause}) DO UPDATE SET {update_clause}"

            return upsert_sql

    @asynccontextmanager
    async def cursor(self):
        """
        Return cursor-like object using adapter connection.
        Reuses connection if in transaction, otherwise creates new one.

        v15.0: Fixed "generator didn't stop after athrow()" error by:
        - Adding proper try/finally block to ensure cleanup
        - Isolating exception handling for nested context managers
        - Preventing exception propagation issues in async generators

        Yields:
            DatabaseCursorWrapper: Cursor for executing queries
        """
        if self._closed:
            raise RuntimeError("Connection is closed")

        # v15.0: Track connection state for proper cleanup
        conn = None
        cursor_wrapper = None
        connection_ctx = None

        try:
            async with self._connection_lock:
                if self._in_transaction and self._current_connection:
                    # Reuse existing transaction connection
                    cursor_wrapper = DatabaseCursorWrapper(self._current_connection, connection_wrapper=self)
                    yield cursor_wrapper
                else:
                    # Create new connection for non-transaction queries
                    # v15.0: Manually manage context to handle athrow() properly
                    connection_ctx = self.adapter.connection()
                    conn = await connection_ctx.__aenter__()
                    cursor_wrapper = DatabaseCursorWrapper(conn, connection_wrapper=self)
                    try:
                        yield cursor_wrapper
                    finally:
                        # v15.0: Ensure connection context is properly exited
                        # This fixes "generator didn't stop after athrow()"
                        pass
        except (asyncio.TimeoutError, asyncio.CancelledError) as e:
            # v15.0: Gracefully handle timeout/cancellation
            # These are expected during shutdown or query timeout
            logger.debug(f"[v15.0] Cursor operation cancelled/timed out: {type(e).__name__}")
            raise
        except Exception as e:
            # v15.0: Log unexpected errors but re-raise
            logger.debug(f"[v15.0] Cursor error: {type(e).__name__}: {e}")
            raise
        finally:
            # v15.0: Always clean up connection context
            if connection_ctx is not None:
                try:
                    await connection_ctx.__aexit__(None, None, None)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    # Expected during shutdown
                    pass
                except Exception as cleanup_error:
                    # Log but don't mask original exception
                    logger.debug(f"[v15.0] Connection cleanup error (ignored): {cleanup_error}")

    def execute(self, sql: str, parameters: Tuple = ()) -> "AsyncContextCursor":
        """
        Execute SQL directly - returns awaitable AND async context manager.

        This method is fully async, parallel, intelligent, and dynamic.
        Supports both usage patterns:
            cursor = await db.execute(...)          # await pattern
            async with db.execute(...) as cursor:   # context manager pattern

        INTELLIGENT FEATURES:
        - Automatic datetime string -> datetime object conversion for PostgreSQL
        - SQL dialect translation (SQLite ? -> PostgreSQL $1, $2...)
        - json_extract() -> jsonb operators translation
        - INSERT -> UPSERT conversion (prevents duplicate key violations)

        Args:
            sql: SQL query string (SQLite dialect)
            parameters: Query parameters (datetime strings OK)

        Returns:
            AsyncContextCursor: Awaitable context manager wrapping DetachedCursor
        """
        async def _execute_impl():
            # Intelligently convert INSERT to UPSERT
            upsert_sql = self._convert_insert_to_upsert(sql)
            # Intelligently translate SQL dialect
            translated_sql = self._translate_sql_dialect(upsert_sql)
            # Intelligently convert parameters
            converted_params = self._convert_parameters_for_db(parameters)

            async with self.cursor() as cur:
                await cur.execute(translated_sql, converted_params)
                # Return detached cursor to prevent "connection released" errors
                return cur.detach()

        return AsyncContextCursor(_execute_impl())

    def executemany(self, sql: str, parameters_list: List[Tuple]) -> "AsyncContextCursor":
        """
        Execute SQL with multiple parameter sets.

        Fully async and dynamic - supports both await and context manager patterns.

        INTELLIGENT FEATURES:
        - Automatic datetime string -> datetime object conversion for PostgreSQL
        - SQL dialect translation (SQLite ? -> PostgreSQL $1, $2...)
        - INSERT -> UPSERT conversion (prevents duplicate key violations)
        - Batch parameter conversion for all parameter sets

        Args:
            sql: SQL query string (SQLite dialect)
            parameters_list: List of parameter tuples (datetime strings OK)

        Returns:
            AsyncContextCursor: Awaitable context manager wrapping DetachedCursor
        """
        async def _executemany_impl():
            # Intelligently convert INSERT to UPSERT
            upsert_sql = self._convert_insert_to_upsert(sql)
            # Intelligently translate SQL dialect
            translated_sql = self._translate_sql_dialect(upsert_sql)
            # Intelligently convert all parameter sets
            converted_params_list = [
                self._convert_parameters_for_db(params)
                for params in parameters_list
            ]

            async with self.cursor() as cur:
                await cur.executemany(translated_sql, converted_params_list)
                # Return detached cursor to prevent "connection released" errors
                return cur.detach()

        return AsyncContextCursor(_executemany_impl())

    async def executescript(self, sql_script: str):
        """
        Execute multiple SQL statements (compatibility with aiosqlite).

        Args:
            sql_script: Multiple SQL statements separated by semicolons
        """
        # Split on semicolons and execute each statement
        statements = [s.strip() for s in sql_script.split(";") if s.strip()]
        async with self.cursor() as cur:
            for statement in statements:
                await cur.execute(statement)

    async def begin(self):
        """Start a transaction explicitly"""
        if self._in_transaction:
            logger.warning("Already in transaction, creating savepoint")
            await self._create_savepoint()
            return

        async with self._connection_lock:
            if not self._current_connection:
                # Acquire connection for transaction
                self._current_connection = await self.adapter.connection().__aenter__()

            if self.is_cloud:
                # PostgreSQL: Start transaction
                await self._current_connection.execute("BEGIN")

            self._in_transaction = True
            logger.debug("Transaction started")

    async def commit(self):
        """
        Commit current transaction.
        For Cloud SQL (PostgreSQL): Explicit COMMIT
        For SQLite: Auto-commit mode, this is a no-op
        """
        if not self._in_transaction:
            # Not in explicit transaction, likely auto-commit mode
            return

        async with self._connection_lock:
            try:
                if self.is_cloud and self._current_connection:
                    # PostgreSQL: Explicit commit
                    await self._current_connection.execute("COMMIT")
                    logger.debug("Transaction committed")

                self._in_transaction = False
                self._transaction_savepoint = None

                # Release connection back to pool
                if self._current_connection:
                    await self._release_connection()

            except Exception as e:
                logger.error(f"Error committing transaction: {e}")
                await self.rollback()
                raise

    async def rollback(self):
        """
        Rollback current transaction.
        """
        if not self._in_transaction:
            logger.warning("No active transaction to rollback")
            return

        async with self._connection_lock:
            try:
                if self.is_cloud and self._current_connection:
                    if self._transaction_savepoint:
                        # Rollback to savepoint
                        await self._current_connection.execute(
                            f"ROLLBACK TO SAVEPOINT {self._transaction_savepoint}"
                        )
                        logger.debug(f"Rolled back to savepoint {self._transaction_savepoint}")
                        self._transaction_savepoint = None
                    else:
                        # Full rollback
                        await self._current_connection.execute("ROLLBACK")
                        logger.debug("Transaction rolled back")
                        self._in_transaction = False

                # Release connection
                if not self._transaction_savepoint and self._current_connection:
                    await self._release_connection()

            except Exception as e:
                logger.error(f"Error rolling back transaction: {e}")
                # Force release connection
                await self._release_connection()
                raise

    async def _create_savepoint(self):
        """Create a savepoint for nested transactions"""
        if not self.is_cloud:
            return  # SQLite handles this differently

        savepoint_name = f"sp_{int(time.time() * 1000000)}"
        if self._current_connection:
            await self._current_connection.execute(f"SAVEPOINT {savepoint_name}")
            self._transaction_savepoint = savepoint_name
            logger.debug(f"Created savepoint {savepoint_name}")

    async def _release_connection(self):
        """Release transaction connection back to pool"""
        if self._current_connection:
            try:
                # Exit the context manager for the connection
                await self._current_connection.__aexit__(None, None, None)
            except Exception as e:
                logger.error(f"Error releasing connection: {e}")
            finally:
                self._current_connection = None
                self._in_transaction = False

    @asynccontextmanager
    async def transaction(self):
        """
        Context manager for automatic transaction handling.

        Usage:
            async with conn.transaction():
                await conn.execute("INSERT ...")
                await conn.execute("UPDATE ...")
            # Auto-commits on success, rolls back on exception
        """
        await self.begin()
        try:
            yield self
            await self.commit()
        except Exception:
            await self.rollback()
            raise

    async def close(self):
        """Close connection and release all resources"""
        if self._closed:
            return

        async with self._connection_lock:
            # Rollback any pending transaction
            if self._in_transaction:
                await self.rollback()

            # Release connection
            if self._current_connection:
                await self._release_connection()

            self._closed = True
            logger.debug("Connection wrapper closed")

    async def __aenter__(self):
        """Async context manager entry"""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit"""
        if exc_type is not None and self._in_transaction:
            # Exception occurred, rollback
            await self.rollback()
        await self.close()
        return False


class JARVISLearningDatabase:
    """
    The operator's voiceprint store: speaker profiles and voice samples over
    async SQLite (with its column reconciliation and the hybrid voice sync).
    Opening it first retires any of the old learning system's tables into the
    cold archive (``backend.intelligence.learning_archive``).
    """

    def __init__(self, db_path: Optional[Path] = None, config: Optional[Dict] = None):
        """Initialize the advanced learning database"""
        # Configuration with defaults
        self.config = config or {}

        # Set up paths
        self.db_dir = db_path or _state_dirs().data_dir / "learning"
        # Owner-only: it holds voice samples and what the user said (live
        # 2026-11-28 it was 0755/0644, readable by every account on the Mac).
        _private_dir(self.db_dir)

        self.sqlite_path = self.db_dir / "jarvis_learning.db"

        # Async SQLite connection (will be initialized in async context)
        # Type is Optional during __init__ but guaranteed non-None after initialize()
        self.db: Union[aiosqlite.Connection, "DatabaseConnectionWrapper", None] = None  # type: ignore[assignment]
        # v117.0: Use LazyAsyncLock - thread-safe, works in background threads without event loop
        self._db_lock = LazyAsyncLock()

        # Initialization flag to prevent multiple initializations
        self._initialized = False
        # Set by get_learning_database() for process-wide singleton ownership.
        # When true, callers must close via close_learning_database() so one
        # component cannot tear down shared state used by others.
        self._singleton_managed = False
        self._direct_close_warning_emitted = False

        # Background task management for clean shutdown
        self._background_tasks: List[asyncio.Task] = []
        # v117.0: Use LazyAsyncEvent - thread-safe, works in background threads without event loop
        self._shutdown_event = LazyAsyncEvent()

        # Hybrid Sync System for voice biometrics
        self.hybrid_sync = None
        self._sync_enabled = self.config.get("enable_hybrid_sync", True)

        # Cloud Database Adapter for redundant Cloud SQL storage (v10.6)
        # Initialized lazily in initialize() for parallel voice sample storage
        self.cloud_adapter: Optional["CloudDatabaseAdapter"] = None
        self._cloud_adapter_enabled = self.config.get("enable_cloud_adapter", True)

        logger.info(f"Advanced JARVIS Learning Database initializing at {self.db_dir}")

    def _schedule_background_task(self, name: str, coro: "Awaitable[Any]") -> None:
        """
        Track non-critical initialization work as managed background tasks.

        Fast startup paths should never block on optional subsystems.
        """
        task = asyncio.create_task(coro, name=name)
        self._background_tasks.append(task)

        def _on_done(done_task: asyncio.Task) -> None:
            if done_task in self._background_tasks:
                self._background_tasks.remove(done_task)
            try:
                done_task.result()
            except asyncio.CancelledError:
                logger.debug(f"[LearningDB] Background task cancelled: {name}")
            except Exception as bg_err:
                logger.warning(f"[LearningDB] Background task failed ({name}): {bg_err}")

        task.add_done_callback(_on_done)

    async def initialize(self, fast_mode: bool = False):
        """
        Async initialization - call this after creating instance.

        Args:
            fast_mode: If True, use parallel initialization with SQLite-first strategy
                      for faster startup. Cloud SQL migration happens in background.

        v118.0: Added fast_mode for parallel initialization to reduce startup time
        from 30+ seconds to ~5 seconds for voice biometric use cases.
        """
        # Prevent multiple initializations
        if self._initialized:
            logger.debug("Database already initialized, skipping re-initialization")
            return

        start_time = time.time()

        # The store's owner cleans it before reading a profile from it:
        # impossible acoustic values are removed (snapshot first, one
        # transaction, every voiceprint verified intact -- else undone), so
        # nothing below loads them.
        try:
            from backend.voice.voice_profile_sanitizer import sanitize_at_boot
        except ImportError:  # pragma: no cover
            from voice.voice_profile_sanitizer import sanitize_at_boot  # type: ignore
        await sanitize_at_boot(self.sqlite_path)
        # The file holds the voiceprint and nothing else: the learning
        # system's other tables go to the cold archive before the connection
        # opens -- also when the sanitizer just restored a snapshot that held
        # them (backend.intelligence.learning_archive).
        from backend.intelligence.learning_archive import retire
        await asyncio.to_thread(retire, self.sqlite_path)

        if fast_mode:
            # FAST MODE: Parallel initialization with SQLite-first strategy
            # This enables ~5s startup instead of 30+ seconds
            await self._initialize_fast_mode()
        else:
            # STANDARD MODE: Sequential initialization (original behavior)
            await self._initialize_standard_mode()

        elapsed = (time.time() - start_time) * 1000
        init_mode = "fast" if fast_mode else "standard"
        logger.info(f"✅ Advanced Learning Database initialized ({init_mode} mode, {elapsed:.0f}ms)")
        logger.info(f"   Hybrid Sync: {self._sync_enabled}")
        logger.info(f"   Background tasks: {len(self._background_tasks)} started")

    async def _initialize_fast_mode(self):
        """
        v118.0: Fast parallel initialization for voice biometric startup.

        Strategy:
        1. Use SQLite immediately (always available, no network)
        2. Run hybrid sync in parallel
        3. Start Cloud SQL migration in background (non-blocking)
        4. Start background tasks

        This reduces startup from 30+ seconds to ~5 seconds while maintaining
        full functionality through background enhancement.
        """
        # Phase 1: SQLite first (always works, fast, local-only)
        logger.info("🚀 Fast mode: SQLite-first initialization...")
        self.db = await create_sqlite_connection(str(self.sqlite_path))
        await self._ensure_schema_created()

        # Optional subsystems initialize in managed background tasks: they
        # enhance capability without delaying readiness.
        if self._sync_enabled:
            self._schedule_background_task(
                "learning-db-hybrid-sync-init",
                self._init_hybrid_sync(),
            )

        if self._cloud_adapter_enabled and CLOUD_ADAPTER_AVAILABLE:
            self._schedule_background_task(
                "learning-db-cloud-sql-upgrade",
                self._background_cloud_sql_upgrade(),
            )

        self._initialized = True

    async def _initialize_standard_mode(self):
        """Standard sequential initialization (original behavior)."""
        # Initialize async SQLite
        try:
            await self._init_sqlite()
        except Exception as init_error:
            if _is_connection_drop_error(init_error):
                logger.warning(
                    "[LearningDB] Cloud-backed schema initialization failed due transient "
                    "connection drop; retrying with local SQLite fallback",
                    exc_info=True,
                )
                try:
                    if self.db:
                        await self.db.close()
                except Exception as close_error:
                    logger.debug(f"[LearningDB] Cloud connection cleanup during fallback failed: {close_error}")

                self.db = None
                await self._init_sqlite(allow_cloud=False)
            else:
                raise

        # Initialize Cloud Database Adapter for redundant Cloud SQL storage (v10.6)
        # This enables parallel writes to both local SQLite and Cloud SQL for voice samples
        if self._cloud_adapter_enabled and CLOUD_ADAPTER_AVAILABLE:
            await self._init_cloud_adapter()

        # Initialize hybrid sync system for voice biometrics
        if self._sync_enabled:
            await self._init_hybrid_sync()

        self._initialized = True

    async def _create_full_schema(self, db=None, reconcile: bool = True) -> None:
        """Create every table and index (CREATE ... IF NOT EXISTS: idempotent).

        One schema for both init modes. Fast mode used to create only
        `goals`, so on a fresh install every other table (conversation
        memory, preferences, action metrics, display patterns) was missing
        until a Cloud SQL upgrade that never comes on a local-first host.

        ``db`` defaults to this instance's connection; the reconciler passes
        an in-memory connection to obtain the canonical shape of each table.
        """
        db = db if db is not None else self._ensure_db_initialized()
        # Check if using Cloud SQL (PostgreSQL) or SQLite
        is_cloud = isinstance(db, DatabaseConnectionWrapper) and db.is_cloud

        # Helper function to generate auto-increment syntax
        def auto_increment(column_name: str, col_type: str = "INTEGER") -> str:
            """Generate auto-increment primary key syntax for current database"""
            if is_cloud:
                # PostgreSQL uses SERIAL or BIGSERIAL
                serial_type = "BIGSERIAL" if col_type == "BIGINT" else "SERIAL"
                return f"{column_name} {serial_type} PRIMARY KEY"
            else:
                # SQLite uses AUTOINCREMENT
                return f"{column_name} {col_type} PRIMARY KEY AUTOINCREMENT"

        # Helper function to generate boolean default syntax
        def bool_default(value: int) -> str:
            """Generate boolean default syntax for current database"""
            if is_cloud:
                # PostgreSQL uses TRUE/FALSE
                return "TRUE" if value else "FALSE"
            else:
                # SQLite uses 1/0
                return str(value)

        # Helper function to generate binary data type
        def blob_type() -> str:
            """Generate binary data type for current database"""
            if is_cloud:
                # PostgreSQL uses BYTEA
                return "BYTEA"
            else:
                # SQLite uses BLOB
                return "BLOB"

        async with db.cursor() as cursor:
            # NOTE: WAL mode and other PRAGMA settings are now configured in
            # create_sqlite_connection() for consistent concurrency handling.
            # Setting busy_timeout there ensures all connections wait properly.

            # The voiceprint, and nothing else (2026-11-15): the learning
            # system's other tables are retired into the cold archive when
            # the database opens (backend.intelligence.learning_archive).
            # Speaker/Voiceprint recognition (the operator)
            # 🔬 BEAST MODE: Comprehensive biometric features for multi-modal verification
            await cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS speaker_profiles (
                    {auto_increment('speaker_id')},
                    speaker_name TEXT NOT NULL UNIQUE,
                    voiceprint_embedding {blob_type()},
                    embedding_dimension INTEGER,
                    total_samples INTEGER DEFAULT 0,

                    -- Legacy features (kept for backward compatibility)
                    average_pitch_hz REAL,
                    speech_rate_wpm REAL,
                    accent_profile TEXT,
                    common_phrases JSON,
                    vocabulary_preferences JSON,
                    pronunciation_patterns JSON,

                    -- 🎵 Advanced Pitch Features (fundamental frequency)
                    pitch_mean_hz REAL,
                    pitch_std_hz REAL,
                    pitch_range_hz REAL,
                    pitch_min_hz REAL,
                    pitch_max_hz REAL,

                    -- 🎼 Formant Features (vocal tract resonances)
                    formant_f1_hz REAL,
                    formant_f1_std REAL,
                    formant_f2_hz REAL,
                    formant_f2_std REAL,
                    formant_f3_hz REAL,
                    formant_f3_std REAL,
                    formant_f4_hz REAL,
                    formant_f4_std REAL,

                    -- 📊 Spectral Features (frequency distribution)
                    spectral_centroid_hz REAL,
                    spectral_centroid_std REAL,
                    spectral_rolloff_hz REAL,
                    spectral_rolloff_std REAL,
                    spectral_flux REAL,
                    spectral_flux_std REAL,
                    spectral_entropy REAL,
                    spectral_entropy_std REAL,
                    spectral_flatness REAL,
                    spectral_bandwidth_hz REAL,

                    -- ⏱️ Temporal Features (speaking patterns)
                    speaking_rate_wpm REAL,
                    speaking_rate_std REAL,
                    pause_ratio REAL,
                    pause_ratio_std REAL,
                    syllable_rate REAL,
                    articulation_rate REAL,

                    -- 🎚️ Energy Features (loudness patterns)
                    energy_mean REAL,
                    energy_std REAL,
                    energy_dynamic_range_db REAL,

                    -- 🔊 Voice Quality Features (vocal cord characteristics)
                    jitter_percent REAL,
                    jitter_std REAL,
                    shimmer_percent REAL,
                    shimmer_std REAL,
                    harmonic_to_noise_ratio_db REAL,
                    hnr_std REAL,

                    -- 📈 Statistical Features (variance and covariance)
                    feature_covariance_matrix {blob_type()},
                    feature_statistics JSON,

                    -- 🎯 Quality Metrics
                    enrollment_quality_score REAL,
                    feature_extraction_version TEXT DEFAULT 'v1.0',
                    recognition_confidence REAL DEFAULT 0.0,

                    -- 🔐 Security
                    is_primary_user BOOLEAN DEFAULT {bool_default(0)},
                    security_level TEXT DEFAULT 'standard',
                    verification_count INTEGER DEFAULT 0,
                    successful_verifications INTEGER DEFAULT 0,
                    failed_verifications INTEGER DEFAULT 0,

                    -- 📅 Timestamps
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_verified TIMESTAMP
                )
            """
            )

            # Create index for speaker_profiles
            await cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_speaker_name ON speaker_profiles(speaker_name)
            """
            )

            # Voice samples for speaker training (the operator's voice patterns)
            await cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS voice_samples (
                    {auto_increment('sample_id')},
                    speaker_id INTEGER NOT NULL,
                    audio_hash TEXT NOT NULL,
                    audio_data {blob_type()},
                    audio_fingerprint {blob_type()},
                    mfcc_features {blob_type()},
                    duration_ms REAL NOT NULL,
                    transcription TEXT,
                    pitch_mean REAL,
                    pitch_std REAL,
                    energy_mean REAL,
                    recording_timestamp TIMESTAMP NOT NULL,
                    quality_score REAL,
                    background_noise REAL,
                    used_for_training BOOLEAN DEFAULT {bool_default(1)},
                    FOREIGN KEY (speaker_id) REFERENCES speaker_profiles(speaker_id)
                )
            """
            )

            # Create indexes for voice_samples
            await cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_speaker ON voice_samples(speaker_id)
            """
            )
            await cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_quality ON voice_samples(quality_score)
            """
            )

        await db.commit()
        if reconcile and not is_cloud:
            await self._reconcile_sqlite_columns(db)
        logger.info("SQLite database initialized with enhanced async schema")

    @staticmethod
    async def _sqlite_columns(db, table: str) -> Dict[str, tuple]:
        """``{name: (type, notnull, default, pk)}`` for one table, from PRAGMA."""
        cursor = await db.execute(f'PRAGMA table_info("{table}")')
        rows = await cursor.fetchall()
        return {row[1]: (row[2], row[3], row[4], row[5]) for row in rows}

    async def _reconcile_sqlite_columns(self, db) -> None:
        """Add the canonical columns an existing table lacks.

        ``CREATE TABLE IF NOT EXISTS`` never changes a table that is already
        there, and this file is shared: ``HybridDatabaseSync`` defaults to the
        same path and creates a narrower ``speaker_profiles`` first when it
        boots first, after which every profile read fails on a missing column.
        The canonical shape is not restated here; it is read back from the
        schema above, built once in memory, so the two cannot drift.

        Only additive: rows and existing columns are never touched. A column
        SQLite cannot add in place (primary key, NOT NULL with no default,
        non-constant default) is reported, not forced.
        """
        canonical = await create_sqlite_connection(":memory:")
        try:
            await self._create_full_schema(canonical, reconcile=False)
            cursor = await canonical.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
            tables = [row[0] for row in await cursor.fetchall()]
            added = 0
            for table in tables:
                have = await self._sqlite_columns(db, table)
                if not have:
                    continue
                for name, (col_type, notnull, default, pk) in (
                    await self._sqlite_columns(canonical, table)
                ).items():
                    if name in have:
                        continue
                    clause = f'"{name}" {col_type}'.rstrip()
                    if notnull:
                        clause += " NOT NULL"
                    if default is not None:
                        clause += f" DEFAULT {default}"
                    if pk:
                        logger.warning(
                            f"[LearningDB] {table}.{name} is a key column and cannot be added in place"
                        )
                        continue
                    try:
                        await db.execute(f'ALTER TABLE "{table}" ADD COLUMN {clause}')
                        added += 1
                    except Exception as e:
                        logger.warning(f"[LearningDB] Cannot add {table}.{name} in place: {e}")
            if added:
                await db.commit()
                logger.info(f"[LearningDB] Reconciled {added} missing column(s) into existing tables")
        finally:
            await canonical.close()

    async def _ensure_schema_created(self):
        """Ensure the database schema exists (fast mode: local SQLite)."""
        await self._create_full_schema()

    async def _background_cloud_sql_upgrade(self):
        """
        v118.0: Background task to upgrade from SQLite to Cloud SQL.

        This runs after fast startup is complete, attempting to connect to
        Cloud SQL and sync data. If successful, future operations use Cloud SQL.
        """
        try:
            from backend.intelligence.cloud_sql_connection_manager import database_config_path
        except ImportError:  # pragma: no cover
            from intelligence.cloud_sql_connection_manager import database_config_path  # type: ignore
        if await asyncio.to_thread(database_config_path) is None:
            return                 # local-only by declaration: there is nothing to upgrade to
        try:
            logger.info("☁️  Background: Attempting Cloud SQL connection upgrade...")

            # Try to get Cloud SQL adapter with timeout
            adapter = await asyncio.wait_for(
                get_database_adapter(),
                timeout=30.0  # Longer timeout OK since we're in background
            )

            if adapter.is_cloud:
                # Store reference to cloud adapter for dual-write
                self.cloud_adapter = adapter
                logger.info("☁️  Background: Cloud SQL upgrade successful - dual-write enabled")

                # Optionally sync recent SQLite data to Cloud SQL here
                # await self._sync_sqlite_to_cloud()
            else:
                logger.debug("☁️  Background: Cloud SQL not configured, staying on SQLite")

        except asyncio.TimeoutError:
            logger.debug("☁️  Background: Cloud SQL connection timed out - continuing with SQLite")
        except Exception as e:
            logger.debug(f"☁️  Background: Cloud SQL upgrade failed: {e}")

    def _ensure_db_initialized(self) -> Union[aiosqlite.Connection, "DatabaseConnectionWrapper"]:
        """Assert that database is initialized and return it with proper type."""
        assert self.db is not None, "Database not initialized. Call initialize() first."
        return self.db

    async def _init_sqlite(self, allow_cloud: bool = True):
        """Initialize async database (SQLite or Cloud SQL) with enhanced schema and timeout protection"""
        # Try to use Cloud SQL if available (with timeout protection)
        if allow_cloud and CLOUD_ADAPTER_AVAILABLE:
            try:
                # CRITICAL FIX: Add timeout protection to prevent infinite hangs
                # If Cloud SQL proxy isn't running, this will timeout and fallback to SQLite
                adapter = await asyncio.wait_for(
                    get_database_adapter(),
                    timeout=15.0  # 15 second timeout for database adapter initialization
                )

                if adapter.is_cloud:
                    logger.info("☁️  Using Cloud SQL (PostgreSQL)")
                    self.db = DatabaseConnectionWrapper(adapter)
                else:
                    logger.info("📂 Using SQLite (Cloud SQL not configured)")
                    # Use centralized connection factory with proper concurrency settings
                    self.db = await create_sqlite_connection(str(self.sqlite_path))

            except asyncio.TimeoutError:
                # v109.2: Timeout during startup is expected - use INFO not WARNING
                logger.info(
                    "⏱️  Cloud SQL adapter initialization timeout (15s exceeded)\n"
                    "   → Falling back to local SQLite (proxy may still be starting)"
                )
                # Use centralized connection factory with proper concurrency settings
                self.db = await create_sqlite_connection(str(self.sqlite_path))

            except Exception as e:
                # v109.2: Cloud SQL failures during startup are expected
                logger.info(f"ℹ️  Cloud SQL adapter not ready: {e}")
                logger.info("📂 Falling back to SQLite")
                # Use centralized connection factory with proper concurrency settings
                self.db = await create_sqlite_connection(str(self.sqlite_path))
        else:
            logger.info("📂 Using SQLite (Cloud adapter not available)")
            # Use centralized connection factory with proper concurrency settings
            self.db = await create_sqlite_connection(str(self.sqlite_path))

        await self._create_full_schema()


    async def _init_hybrid_sync(self):
        """
        Initialize hybrid database sync for voice biometrics.

        v119.0: Added timeout protection to prevent startup hangs.
        Uses configurable HYBRID_SYNC_INIT_TIMEOUT (default 15s) to ensure
        fast startup while allowing Cloud SQL and Redis to init in background.
        """
        # v119.0: Configurable timeout to prevent startup hangs
        # Default: 25s - must be > sum of inner timeouts (SQLite 5s + CloudSQL 10s + Redis 5s + FAISS 5s)
        # and < VoiceBio enterprise timeout (45s default)
        init_timeout = float(os.getenv("HYBRID_SYNC_INIT_TIMEOUT", "25.0"))

        try:
            from intelligence.hybrid_database_sync import HybridDatabaseSync
            import json

            # Load CloudSQL config, from where this host declares it (the shared
            # answer); a host that declares none syncs nothing, by design.
            # v124.0: Wrap file I/O in asyncio.to_thread to prevent blocking event loop
            from intelligence.cloud_sql_connection_manager import database_config_path

            def _load_gcp_config_sync():
                """Sync file I/O - runs in thread pool."""
                config_path = database_config_path()
                if config_path is None:
                    return None
                with open(config_path, 'r') as f:
                    return json.load(f)

            gcp_config = await asyncio.to_thread(_load_gcp_config_sync)
            if gcp_config is None:
                logger.info("Cloud SQL is not configured on this host — hybrid sync off, SQLite only")
                self._sync_enabled = False
                return

            cloudsql_config = gcp_config.get("cloud_sql", {})

            # Initialize ADVANCED hybrid sync V2.0 with Phase 2 features
            sqlite_sync_path = self.db_dir / "voice_biometrics_sync.db"
            self.hybrid_sync = HybridDatabaseSync.get_instance(
                sqlite_path=sqlite_sync_path,
                cloudsql_config=cloudsql_config,
                sync_interval_seconds=30,
                max_retry_attempts=5,
                batch_size=50,
                max_connections=3,  # 🚀 Reduced from 10 to prevent exhaustion
                enable_faiss_cache=True,  # 🚀 Sub-millisecond FAISS cache
                enable_prometheus=True,  # 🚀 Phase 2: Prometheus metrics on port 9090
                enable_redis=True,  # 🚀 Phase 2: Redis distributed metrics
                enable_ml_prefetch=True,  # 🚀 Phase 2: ML-based predictive cache warming
                prometheus_port=9090,
                redis_url="redis://localhost:6379"
            )

            # v241.1: initialize() now returns fast (SQLite-only critical path).
            # Cloud services (CloudSQL, Redis, FAISS, Prometheus) init in background.
            # The 25s outer timeout is kept as a safety net for the SQLite init
            # (which has its own 10s inner timeout), not for cloud services.
            try:
                await asyncio.wait_for(
                    self.hybrid_sync.initialize(),
                    timeout=init_timeout
                )
                if self.hybrid_sync.sqlite_conn is not None:
                    logger.info("Hybrid sync V2.0 enabled — SQLite ready, cloud services initializing")
                else:
                    logger.info(
                        "Hybrid sync V2.0 enabled — SQLite initializing in background, "
                        "cloud services deferred"
                    )
            except asyncio.TimeoutError:
                logger.warning(f"Hybrid sync init timed out after {init_timeout}s")
                logger.info("   SQLite operational - Cloud SQL/Redis will retry in background")
                return

            logger.info(f"   Local: {sqlite_sync_path}")
            logger.info(f"   Cloud: {cloudsql_config.get('instance_name', 'unknown')}")

        except Exception as e:
            logger.warning(f"⚠️  Hybrid sync initialization failed: {e}")
            logger.info("   Continuing with standard database access")
            self.hybrid_sync = None
            self._sync_enabled = False


    async def _init_cloud_adapter(self):
        """
        Initialize Cloud Database Adapter for redundant Cloud SQL storage (v10.6).

        This enables parallel writes to both local SQLite and Cloud SQL for voice samples,
        providing redundancy and enabling multi-device access to voice biometric data.

        Features:
        - Timeout protection (15s) to prevent hangs if Cloud SQL proxy isn't running
        - Graceful fallback to SQLite-only if Cloud SQL unavailable
        - Smart detection of Cloud SQL vs SQLite configuration
        - Configuration-driven behavior (no hardcoding)
        - Comprehensive error handling with detailed logging
        - Async initialization for non-blocking startup

        If initialization fails, self.cloud_adapter remains None and all voice sample
        writes will fall back to local SQLite only (existing behavior).
        """
        try:
            logger.info("🔧 Initializing Cloud Database Adapter for redundant voice storage...")

            # STEP 1: Create CloudDatabaseAdapter instance
            # This reads configuration from environment variables and config files
            try:
                cloud_config = DatabaseConfig()

                # Log configuration status (for debugging)
                logger.info(
                    f"   Database config: type={cloud_config.db_type}, "
                    f"cloud_sql={cloud_config.use_cloud_sql}"
                )

                # Create adapter instance
                self.cloud_adapter = CloudDatabaseAdapter(config=cloud_config)

            except Exception as config_error:
                logger.warning(
                    f"⚠️  Failed to create Cloud Database Adapter config: {config_error}\n"
                    f"   → Falling back to SQLite-only storage"
                )
                self.cloud_adapter = None
                return

            # STEP 2: Initialize the adapter with timeout protection
            # This prevents infinite hangs if Cloud SQL proxy isn't running
            try:
                logger.info("   Initializing adapter (15s timeout)...")
                await asyncio.wait_for(
                    self.cloud_adapter.initialize(),
                    timeout=15.0  # 15 second timeout
                )

            except asyncio.TimeoutError:
                # v109.2: Timeout during startup is expected - use INFO
                logger.info(
                    "⏱️  Cloud Database Adapter initialization timeout (15s exceeded)\n"
                    "   Cloud SQL proxy may still be starting.\n"
                    "   → Falling back to SQLite-only storage"
                )
                self.cloud_adapter = None
                return

            except Exception as init_error:
                # v109.2: Cloud SQL failures during startup are expected
                logger.info(
                    f"ℹ️  Cloud Database Adapter not ready: {init_error}\n"
                    f"   → Falling back to SQLite-only storage"
                )
                self.cloud_adapter = None
                return

            # STEP 3: Verify the adapter is actually using Cloud SQL
            # If it fell back to SQLite, we don't need it (we already have self.db)
            if not self.cloud_adapter.is_cloud:
                logger.info(
                    "📂 Cloud Database Adapter is using SQLite (not Cloud SQL)\n"
                    "   → Using local self.db for all storage (no redundancy needed)"
                )
                self.cloud_adapter = None
                return

            # STEP 4: Success! We have a working Cloud SQL adapter
            logger.info(
                "✅ Cloud Database Adapter initialized successfully\n"
                "   → Voice samples will be written to BOTH:\n"
                "      • Local SQLite (fast, always available)\n"
                "      • Cloud SQL (redundant, multi-device accessible)"
            )

        except Exception as e:
            # Catch-all: Any unexpected error should not crash initialization
            logger.error(
                f"❌ Unexpected error in Cloud Database Adapter initialization: {e}\n"
                f"   → Falling back to SQLite-only storage"
            )
            self.cloud_adapter = None

    # ==================== Goal Management (Async + Cached) ====================


    # ==================== Action Tracking (Async + Metrics) ====================


    # ==================== Database Helpers ====================

    @property
    def _is_cloud_db(self) -> bool:
        """v259.0: Check if using Cloud SQL (PostgreSQL) backend."""
        return isinstance(self.db, DatabaseConnectionWrapper) and self.db.is_cloud

    # ==================== Conversation History & Learning ====================


    # ==================== Voice Recognition & Speaker Learning ====================


    # ==========================================================================
    # INVALID SPEAKER NAMES - These should NEVER create profiles
    # ==========================================================================
    INVALID_SPEAKER_NAMES = frozenset({
        'unknown', 'test', 'placeholder', 'anonymous', 'guest',
        'none', 'null', 'undefined', '', ' ',
    })

    def _may_name_a_profile(self, speaker_name: str) -> bool:
        """Whether a speaker name may create a profile: not empty, not a
        placeholder (INVALID_SPEAKER_NAMES), at least two characters."""
        if not speaker_name or not speaker_name.strip():
            logger.warning(f"⚠️ Rejected empty speaker name - not creating profile")
            return False
        if speaker_name.strip().lower() in self.INVALID_SPEAKER_NAMES:
            logger.debug(
                f"🚫 Rejected invalid speaker name '{speaker_name}' - "
                "not creating profile for placeholder names"
            )
            return False
        if len(speaker_name.strip()) < 2:
            logger.warning(f"⚠️ Rejected speaker name '{speaker_name}' - too short")
            return False
        return True

    async def get_or_create_speaker_profile(self, speaker_name: Optional[str] = None) -> int:
        """
        Get or create speaker profile for voice recognition.
        The operator is the primary user.

        VALIDATION: Rejects invalid/placeholder speaker names to prevent
        garbage profiles from being created in the database.
        """
        speaker_name = owner_full_name(speaker_name)  # the owner unless a name was given
        if not self._may_name_a_profile(speaker_name):
            return -1

        try:
            db = self._ensure_db_initialized()
            # Check if using Cloud SQL (PostgreSQL) or SQLite
            is_cloud = isinstance(db, DatabaseConnectionWrapper) and db.is_cloud

            async with db.cursor() as cursor:
                # Check if profile exists
                if is_cloud:
                    await cursor.execute(
                        "SELECT speaker_id FROM speaker_profiles WHERE speaker_name = %s",
                        (speaker_name,),
                    )
                else:
                    await cursor.execute(
                        "SELECT speaker_id FROM speaker_profiles WHERE speaker_name = ?",
                        (speaker_name,),
                    )
                row = await cursor.fetchone()

                if row:
                    return row["speaker_id"] if isinstance(row, dict) else row[0]

                # Create new profile
                if is_cloud:
                    await cursor.execute(
                        "INSERT INTO speaker_profiles (speaker_name) VALUES (%s) RETURNING speaker_id",
                        (speaker_name,),
                    )
                    row = await cursor.fetchone()
                    speaker_id = row["speaker_id"] if isinstance(row, dict) else row[0]
                else:
                    await cursor.execute(
                        "INSERT INTO speaker_profiles (speaker_name) VALUES (?)",
                        (speaker_name,),
                    )
                    speaker_id = cursor.lastrowid

                await db.commit()

                logger.info(f"👤 Created speaker profile for {speaker_name} (ID: {speaker_id})")

                return speaker_id

        except Exception as e:
            logger.error(f"Failed to get/create speaker profile: {e}")
            return -1

    async def cleanup_invalid_speaker_profiles(self) -> Dict[str, Any]:
        """
        Remove invalid/placeholder speaker profiles from the database.

        This cleans up profiles like 'unknown', 'test', etc. that were
        accidentally created and have no valid embedding.

        Returns:
            Dict with cleanup results
        """
        result = {
            'cleaned_profiles': [],
            'errors': [],
            'total_removed': 0,
        }

        try:
            db = self._ensure_db_initialized()
            is_cloud = isinstance(db, DatabaseConnectionWrapper) and db.is_cloud

            async with db.cursor() as cursor:
                # Find invalid profiles (no embedding or invalid name)
                invalid_names_list = list(self.INVALID_SPEAKER_NAMES)

                if is_cloud:
                    # PostgreSQL: Find profiles with invalid names OR missing embeddings
                    placeholders = ', '.join(['%s'] * len(invalid_names_list))
                    await cursor.execute(f"""
                        SELECT speaker_id, speaker_name, voiceprint_embedding IS NULL as missing_embedding
                        FROM speaker_profiles
                        WHERE LOWER(speaker_name) IN ({placeholders})
                           OR voiceprint_embedding IS NULL
                    """, invalid_names_list)
                else:
                    # SQLite
                    placeholders = ', '.join(['?'] * len(invalid_names_list))
                    await cursor.execute(f"""
                        SELECT speaker_id, speaker_name, voiceprint_embedding IS NULL as missing_embedding
                        FROM speaker_profiles
                        WHERE LOWER(speaker_name) IN ({placeholders})
                           OR voiceprint_embedding IS NULL
                    """, invalid_names_list)

                invalid_profiles = await cursor.fetchall()

                for profile in invalid_profiles:
                    speaker_id = profile[0] if isinstance(profile, (list, tuple)) else profile['speaker_id']
                    speaker_name = profile[1] if isinstance(profile, (list, tuple)) else profile['speaker_name']
                    missing_embedding = profile[2] if isinstance(profile, (list, tuple)) else profile['missing_embedding']

                    # Don't delete primary users even if embedding is temporarily missing
                    # Check is_primary_user flag dynamically
                    if is_cloud:
                        await cursor.execute(
                            "SELECT is_primary_user FROM speaker_profiles WHERE speaker_id = %s",
                            (speaker_id,)
                        )
                    else:
                        await cursor.execute(
                            "SELECT is_primary_user FROM speaker_profiles WHERE speaker_id = ?",
                            (speaker_id,)
                        )
                    primary_check = await cursor.fetchone()
                    is_primary = primary_check and (
                        primary_check.get('is_primary_user', False) if isinstance(primary_check, dict)
                        else primary_check[0]
                    )

                    if is_primary:
                        logger.info(f"⚠️ Skipping cleanup of primary user profile: {speaker_name}")
                        continue

                    try:
                        # Delete associated voice samples first
                        if is_cloud:
                            await cursor.execute(
                                "DELETE FROM voice_samples WHERE speaker_id = %s",
                                (speaker_id,)
                            )
                            await cursor.execute(
                                "DELETE FROM speaker_profiles WHERE speaker_id = %s",
                                (speaker_id,)
                            )
                        else:
                            await cursor.execute(
                                "DELETE FROM voice_samples WHERE speaker_id = ?",
                                (speaker_id,)
                            )
                            await cursor.execute(
                                "DELETE FROM speaker_profiles WHERE speaker_id = ?",
                                (speaker_id,)
                            )

                        reason = "invalid name" if speaker_name.lower() in self.INVALID_SPEAKER_NAMES else "missing embedding"
                        result['cleaned_profiles'].append({
                            'speaker_id': speaker_id,
                            'speaker_name': speaker_name,
                            'reason': reason,
                        })
                        result['total_removed'] += 1

                        logger.info(f"🧹 Cleaned up invalid profile: {speaker_name} ({reason})")

                    except Exception as e:
                        result['errors'].append(f"Failed to delete {speaker_name}: {e}")
                        logger.error(f"Failed to cleanup profile {speaker_name}: {e}")

                await db.commit()

            logger.info(f"✅ Profile cleanup complete: {result['total_removed']} removed")
            return result

        except Exception as e:
            logger.error(f"Failed to cleanup invalid profiles: {e}")
            result['errors'].append(str(e))
            return result

    async def record_voice_sample(
        self,
        speaker_name: str,
        audio_data: bytes,
        transcription: str,
        audio_duration_ms: float,
        quality_score: float = 1.0,
        *,
        keep_audio: bool = False,
    ) -> int:
        """
        Record voice sample for speaker training (the operator's voiceprint).
        Collects acoustic features for voice recognition and adaptation.
        The audio and the transcription are kept only for an enrollment
        (*keep_audio*, ``kept_voice_sample``); the features always are.
        """
        try:
            import hashlib

            speaker_id = await self.get_or_create_speaker_profile(speaker_name)

            if speaker_id == -1:
                logger.error(f"Failed to get/create speaker profile for {speaker_name}")
                return -1

            audio_hash = hashlib.sha256(audio_data).hexdigest()[:16]
            stored_audio, stored_words = kept_voice_sample(audio_data, transcription, keep_audio=keep_audio)

            # Extract acoustic features via pure vectorized DSP (soundfile + scipy + numpy).
            # Zero librosa/numba imports: immune to NUMBA_DISABLE_JIT=1 (which crashes
            # numba.guvectorize inside librosa.piptrack with AttributeError: 'function'
            # object has no attribute 'get_call_template' after holding the GIL).
            mfcc_features = None
            pitch_mean = None
            pitch_std = None
            energy_mean = None

            try:
                import asyncio
                mfcc_features, pitch_mean, pitch_std, energy_mean = await asyncio.to_thread(
                    extract_acoustic_features_from_bytes,
                    audio_data,
                )
                if pitch_mean is not None and energy_mean is not None:
                    logger.debug(
                        f"🎵 Extracted acoustic features: pitch={pitch_mean:.1f}Hz, energy={energy_mean:.3f}"
                    )
            except Exception as e:
                logger.warning(f"Failed to extract acoustic features: {e}")

            # Store to BOTH SQLite and Cloud SQL for synchronization

            # 1. Store to database (SQLite or Cloud SQL)
            async with self.db.cursor() as cursor:

                # Check if we're using PostgreSQL (Cloud SQL) or SQLite
                if isinstance(self.db, DatabaseConnectionWrapper):
                    # PostgreSQL - use RETURNING clause with proper placeholders
                    await cursor.execute(
                        """
                        INSERT INTO voice_samples
                        (speaker_id, audio_hash, audio_data, mfcc_features, duration_ms, transcription,
                         pitch_mean, pitch_std, energy_mean, recording_timestamp, quality_score)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING sample_id
                    """,
                        (
                            speaker_id,
                            audio_hash,
                            stored_audio,  # an enrollment's audio only (kept_voice_sample)
                            mfcc_features,
                            audio_duration_ms,
                            stored_words,
                            pitch_mean,
                            pitch_std,
                            energy_mean,
                            datetime.now(),
                            quality_score,
                        ),
                    )
                    row = await cursor.fetchone()
                    if row:
                        # Row might be dict-like or tuple
                        sample_id = row['sample_id'] if hasattr(row, '__getitem__') and 'sample_id' in row else row[0]
                    else:
                        sample_id = None
                else:
                    # SQLite - use ? placeholders without RETURNING
                    await cursor.execute(
                        """
                        INSERT INTO voice_samples
                        (speaker_id, audio_hash, audio_data, mfcc_features, duration_ms, transcription,
                         pitch_mean, pitch_std, energy_mean, recording_timestamp, quality_score)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                        (
                            speaker_id,
                            audio_hash,
                            stored_audio,  # an enrollment's audio only (kept_voice_sample)
                            mfcc_features,
                            audio_duration_ms,
                            stored_words,
                            pitch_mean,
                            pitch_std,
                            energy_mean,
                            datetime.now(),
                            quality_score,
                        ),
                    )
                    sample_id = cursor.lastrowid

                # Update speaker profile stats
                await cursor.execute(
                    """
                    UPDATE speaker_profiles
                    SET total_samples = total_samples + 1,
                        average_pitch_hz = COALESCE(
                            (average_pitch_hz * total_samples + ?) / (total_samples + 1),
                            ?
                        ),
                        last_updated = ?
                    WHERE speaker_id = ?
                """,
                    (pitch_mean, pitch_mean, datetime.now(), speaker_id),
                )

                await self.db.commit()

            # 2. ALSO store to Cloud SQL (persistent storage)
            if hasattr(self, 'adapter') and self.adapter:
                try:
                    # PostgreSQL uses $1, $2 placeholders and BYTEA for binary data
                    cloud_query = """
                        INSERT INTO voice_samples
                        (speaker_id, audio_hash, audio_data, mfcc_features, duration_ms,
                         transcription, pitch_mean, pitch_std, energy_mean,
                         recording_timestamp, quality_score, sample_rate)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                        RETURNING sample_id
                    """

                    result = await self.adapter.fetch(
                        cloud_query,
                        speaker_id,
                        audio_hash,
                        audio_data,  # PostgreSQL will handle BYTEA conversion
                        mfcc_features if mfcc_features else None,
                        int(audio_duration_ms) if audio_duration_ms else 0,
                        transcription or '',
                        pitch_mean,
                        pitch_std,
                        energy_mean,
                        datetime.now(),
                        float(quality_score) if quality_score else 0.0,
                        16000  # Default sample rate
                    )

                    if result:
                        cloud_sample_id = result[0]['sample_id']
                        logger.info(f"✅ Voice sample stored to Cloud SQL (ID: {cloud_sample_id})")

                except Exception as e:
                    logger.error(f"Failed to store voice sample to Cloud SQL: {e}")
                    # Continue - don't fail if Cloud SQL fails, SQLite is the backup

            logger.debug(f"🎤 Recorded voice sample {sample_id} for {speaker_name}")

            return sample_id

        except Exception as e:
            logger.error(f"Failed to record voice sample: {e}")
            return -1

    async def get_voice_samples_for_speaker(self, speaker_id: int, limit: int = 10) -> list:
        """
        Retrieve stored voice samples for a speaker.
        Tries Cloud SQL first (persistent), falls back to SQLite if needed.

        Args:
            speaker_id: Database ID of the speaker
            limit: Maximum number of samples to retrieve

        Returns:
            List of sample dictionaries with audio_data and metadata
        """
        samples = []

        # Try Cloud SQL first (it has the persistent data)
        # Check if we have a DatabaseConnectionWrapper which contains the adapter
        if hasattr(self.db, 'adapter') and self.db.adapter:
            print(f"DEBUG: Trying Cloud SQL for speaker {speaker_id}, limit {limit}")
            try:
                cloud_query = """
                    SELECT sample_id, audio_data, transcription
                    FROM voice_samples
                    WHERE speaker_id = $1 AND audio_data IS NOT NULL
                    ORDER BY sample_id DESC
                    LIMIT $2
                """

                # Use the adapter's connection to fetch data
                async with self.db.adapter.connection() as conn:
                    rows = await conn.fetch(cloud_query, speaker_id, limit)
                print(f"DEBUG: Cloud SQL returned {len(rows)} rows")

                for row in rows:
                    samples.append({
                        "sample_id": row["sample_id"],
                        "audio_data": row["audio_data"],  # BYTEA from PostgreSQL
                        "transcription": row["transcription"],
                        # Add defaults for compatibility
                        "sample_rate": 16000,  # Default sample rate
                        "quality_score": 0.8,  # Default quality
                    })

                if samples:
                    logger.info(f"✅ Retrieved {len(samples)} voice samples from Cloud SQL for speaker {speaker_id}")
                    return samples

            except Exception as e:
                logger.warning(f"Failed to retrieve voice samples for speaker {speaker_id}: {e}")
                print(f"Failed to retrieve voice samples for speaker {speaker_id}: {e}")

        # Fallback to SQLite if Cloud SQL fails or no samples found
        try:
            async with self.db.cursor() as cursor:
                await cursor.execute(
                    """
                    SELECT audio_hash, audio_data, mfcc_features, duration_ms, transcription,
                           pitch_mean, pitch_std, energy_mean, recording_timestamp,
                           quality_score
                    FROM voice_samples
                    WHERE speaker_id = ?
                    ORDER BY quality_score DESC, recording_timestamp DESC
                    LIMIT ?
                    """,
                    (speaker_id, limit),
                )

                rows = await cursor.fetchall()

                # Return samples with raw audio data for embedding reconstruction
                for row in rows:
                    samples.append({
                        "audio_hash": row[0],
                        "audio_data": row[1],  # Raw audio bytes for reconstruction
                        "mfcc_features": row[2],
                        "duration_ms": row[3],
                        "transcription": row[4],
                        "pitch_mean": row[5],
                        "pitch_std": row[6],
                        "energy_mean": row[7],
                        "recording_timestamp": row[8],
                        "quality_score": row[9],
                    })

                if samples:
                    logger.info(f"Retrieved {len(samples)} voice samples from SQLite for speaker {speaker_id}")

        except Exception as e:
            logger.error(f"Failed to retrieve voice samples for speaker {speaker_id}: {e}")

        return samples


    # ==================== Pattern Learning (ML-Powered) ====================


    # ==================== Display Patterns (Enhanced) ====================


    # ==================== User Preferences (Enhanced) ====================


    # ==================== Analytics & Metrics ====================


    # ==================== Maintenance & Optimization ====================


    # ==================== Utility Methods ====================


    # ========================================================================
    # PHASE 3: BEHAVIORAL LEARNING METHODS
    # ========================================================================


    # Behavioral Query Methods


    async def get_all_speaker_profiles(self) -> List[Dict]:
        """
        Get all speaker profiles from database for speaker recognition.

        Returns list of profile dicts with embeddings and metadata.
        INCLUDES: All acoustic features for BEAST MODE verification.
        """
        try:
            # Guard against uninitialized database
            if not self.db:
                logger.warning("Database not initialized yet - returning empty profiles")
                return []

            async def _query_profiles():
                async with self.db.cursor() as cursor:
                    await cursor.execute(
                        """
                        SELECT speaker_id, speaker_name, voiceprint_embedding,
                               total_samples, average_pitch_hz, recognition_confidence,
                               is_primary_user, security_level, created_at, last_updated,
                               -- BEAST MODE: Acoustic features
                               pitch_mean_hz, pitch_std_hz, pitch_range_hz, pitch_min_hz, pitch_max_hz,
                               formant_f1_hz, formant_f1_std, formant_f2_hz, formant_f2_std,
                               formant_f3_hz, formant_f3_std, formant_f4_hz, formant_f4_std,
                               spectral_centroid_hz, spectral_centroid_std, spectral_rolloff_hz, spectral_rolloff_std,
                               spectral_flux, spectral_flux_std, spectral_entropy, spectral_entropy_std,
                               spectral_flatness, spectral_bandwidth_hz,
                               speaking_rate_wpm, speaking_rate_std, pause_ratio, pause_ratio_std,
                               syllable_rate, articulation_rate,
                               energy_mean, energy_std, energy_dynamic_range_db,
                               jitter_percent, jitter_std, shimmer_percent, shimmer_std,
                               harmonic_to_noise_ratio_db, hnr_std,
                               feature_covariance_matrix, feature_statistics,
                               enrollment_quality_score, feature_extraction_version,
                               embedding_dimension
                        FROM speaker_profiles
                    """
                    )
                    return await cursor.fetchall()

            try:
                rows = await _query_profiles()
            except RuntimeError as runtime_error:
                if "connection is closed" not in str(runtime_error).lower():
                    raise

                logger.warning(
                    "[LearningDB] Speaker profile query hit closed connection; "
                    "refreshing singleton and retrying once"
                )
                refreshed_db = await get_learning_database()
                if refreshed_db is not self:
                    return await refreshed_db.get_all_speaker_profiles()
                rows = await _query_profiles()

            # v116.0: Moved from INFO to DEBUG to reduce log noise
            logger.debug(f"Got {len(rows) if rows else 0} speaker profile rows")
            logger.debug(
                f"Type of rows: {type(rows)}, Type of first row: {type(rows[0]) if rows else 'empty'}"
            )

            if rows and len(rows) > 0:
                logger.debug(f"First row content: {rows[0]}")
                logger.debug(
                    f"First row keys: {list(rows[0].keys()) if hasattr(rows[0], 'keys') else 'no keys'}"
                )

            profiles = []
            for raw_row in rows:
                # Convert sqlite3.Row to dict for .get() support
                row = _row_to_dict(raw_row)
                profile = {
                    "speaker_id": row.get("speaker_id"),
                    "speaker_name": row.get("speaker_name"),
                    "voiceprint_embedding": row.get("voiceprint_embedding"),
                    "total_samples": row.get("total_samples"),
                    "average_pitch_hz": row.get("average_pitch_hz"),
                    "recognition_confidence": row.get("recognition_confidence"),
                    "is_primary_user": bool(row.get("is_primary_user", False)),
                    "security_level": row.get("security_level") or "standard",
                    "created_at": row.get("created_at"),
                    "last_updated": row.get("last_updated"),
                    "embedding_dimension": row.get("embedding_dimension"),
                    "updated_at": row.get("last_updated"),  # Map last_updated to updated_at for compatibility
                    "enrollment_quality_score": row.get("enrollment_quality_score"),
                    "feature_extraction_version": row.get("feature_extraction_version"),

                    # BEAST MODE: Add all acoustic features
                    "pitch_mean_hz": row.get("pitch_mean_hz"),
                    "pitch_std_hz": row.get("pitch_std_hz"),
                    "pitch_range_hz": row.get("pitch_range_hz"),
                    "pitch_min_hz": row.get("pitch_min_hz"),
                    "pitch_max_hz": row.get("pitch_max_hz"),

                    "formant_f1_hz": row.get("formant_f1_hz"),
                    "formant_f1_std": row.get("formant_f1_std"),
                    "formant_f2_hz": row.get("formant_f2_hz"),
                    "formant_f2_std": row.get("formant_f2_std"),
                    "formant_f3_hz": row.get("formant_f3_hz"),
                    "formant_f3_std": row.get("formant_f3_std"),
                    "formant_f4_hz": row.get("formant_f4_hz"),
                    "formant_f4_std": row.get("formant_f4_std"),

                    "spectral_centroid_hz": row.get("spectral_centroid_hz"),
                    "spectral_centroid_std": row.get("spectral_centroid_std"),
                    "spectral_rolloff_hz": row.get("spectral_rolloff_hz"),
                    "spectral_rolloff_std": row.get("spectral_rolloff_std"),
                    "spectral_flux": row.get("spectral_flux"),
                    "spectral_flux_std": row.get("spectral_flux_std"),
                    "spectral_entropy": row.get("spectral_entropy"),
                    "spectral_entropy_std": row.get("spectral_entropy_std"),
                    "spectral_flatness": row.get("spectral_flatness"),
                    "spectral_bandwidth_hz": row.get("spectral_bandwidth_hz"),

                    "speaking_rate_wpm": row.get("speaking_rate_wpm"),
                    "speaking_rate_std": row.get("speaking_rate_std"),
                    "pause_ratio": row.get("pause_ratio"),
                    "pause_ratio_std": row.get("pause_ratio_std"),
                    "syllable_rate": row.get("syllable_rate"),
                    "articulation_rate": row.get("articulation_rate"),

                    "energy_mean": row.get("energy_mean"),
                    "energy_std": row.get("energy_std"),
                    "energy_dynamic_range_db": row.get("energy_dynamic_range_db"),

                    "jitter_percent": row.get("jitter_percent"),
                    "jitter_std": row.get("jitter_std"),
                    "shimmer_percent": row.get("shimmer_percent"),
                    "shimmer_std": row.get("shimmer_std"),
                    "harmonic_to_noise_ratio_db": row.get("harmonic_to_noise_ratio_db"),
                    "hnr_std": row.get("hnr_std"),

                    "feature_covariance_matrix": row.get("feature_covariance_matrix"),
                    "feature_statistics": row.get("feature_statistics"),
                    }

                # Add compatibility mappings for components expecting different field names
                profile["name"] = profile["speaker_name"]  # Map speaker_name -> name
                profile["embedding"] = profile["voiceprint_embedding"]  # Map voiceprint_embedding -> embedding

                # Convert embedding to list if it's bytes
                if profile["embedding"] and isinstance(profile["embedding"], (bytes, memoryview)):
                    import numpy as np
                    # Convert bytes to numpy array (assuming float32)
                    try:
                        embedding_array = np.frombuffer(profile["embedding"], dtype=np.float32)

                        # CRITICAL: Validate for NaN/Inf values before using embedding
                        # NaN values can occur from:
                        # - Corrupted audio during enrollment
                        # - Failed ML model inference
                        # - Database corruption
                        # - Previous bugs in embedding extraction
                        if not np.all(np.isfinite(embedding_array)):
                            nan_count = np.sum(np.isnan(embedding_array))
                            inf_count = np.sum(np.isinf(embedding_array))
                            logger.error(
                                f"❌ Profile '{profile['speaker_name']}' contains INVALID embedding! "
                                f"NaN values: {nan_count}, Inf values: {inf_count}. "
                                f"Profile will be SKIPPED - re-enrollment required."
                            )
                            profile["embedding"] = None
                            profile["voiceprint_embedding"] = None  # Mark as invalid
                            continue

                        # Validate embedding dimension (ECAPA-TDNN produces 192 dims)
                        expected_dims = profile.get("embedding_dimension", 192)
                        if len(embedding_array) != expected_dims and len(embedding_array) not in (192, 256, 512):
                            logger.warning(
                                f"⚠️ Profile '{profile['speaker_name']}' has unexpected embedding dimension: "
                                f"{len(embedding_array)} (expected {expected_dims})"
                            )

                        profile["embedding"] = embedding_array.tolist()
                    except Exception as e:
                        logger.warning(f"Could not convert embedding for {profile['speaker_name']}: {e}")
                        profile["embedding"] = None

                # Check if this is a valid profile with embedding
                has_embedding = profile.get("voiceprint_embedding") is not None

                # Log if acoustic features are present
                has_acoustic = any([
                    profile.get("pitch_mean_hz"),
                    profile.get("formant_f1_hz"),
                    profile.get("spectral_centroid_hz")
                ])

                # Skip profiles without embeddings (they're useless for recognition)
                if not has_embedding:
                    logger.debug(f"⏭️  Skipping profile '{profile['speaker_name']}' - no embedding (incomplete enrollment)")
                    continue

                # THE READ GATE. Acoustic columns are validated against the
                # biological bounds on their way OUT of the store, and anything
                # impossible is returned as NULL.
                #
                # This sits here, at the one seam every stored profile crosses
                # to reach the verifier, because the poison already on disk was
                # written by four different code paths over months and a gate on
                # any one writer would leave the other three. It is a read-side
                # complement to the extractor gates, not a substitute: the
                # extractors stop new fabrications being created, this stops
                # existing ones being reasoned from, and the boot-time
                # sanitiser (`voice_profile_sanitizer`) removes them for good.
                #
                # Measured on this machine 2026-08-06: formant_f1_hz = 42.9,
                # formant_f2_hz = 80.03, speaking_rate_wpm = 420.0, all read
                # back and compared against the operator's live voice.
                dropped = _sanitize_profile_acoustics(profile)
                if dropped:
                    # Said once per profile and values per process: the same
                    # stored values are read on every load (five times in one
                    # boot, 2026-11-14), and the gate handles them each time.
                    _said_key = (profile.get('speaker_name'), tuple(dropped))
                    logger.log(
                        logging.DEBUG if _said_key in _IMPOSSIBLE_VALUES_SAID else logging.WARNING,
                        "🧪 Profile '%s': %d stored acoustic value(s) are "
                        "biologically impossible and were read as NULL — %s. "
                        "Re-enrolment will replace them.",
                        profile.get('speaker_name'), len(dropped),
                        "; ".join(dropped),
                    )
                    _IMPOSSIBLE_VALUES_SAID.add(_said_key)
                    # Recompute: a profile whose only "acoustic features" were
                    # the impossible ones has none, and must not be logged as
                    # enhanced.
                    has_acoustic = any([
                        profile.get("pitch_mean_hz"),
                        profile.get("formant_f1_hz"),
                        profile.get("spectral_centroid_hz"),
                    ])

                if has_acoustic:
                    logger.debug(f"✅ Profile '{profile['speaker_name']}' has enhanced acoustic features")
                else:
                    # Acoustic features are optional enhancements - only log at debug level
                    # The voiceprint embedding is the primary authentication method
                    # Acoustic features (pitch, formants, spectral) add extra verification
                    speaker_name_lower = profile['speaker_name'].lower()
                    if speaker_name_lower not in ('unknown', 'test', 'placeholder', ''):
                        # Log at INFO level (not WARNING) since profile is still functional
                        # Acoustic features enhance accuracy but aren't required
                        logger.debug(
                            f"ℹ️  Profile '{profile['speaker_name']}' uses voiceprint authentication "
                            f"(acoustic features available after next enrollment)"
                        )

                profiles.append(profile)

            # v83.0: Sync profiles with acoustic features to SQLite cache
            # This ensures SQLite has the latest data when Cloud SQL becomes unavailable
            if profiles and isinstance(self.db, DatabaseConnectionWrapper):
                _task = asyncio.create_task(
                    self._sync_profiles_to_sqlite_cache(profiles),
                    name="learning-db-sync-profiles-cache",
                )
                self._background_tasks.append(_task)
                _task.add_done_callback(lambda t: self._background_tasks.remove(t) if t in self._background_tasks else None)

            return profiles

        except Exception as e:
            logger.error(f"Failed to get speaker profiles: {e}", exc_info=True)
            return []

    async def _sync_profiles_to_sqlite_cache(self, profiles: List[Dict]) -> None:
        """
        v83.0: Sync speaker profiles with acoustic features to SQLite cache.

        This ensures SQLite has the latest acoustic features from Cloud SQL,
        providing a fallback when Cloud SQL becomes unavailable.

        Called automatically after loading profiles from Cloud SQL.
        """
        try:
            # Connect to SQLite directly (bypassing DatabaseConnectionWrapper)
            sqlite_path = self.db_dir / "jarvis_learning.db"

            async with aiosqlite_safe.connect(str(sqlite_path)) as sqlite_conn:
                synced_count = 0

                for profile in profiles:
                    try:
                        speaker_id = profile.get("speaker_id")
                        speaker_name = profile.get("speaker_name")

                        if not speaker_id or not speaker_name:
                            continue

                        # Check if any acoustic features need syncing
                        has_acoustic = any([
                            profile.get("pitch_mean_hz"),
                            profile.get("formant_f1_hz"),
                            profile.get("spectral_centroid_hz")
                        ])

                        if not has_acoustic:
                            continue

                        # Update SQLite with acoustic features
                        await sqlite_conn.execute("""
                            UPDATE speaker_profiles SET
                                pitch_mean_hz = ?,
                                pitch_std_hz = ?,
                                pitch_range_hz = ?,
                                pitch_min_hz = ?,
                                pitch_max_hz = ?,
                                formant_f1_hz = ?,
                                formant_f1_std = ?,
                                formant_f2_hz = ?,
                                formant_f2_std = ?,
                                formant_f3_hz = ?,
                                formant_f3_std = ?,
                                formant_f4_hz = ?,
                                formant_f4_std = ?,
                                spectral_centroid_hz = ?,
                                spectral_centroid_std = ?,
                                spectral_rolloff_hz = ?,
                                spectral_rolloff_std = ?,
                                spectral_flux = ?,
                                spectral_flux_std = ?,
                                spectral_entropy = ?,
                                spectral_entropy_std = ?,
                                spectral_flatness = ?,
                                spectral_bandwidth_hz = ?,
                                speaking_rate_wpm = ?,
                                speaking_rate_std = ?,
                                pause_ratio = ?,
                                pause_ratio_std = ?,
                                syllable_rate = ?,
                                articulation_rate = ?,
                                energy_mean = ?,
                                energy_std = ?,
                                energy_dynamic_range_db = ?,
                                jitter_percent = ?,
                                jitter_std = ?,
                                shimmer_percent = ?,
                                shimmer_std = ?,
                                harmonic_to_noise_ratio_db = ?,
                                hnr_std = ?,
                                last_updated = CURRENT_TIMESTAMP
                            WHERE speaker_name = ?
                        """, (
                            profile.get("pitch_mean_hz"),
                            profile.get("pitch_std_hz"),
                            profile.get("pitch_range_hz"),
                            profile.get("pitch_min_hz"),
                            profile.get("pitch_max_hz"),
                            profile.get("formant_f1_hz"),
                            profile.get("formant_f1_std"),
                            profile.get("formant_f2_hz"),
                            profile.get("formant_f2_std"),
                            profile.get("formant_f3_hz"),
                            profile.get("formant_f3_std"),
                            profile.get("formant_f4_hz"),
                            profile.get("formant_f4_std"),
                            profile.get("spectral_centroid_hz"),
                            profile.get("spectral_centroid_std"),
                            profile.get("spectral_rolloff_hz"),
                            profile.get("spectral_rolloff_std"),
                            profile.get("spectral_flux"),
                            profile.get("spectral_flux_std"),
                            profile.get("spectral_entropy"),
                            profile.get("spectral_entropy_std"),
                            profile.get("spectral_flatness"),
                            profile.get("spectral_bandwidth_hz"),
                            profile.get("speaking_rate_wpm"),
                            profile.get("speaking_rate_std"),
                            profile.get("pause_ratio"),
                            profile.get("pause_ratio_std"),
                            profile.get("syllable_rate"),
                            profile.get("articulation_rate"),
                            profile.get("energy_mean"),
                            profile.get("energy_std"),
                            profile.get("energy_dynamic_range_db"),
                            profile.get("jitter_percent"),
                            profile.get("jitter_std"),
                            profile.get("shimmer_percent"),
                            profile.get("shimmer_std"),
                            profile.get("harmonic_to_noise_ratio_db"),
                            profile.get("hnr_std"),
                            speaker_name
                        ))

                        synced_count += 1

                    except Exception as profile_error:
                        logger.debug(f"[v83.0] SQLite sync error for {speaker_name}: {profile_error}")
                        continue

                await sqlite_conn.commit()

                if synced_count > 0:
                    logger.info(f"[v83.0] ✅ Synced {synced_count} profile(s) acoustic features to SQLite cache")

        except Exception as e:
            # Non-critical: Log but don't fail profile loading
            logger.debug(f"[v83.0] SQLite cache sync error (non-critical): {e}")

    async def store_voice_sample(
        self,
        speaker_name: str,
        audio_data: bytes,
        embedding: Optional[np.ndarray] = None,
        confidence: float = 0.0,
        verified: bool = False,
        command: Optional[str] = None,
        transcription: Optional[str] = None,
        environment_type: Optional[str] = None,
        quality_score: Optional[float] = None,
        metadata: Optional[Dict] = None,
        *,
        keep_audio: bool = False,
    ) -> int:
        """
        Store voice sample for continuous learning with RLHF support.
        The audio, the command and the transcription are kept only for an
        enrollment (*keep_audio*, ``kept_voice_sample``).

        Args:
            speaker_name: Speaker identifier
            audio_data: Raw audio bytes
            embedding: Optional pre-computed embedding
            confidence: Verification confidence score
            verified: Whether verification succeeded
            command: Command spoken (if any)
            transcription: Speech transcription
            environment_type: Environment (quiet, noisy, etc)
            quality_score: Audio quality score
            metadata: Additional metadata

        Returns:
            sample_id of stored sample
        """
        try:
            # Store in both SQLite and CloudSQL for redundancy
            embedding_bytes = embedding.tobytes() if embedding is not None else None
            stored_audio, stored_words = kept_voice_sample(audio_data, transcription, keep_audio=keep_audio)
            stored_command = command if keep_audio else None

            # CloudSQL storage
            if self.cloud_adapter:
                async with self.cloud_adapter.get_connection() as conn:
                    async with conn.cursor() as cursor:
                        await cursor.execute(
                            """
                            INSERT INTO voice_samples (
                                speaker_name, audio_data, embedding,
                                verification_confidence, verification_result,
                                command, transcription, environment_type,
                                quality_score, timestamp, metadata
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), %s)
                            RETURNING sample_id
                            """,
                            (
                                speaker_name, stored_audio, embedding_bytes,
                                confidence, verified, stored_command, stored_words,
                                environment_type, quality_score,
                                json.dumps(metadata) if metadata else None
                            )
                        )
                        sample_id = (await cursor.fetchone())[0]
                        await conn.commit()

            # Local SQLite storage
            #
            # TWO DATABASES, TWO `voice_samples` SCHEMAS, ONE INSERT
            # ------------------------------------------------------
            # The CloudSQL block above writes the CLOUD schema
            # (speaker_name, embedding, verification_confidence, ...) and is
            # correct for it. This block used to reuse that identical column
            # list against LOCAL SQLite, whose `voice_samples` is a different
            # table entirely -- created by this very module at the
            # `CREATE TABLE IF NOT EXISTS voice_samples` above:
            #
            #     speaker_id INTEGER NOT NULL, audio_hash TEXT NOT NULL,
            #     audio_data, audio_fingerprint, mfcc_features,
            #     duration_ms REAL NOT NULL, transcription, pitch_*, energy_mean,
            #     recording_timestamp TIMESTAMP NOT NULL, quality_score,
            #     background_noise, used_for_training
            #
            # Measured 2026-08-06 23:22:24::
            #
            #     Failed to store voice sample:
            #         table voice_samples has no column named speaker_name
            #
            # Not a missing migration: the canonical CREATE in this file has
            # never had `speaker_name` or `embedding`, and the live database
            # matches it exactly. The writer contradicted the schema its own
            # module defines. Migrating the table to match the cloud would
            # rewrite a table that is correct and populated; the INSERT is what
            # was wrong.
            #
            # The local schema keys on speaker_id with a foreign key into
            # speaker_profiles, so the name is resolved to an id here using the
            # same lookup the rest of this module uses.
            speaker_row = None
            if not self._is_cloud_db:
                async with self.db.execute(
                    "SELECT speaker_id FROM speaker_profiles WHERE speaker_name = ?",
                    (speaker_name,),
                ) as _sid_cursor:
                    speaker_row = await _sid_cursor.fetchone()

            if not self._is_cloud_db and speaker_row is None:
                # A sample with no owner cannot satisfy the foreign key, and
                # inventing a profile here would create an unenrolled speaker as
                # a side effect of storing telemetry.
                logger.warning(
                    "Voice sample not stored: no speaker_profiles row for %r "
                    "(the local schema keys samples by speaker_id)",
                    speaker_name,
                )
                return -1

            _speaker_id = speaker_row[0] if speaker_row else None

            # audio_hash and duration_ms are NOT NULL in the local schema.
            # Derived from the payload rather than defaulted, so a sample is
            # addressable by content and its duration is real.
            _audio_hash = hashlib.sha256(audio_data or b"").hexdigest()
            _duration_ms = float((metadata or {}).get("duration_ms") or 0.0)

            # `self.db` is not always SQLite: `_is_cloud_db` means this handle
            # speaks the CLOUD schema, and the local column list would be just
            # as wrong there as the cloud list was here. Each branch writes the
            # schema its own connection actually has -- that is the whole defect
            # being fixed, and hardcoding one shape for both would recreate it
            # pointing the other way.
            if self._is_cloud_db:
                _vs_sql = """
                    INSERT INTO voice_samples (
                        speaker_name, audio_data, embedding,
                        verification_confidence, verification_result,
                        command, transcription, environment_type,
                        quality_score, metadata
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING sample_id
                """
                _vs_params = (
                    speaker_name, stored_audio, embedding_bytes,
                    confidence, verified, stored_command, stored_words,
                    environment_type, quality_score,
                    json.dumps(metadata) if metadata else None,
                )
            else:
                _vs_sql = """
                    INSERT INTO voice_samples (
                        speaker_id, audio_hash, audio_data, duration_ms,
                        transcription, recording_timestamp, quality_score,
                        used_for_training
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """
                _vs_params = (
                    _speaker_id, _audio_hash, stored_audio, _duration_ms,
                    stored_words, datetime.now().isoformat(),
                    quality_score, 1 if verified else 0,
                )

            async with self.db.execute(
                _vs_sql,
                _vs_params
            ) as cursor:
                await self.db.commit()
                if self._is_cloud_db:
                    row = await cursor.fetchone()
                    local_sample_id = row[0] if row else None
                else:
                    local_sample_id = cursor.lastrowid

            logger.info(f"✅ Stored voice sample for {speaker_name} (confidence: {confidence:.2%}, verified: {verified})")

            # The voiceprint is not taught from here. It follows the owner's
            # voice through ONE pipeline (backend.voice_unlock.adaptive_enrollment,
            # ACE), fed by the voice gate from commands that proved the owner
            # spoke, live. A stored sample carries none of that evidence: the
            # "incremental learning" that used to run from here could only ever
            # be refused there, and failed first on a method this class never
            # had (21 times in the 2026-11-15 08:25 boot).

            return sample_id if self.cloud_adapter else local_sample_id

        except Exception as e:
            logger.error(f"Failed to store voice sample: {e}")
            return -1

    async def get_voice_samples_for_training(
        self, speaker_name: str, limit: int = 50, min_confidence: float = 0.1
    ) -> List[Dict]:
        """
        Retrieve voice samples for ML training with RAG

        Args:
            speaker_name: Speaker to get samples for
            limit: Maximum samples to retrieve
            min_confidence: Minimum confidence threshold

        Returns:
            List of voice samples with metadata
        """
        try:
            if self.cloud_adapter:
                # Use CloudSQL for production
                async with self.cloud_adapter.get_connection() as conn:
                    async with conn.cursor() as cursor:
                        await cursor.execute(
                            """
                            SELECT sample_id, audio_data, embedding, verification_confidence,
                                   verification_result, quality_score, timestamp, metadata
                            FROM voice_samples
                            WHERE speaker_name = %s
                              AND verification_confidence >= %s
                              AND used_for_training = FALSE
                            ORDER BY timestamp DESC
                            LIMIT %s
                            """,
                            (speaker_name, min_confidence, limit)
                        )

                        samples = []
                        for row in await cursor.fetchall():
                            samples.append({
                                'sample_id': row[0],
                                'audio_data': row[1],
                                'embedding': np.frombuffer(row[2]) if row[2] else None,
                                'confidence': row[3],
                                'verified': row[4],
                                'quality_score': row[5],
                                'timestamp': row[6],
                                'metadata': json.loads(row[7]) if row[7] else {}
                            })
                        return samples
            elif self._is_cloud_db:
                # This handle speaks the CLOUD schema (see store_voice_sample).
                async with self.db.execute(
                    """
                    SELECT sample_id, audio_data, embedding, verification_confidence,
                           verification_result, quality_score, timestamp, metadata
                    FROM voice_samples
                    WHERE speaker_name = ?
                      AND verification_confidence >= ?
                      AND used_for_training = 0
                    ORDER BY timestamp DESC
                    LIMIT ?
                    """,
                    (speaker_name, min_confidence, limit)
                ) as cursor:
                    samples = []
                    async for row in cursor:
                        samples.append({
                            'sample_id': row[0],
                            'audio_data': row[1],
                            'embedding': np.frombuffer(row[2]) if row[2] else None,
                            'confidence': row[3],
                            'verified': row[4],
                            'quality_score': row[5],
                            'timestamp': row[6],
                            'metadata': json.loads(row[7]) if row[7] else {}
                        })
                    return samples
            else:
                # LOCAL SQLite: its own `voice_samples` schema (the CREATE in
                # this module), read as store_voice_sample writes it -- keyed
                # by speaker_id through speaker_profiles, dated by
                # recording_timestamp, `verified` kept in used_for_training,
                # and no embedding or confidence stored. This used to reuse
                # the cloud column list and failed on every turn
                # (2026-11-14: "no such column: embedding"), as the writer
                # had until 2026-08-06. With no confidence stored, none is
                # filtered on: min_confidence applies where one exists.
                async with self.db.execute(
                    """
                    SELECT vs.sample_id, vs.audio_data, vs.used_for_training,
                           vs.quality_score, vs.recording_timestamp
                    FROM voice_samples vs
                    JOIN speaker_profiles sp ON sp.speaker_id = vs.speaker_id
                    WHERE sp.speaker_name = ?
                    ORDER BY vs.recording_timestamp DESC
                    LIMIT ?
                    """,
                    (speaker_name, limit)
                ) as cursor:
                    samples = []
                    async for row in cursor:
                        samples.append({
                            'sample_id': row[0],
                            'audio_data': row[1],
                            'embedding': None,
                            'confidence': None,
                            'verified': bool(row[2]),
                            'quality_score': row[3],
                            'timestamp': row[4],
                            'metadata': {}
                        })
                    return samples

        except Exception as e:
            logger.error(f"Failed to retrieve voice samples: {e}")
            return []

    async def apply_rlhf_feedback(
        self, sample_id: int, feedback_score: float, feedback_notes: Optional[str] = None
    ):
        """
        Apply Reinforcement Learning from Human Feedback

        Args:
            sample_id: Voice sample ID
            feedback_score: Human feedback score (0-1)
            feedback_notes: Optional feedback notes
        """
        try:
            if self.cloud_adapter:
                async with self.cloud_adapter.get_connection() as conn:
                    async with conn.cursor() as cursor:
                        await cursor.execute(
                            """
                            UPDATE voice_samples
                            SET feedback_score = %s, feedback_notes = %s
                            WHERE sample_id = %s
                            """,
                            (feedback_score, feedback_notes, sample_id)
                        )
                        await conn.commit()
            else:
                await self.db.execute(
                    """
                    UPDATE voice_samples
                    SET feedback_score = ?, feedback_notes = ?
                    WHERE sample_id = ?
                    """,
                    (feedback_score, feedback_notes, sample_id)
                )
                await self.db.commit()

            logger.info(f"✅ Applied RLHF feedback to sample {sample_id} (score: {feedback_score})")

        except Exception as e:
            logger.error(f"Failed to apply RLHF feedback: {e}")

    async def manage_sample_freshness(
        self, speaker_name: str, max_age_days: int = 30, target_sample_count: int = 100
    ) -> Dict:
        """
        Advanced sample freshness management system

        Automatically:
        - Ages out old samples
        - Balances sample distribution across time
        - Maintains optimal sample count
        - Ensures representation across different conditions

        Args:
            speaker_name: Speaker to manage samples for
            max_age_days: Maximum age before samples are considered stale
            target_sample_count: Target number of active samples to maintain

        Returns:
            Dict with freshness statistics and actions taken
        """
        try:
            from datetime import timedelta
            cutoff_date = datetime.now() - timedelta(days=max_age_days)

            stats = {
                'speaker_name': speaker_name,
                'total_samples': 0,
                'fresh_samples': 0,
                'stale_samples': 0,
                'samples_archived': 0,
                'samples_retained': 0,
                'freshness_score': 0.0,
                'actions': []
            }

            if self.cloud_adapter:
                async with self.cloud_adapter.get_connection() as conn:
                    async with conn.cursor() as cursor:
                        # Get all samples with freshness analysis
                        await cursor.execute(
                            """
                            SELECT
                                sample_id,
                                timestamp,
                                verification_confidence,
                                quality_score,
                                used_for_training,
                                EXTRACT(EPOCH FROM (NOW() - timestamp)) / 86400 as age_days
                            FROM voice_samples
                            WHERE speaker_name = %s
                            ORDER BY timestamp DESC
                            """,
                            (speaker_name,)
                        )

                        samples = await cursor.fetchall()
                        stats['total_samples'] = len(samples)

                        if not samples:
                            return stats

                        # Categorize samples by freshness
                        fresh = []
                        stale = []

                        for sample in samples:
                            sample_id, timestamp, confidence, quality, used, age_days = sample

                            if age_days <= max_age_days:
                                fresh.append({
                                    'id': sample_id,
                                    'age': age_days,
                                    'confidence': confidence or 0,
                                    'quality': quality or 0,
                                    'used': used,
                                    'score': (confidence or 0) * (quality or 0) / (1 + age_days/30)
                                })
                            else:
                                stale.append({
                                    'id': sample_id,
                                    'age': age_days,
                                    'used': used
                                })

                        stats['fresh_samples'] = len(fresh)
                        stats['stale_samples'] = len(stale)

                        # Calculate freshness score (0-1)
                        if samples:
                            avg_age = sum(s.get('age', 0) for s in fresh) / len(fresh) if fresh else max_age_days
                            stats['freshness_score'] = max(0, 1 - (avg_age / max_age_days))

                        # Strategy 1: Archive old, low-quality samples
                        if len(stale) > 0:
                            # Keep stale samples that were high quality for historical reference
                            stale_to_archive = [
                                s['id'] for s in stale
                                if not s['used']  # Archive unused stale samples
                            ][:50]  # Limit batch size

                            if stale_to_archive:
                                await cursor.execute(
                                    f"""
                                    UPDATE voice_samples
                                    SET metadata = jsonb_set(
                                        COALESCE(metadata, '{{}}')::jsonb,
                                        '{{archived}}',
                                        'true'::jsonb
                                    )
                                    WHERE sample_id IN ({','.join(['%s'] * len(stale_to_archive))})
                                    """,
                                    stale_to_archive
                                )
                                stats['samples_archived'] = len(stale_to_archive)
                                stats['actions'].append(f"Archived {len(stale_to_archive)} stale samples")

                        # Strategy 2: Maintain target count with best samples
                        if len(fresh) > target_sample_count:
                            # Sort by composite score (confidence * quality / age_factor)
                            fresh.sort(key=lambda x: x['score'], reverse=True)

                            # Keep top samples
                            samples_to_keep = [s['id'] for s in fresh[:target_sample_count]]
                            samples_to_archive = [s['id'] for s in fresh[target_sample_count:]]

                            if samples_to_archive:
                                await cursor.execute(
                                    f"""
                                    UPDATE voice_samples
                                    SET metadata = jsonb_set(
                                        COALESCE(metadata, '{{}}')::jsonb,
                                        '{{archived}}',
                                        'true'::jsonb
                                    )
                                    WHERE sample_id IN ({','.join(['%s'] * len(samples_to_archive))})
                                    """,
                                    samples_to_archive
                                )
                                stats['samples_archived'] += len(samples_to_archive)
                                stats['actions'].append(f"Archived {len(samples_to_archive)} excess samples")

                            stats['samples_retained'] = len(samples_to_keep)
                        else:
                            stats['samples_retained'] = len(fresh)

                        # Strategy 3: Identify need for refresh
                        if stats['freshness_score'] < 0.7:
                            stats['actions'].append(
                                f"RECOMMENDATION: Schedule enrollment refresh (freshness: {stats['freshness_score']:.1%})"
                            )

                        if stats['fresh_samples'] < 20:
                            stats['actions'].append(
                                f"WARNING: Low sample count ({stats['fresh_samples']}). Record more samples."
                            )

                        await conn.commit()

            logger.info(f"✅ Sample freshness managed for {speaker_name}: {stats['freshness_score']:.1%} fresh")
            return stats

        except Exception as e:
            logger.error(f"Sample freshness management failed: {e}")
            return {'error': str(e)}

    async def get_sample_freshness_report(self, speaker_name: str) -> Dict:
        """
        Generate comprehensive freshness report

        Returns:
            Detailed report on sample age distribution, quality, and recommendations
        """
        try:
            report = {
                'speaker_name': speaker_name,
                'report_timestamp': datetime.now().isoformat(),
                'age_distribution': {},
                'quality_distribution': {},
                'recommendations': [],
                'statistics': {}
            }

            if self.cloud_adapter:
                async with self.cloud_adapter.get_connection() as conn:
                    async with conn.cursor() as cursor:
                        # Age distribution
                        await cursor.execute(
                            """
                            SELECT
                                CASE
                                    WHEN EXTRACT(EPOCH FROM (NOW() - timestamp)) / 86400 <= 7 THEN '0-7 days'
                                    WHEN EXTRACT(EPOCH FROM (NOW() - timestamp)) / 86400 <= 14 THEN '8-14 days'
                                    WHEN EXTRACT(EPOCH FROM (NOW() - timestamp)) / 86400 <= 30 THEN '15-30 days'
                                    WHEN EXTRACT(EPOCH FROM (NOW() - timestamp)) / 86400 <= 60 THEN '31-60 days'
                                    ELSE '60+ days'
                                END as age_bracket,
                                COUNT(*) as count,
                                AVG(verification_confidence) as avg_confidence,
                                AVG(quality_score) as avg_quality
                            FROM voice_samples
                            WHERE speaker_name = %s
                            GROUP BY age_bracket
                            ORDER BY
                                CASE age_bracket
                                    WHEN '0-7 days' THEN 1
                                    WHEN '8-14 days' THEN 2
                                    WHEN '15-30 days' THEN 3
                                    WHEN '31-60 days' THEN 4
                                    ELSE 5
                                END
                            """,
                            (speaker_name,)
                        )

                        age_dist = await cursor.fetchall()
                        for bracket, count, avg_conf, avg_qual in age_dist:
                            report['age_distribution'][bracket] = {
                                'count': count,
                                'avg_confidence': float(avg_conf) if avg_conf else 0,
                                'avg_quality': float(avg_qual) if avg_qual else 0
                            }

                        # Generate recommendations
                        total_samples = sum(d['count'] for d in report['age_distribution'].values())
                        recent_samples = report['age_distribution'].get('0-7 days', {}).get('count', 0)

                        if recent_samples < total_samples * 0.3:
                            report['recommendations'].append({
                                'priority': 'HIGH',
                                'action': 'Record new samples',
                                'reason': f'Only {recent_samples}/{total_samples} samples are recent (< 7 days)'
                            })

                        old_samples = report['age_distribution'].get('60+ days', {}).get('count', 0)
                        if old_samples > total_samples * 0.5:
                            report['recommendations'].append({
                                'priority': 'MEDIUM',
                                'action': 'Archive old samples',
                                'reason': f'{old_samples} samples are > 60 days old'
                            })

                        if total_samples < 30:
                            report['recommendations'].append({
                                'priority': 'HIGH',
                                'action': 'Increase sample count',
                                'reason': f'Only {total_samples} total samples (target: 30-50)'
                            })

            return report

        except Exception as e:
            logger.error(f"Freshness report generation failed: {e}")
            return {'error': str(e)}

    async def update_speaker_embedding(
        self,
        speaker_id: int,
        embedding: bytes,
        confidence: float,
        is_primary_user: bool = False,
    ) -> bool:
        """
        Update speaker profile with voice embedding.

        Args:
            speaker_id: Speaker profile ID
            embedding: Voice embedding bytes (numpy array serialized)
            confidence: Recognition confidence (0.0-1.0)
            is_primary_user: Mark as device owner

        Returns:
            True if successful
        """
        try:
            # CRITICAL: Validate embedding for NaN/Inf BEFORE storing
            # This prevents corrupted embeddings from entering the database
            import numpy as np

            embedding_array = np.frombuffer(embedding, dtype=np.float32)

            if not np.all(np.isfinite(embedding_array)):
                nan_count = int(np.sum(np.isnan(embedding_array)))
                inf_count = int(np.sum(np.isinf(embedding_array)))
                logger.error(
                    f"❌ REJECTING embedding update for speaker_id={speaker_id}! "
                    f"Embedding contains invalid values: NaN={nan_count}, Inf={inf_count}. "
                    f"This could corrupt the speaker profile - storing BLOCKED."
                )
                return False

            # Validate embedding dimension
            if len(embedding_array) not in (192, 256, 512):
                logger.warning(
                    f"⚠️ Unusual embedding dimension {len(embedding_array)} for speaker_id={speaker_id}. "
                    f"Expected 192 (ECAPA-TDNN) or 256/512 (other models). Proceeding anyway."
                )

            async with self.db.cursor() as cursor:
                await cursor.execute(
                    """
                    UPDATE speaker_profiles
                    SET voiceprint_embedding = ?,
                        recognition_confidence = ?,
                        is_primary_user = ?,
                        security_level = ?,
                        last_updated = CURRENT_TIMESTAMP
                    WHERE speaker_id = ?
                """,
                    (
                        embedding,
                        confidence,
                        is_primary_user,  # PostgreSQL expects boolean, not int
                        "admin" if is_primary_user else "standard",
                        speaker_id,
                    ),
                )

                await self.db.commit()

                logger.info(
                    f"✅ Updated speaker embedding (ID: {speaker_id}, dim: {len(embedding_array)}, "
                    f"confidence: {confidence:.2f}, owner: {is_primary_user})"
                )

                return True

        except Exception as e:
            logger.error(f"Failed to update speaker embedding: {e}")
            return False

    async def close(self, force: bool = False):
        """Close database connections gracefully with timeout protection"""
        if self._singleton_managed and not force:
            if not self._direct_close_warning_emitted:
                logger.warning(
                    "Direct close() ignored on singleton learning database. "
                    "Use close_learning_database() to shut down the shared instance."
                )
                self._direct_close_warning_emitted = True
            return

        logger.info("🧹 Closing learning database...")

        # Signal shutdown to background tasks
        self._shutdown_event.set()

        # Cancel and wait for background tasks. The instance is process-wide
        # and may be closed from a loop other than the one that started them
        # (each test's asyncio.run, a restart): the shared helper awaits only
        # this loop's, cancels another live loop's there, and leaves a closed
        # loop's alone -- nothing can run them, and touching them raises.
        if self._background_tasks:
            from backend.core.owned_process import float_env
            from backend.core.safe_asyncio import cancel_tasks_safely
            logger.debug(f"   Canceling {len(self._background_tasks)} background tasks...")
            await cancel_tasks_safely(
                list(self._background_tasks),
                timeout=float_env("JARVIS_LEARNING_DB_CLOSE_TASKS_TIMEOUT_S", 2.0, minimum=0.001, log=logger),
            )

        # Close database connection
        if self.db:
            try:
                await asyncio.wait_for(self.db.close(), timeout=3.0)
                logger.debug("   ✓ Database connection closed")
            except asyncio.TimeoutError:
                logger.warning("   ⚠ Database close timeout")
            except Exception as e:
                logger.warning(f"   ⚠ Database close error: {e}")

        # Reset state — db must be None so callers see a closed connection
        self.db = None
        self._initialized = False
        self._background_tasks.clear()

        logger.info("✅ Learning database closed gracefully")


# Global instance with async initialization
try:
    from backend.core.process_stores import close_at_exit as _close_stores_at_exit
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.process_stores import close_at_exit as _close_stores_at_exit  # type: ignore[no-redef]

_db_instance = None
_db_lock = LazyAsyncLock()  # v100.1: Lazy initialization to avoid "no running event loop" error


async def _discard_instance(instance: Optional["JARVISLearningDatabase"]) -> None:
    """Close an instance the singleton is letting go -- unhealthy, never
    finished starting, or failed or cancelled part-way -- so its aiosqlite
    connection (a non-daemon thread) cannot outlive it. ``force``: an unforced
    close of a singleton-managed instance is ignored by design. Shielded, so a
    discard during a cancellation still finishes; NEVER raises.

    Before this, a start cancelled after ``initialize`` had opened the
    connection only forgot the instance (2026-11-19: every run of
    tests/voice/test_asr_context.py then waited at exit, forever, on that
    connection's thread -- nothing held a reference to close it)."""
    if instance is None:
        return
    try:
        await asyncio.shield(instance.close(force=True))
    except BaseException as exc:  # noqa: BLE001 -- discarding is best effort; the caller's error stands
        logger.debug("[LearningDB] discarded instance did not close: %s", exc)


async def _singleton_instance_has_healthy_connection(db_instance: "JARVISLearningDatabase") -> bool:
    """
    Validate that the singleton instance is initialized and can execute a basic query.

    This prevents returning a poisoned singleton that still has `_initialized=True`
    but whose underlying transport was closed (for example after a transient
    Cloud SQL reset or a partial shutdown/restart race).
    """
    if db_instance is None or not getattr(db_instance, "_initialized", False):
        return False

    db = getattr(db_instance, "db", None)
    if db is None:
        return False

    if isinstance(db, DatabaseConnectionWrapper) and getattr(db, "_closed", False):
        return False

    try:
        async def _ping():
            async with db.execute("SELECT 1") as cursor:
                await cursor.fetchone()

        await asyncio.wait_for(_ping(), timeout=2.0)
        return True
    except Exception as health_error:
        if _is_connection_drop_error(health_error):
            logger.warning(
                "[LearningDB] Singleton health check detected closed/broken connection; "
                "forcing singleton rebuild"
            )
            return False
        else:
            # Non-connection errors during a lightweight probe (lock contention,
            # transient timeout, circuit breaker noise) should not force a full
            # singleton teardown.
            logger.debug(f"[LearningDB] Singleton health probe inconclusive: {health_error}")
            return True


def local_first_enabled(env=None) -> bool:
    """Is local SQLite authoritative for startup? Default TRUE. NEVER raises.

    Extracted so the decision can be tested without standing up a database.
    Buried inline it was reachable only through a 9000-line init path, which is
    how a load-bearing default goes unverified.

    "Local-first" is an ORDERING, not an exclusion: fast_mode still initialises
    Cloud SQL in the background and still syncs. What it refuses is blocking a
    boot on a remote database for data already on local disk.
    """
    import os as _os
    source = _os.environ if env is None else env
    raw = source.get("JARVIS_LEARNING_DB_LOCAL_FIRST", "true")
    return (raw or "").strip().lower() not in ("0", "false", "no", "off")


async def get_learning_database(
    config: Optional[Dict] = None,
    fast_mode: bool = False,
) -> JARVISLearningDatabase:
    """Get or create the global async learning database.

    v226.0: Self-healing singleton. If a previous initialization failed
    (leaving _db_instance assigned but _initialized=False), the broken
    instance is discarded and a fresh one is created. This prevents
    permanent singleton poisoning from transient failures (e.g., SQLite
    lock contention, filesystem hiccup, Cloud SQL proxy not ready yet).

    On initialization failure, _db_instance is reset to None so the next
    call gets a fresh retry opportunity rather than the broken instance.

    v265.1: Readiness-gate pre-check — if ProxyReadinessGate already knows
    Cloud SQL is UNAVAILABLE/DEGRADED_SQLITE, force fast_mode=True so init
    uses SQLite-first and never blocks on Cloud SQL.  This protects the ~12
    callers that invoke get_learning_database() without an outer timeout.

    Additionally wraps initialization in a configurable timeout so even when
    the gate state is unknown, the call cannot block indefinitely.
    """
    global _db_instance

    # ── LOCAL-FIRST: an operator declaration, checked before any inference ──
    #
    # Measured 2026-08-06 13:11:08, on a real unlock attempt:
    #
    #   [LearningDB v265.1] Initialization timed out (15s)
    #       — retrying with fast_mode (SQLite-first)
    #
    # and downstream of it:
    #
    #   No speaker match found. Primary user: None, Best confidence: 0.00%
    #   'unlock_screen' NOT authorised (That didn't sound like you...)
    #
    # The voiceprint was never missing. `~/.jarvis/learning/jarvis_learning.db`
    # holds "operator", a 768-byte 192-dimension embedding from 272
    # samples, is_primary_user=1 — at exactly the path this class opens. It did
    # not load because init spent its whole budget reaching for Cloud SQL and
    # timed out before the profile query ran.
    #
    # WHY THIS IS NOT A FOURTH INFERENCE
    # The three promotions below are all guesses about whether Cloud SQL is
    # reachable — gate state, startup memory mode, gate import failure. Every
    # one of them said "go standard" on the run above, and every one was wrong,
    # because a gate reporting READY is a claim about a proxy, not about whether
    # a query will return inside 15 seconds. Adding a fourth guess would be
    # more of what already failed. This is an operator STATEMENT, and it is
    # checked first so no inference can overrule it.
    #
    # WHY IT DEFAULTS ON
    # fast_mode is "SQLite-first, Cloud SQL deferred to background" — an
    # ORDERING, not an exclusion. Cloud SQL still initialises and still syncs.
    # What stops is blocking a boot on a remote database for data that is
    # already on the local disk, which is not a defensible thing to do even
    # when the account is in good standing.
    if not fast_mode:
        if local_first_enabled():
            # Said once per process (every caller of the getter passes through
            # here; it used to say it twelve times), and only where there is
            # a Cloud SQL to defer: on a host that declares none, SQLite is the
            # store by design and database_config_path's finder has said so.
            # A stated decision is INFO; it was a WARNING on every boot.
            global _LOCAL_FIRST_ANNOUNCED
            if not _LOCAL_FIRST_ANNOUNCED:
                _LOCAL_FIRST_ANNOUNCED = True
                try:
                    from intelligence.cloud_sql_connection_manager import database_config_path
                except ImportError:
                    from backend.intelligence.cloud_sql_connection_manager import database_config_path
                if database_config_path() is not None:
                    logger.info(
                        "[LearningDB] LOCAL-FIRST — SQLite is authoritative for startup; "
                        "Cloud SQL deferred to background (set "
                        "JARVIS_LEARNING_DB_LOCAL_FIRST=false to restore cloud-first init)"
                    )
            fast_mode = True

    # ── v265.1→v286.0: Gate-aware + mode-aware fast_mode promotion ────
    # v283.3: Added UNKNOWN and CHECKING to the gate promotion set.
    # v286.0: Added JARVIS_STARTUP_MEMORY_MODE check. In cloud_first or
    # cloud_only modes, the system is actively shedding local compute to
    # GCP. Attempting standard Cloud SQL init under memory pressure causes
    # thread pool starvation (executor saturated with model mmap I/O),
    # guaranteeing a 15s timeout + retry cycle on every boot. Force
    # fast_mode immediately so SQLite-first path runs without blocking.
    if not fast_mode:
        _startup_mode = os.environ.get(
            "JARVIS_STARTUP_MEMORY_MODE", "local_full",
        ).strip().lower()
        if _startup_mode in ("cloud_first", "cloud_only"):
            logger.info(
                "[LearningDB v286.0] Startup mode=%s — forcing fast_mode "
                "(SQLite-first, Cloud SQL deferred to background)",
                _startup_mode,
            )
            fast_mode = True

    if not fast_mode:
        try:
            try:
                from intelligence.cloud_sql_connection_manager import (
                    get_readiness_gate as _get_gate,
                    ReadinessState as _RS,
                )
            except ImportError:
                from backend.intelligence.cloud_sql_connection_manager import (
                    get_readiness_gate as _get_gate,
                    ReadinessState as _RS,
                )

            _gs = _get_gate().state
            if _gs != _RS.READY:
                logger.info(
                    "[LearningDB v283.3] ReadinessGate=%s (not READY) — promoting "
                    "to fast_mode (SQLite-first, Cloud SQL deferred to background)",
                    _gs.value,
                )
                fast_mode = True
        except Exception:
            # Gate not importable or not initialized — assume Cloud SQL
            # is not ready.  SQLite-first is always safe.
            logger.debug(
                "[LearningDB v283.3] ReadinessGate unavailable — "
                "promoting to fast_mode (SQLite-first)"
            )
            fast_mode = True

    # ── v265.1: Configurable init timeout safety net ──────────────────
    _init_timeout = float(os.environ.get("JARVIS_LEARNING_DB_INIT_TIMEOUT", "15.0"))

    async with _db_lock:
        # Fast path: already initialized and healthy
        if _db_instance is not None and _db_instance._initialized:
            if await _singleton_instance_has_healthy_connection(_db_instance):
                return _db_instance

            # Singleton is initialized but unhealthy (stale/closed connection).
            # Dispose and recreate to avoid propagating broken state.
            discarded, _db_instance = _db_instance, None
            await _discard_instance(discarded)

        # Discard broken instance from a previous failed initialization.
        # Without this, the singleton is permanently poisoned: _db_instance
        # is non-None so the old `if _db_instance is None` check skips
        # creation, but _initialized is False so every consumer fails.
        if _db_instance is not None and not _db_instance._initialized:
            logger.warning(
                "[LearningDB] Discarding uninitialized singleton from previous "
                "failure — creating fresh instance for retry"
            )
            discarded, _db_instance = _db_instance, None
            await _discard_instance(discarded)

        # Create and initialize fresh instance
        _db_instance = JARVISLearningDatabase(config=config)
        _db_instance._singleton_managed = True
        _close_stores_at_exit()          # its connection thread must not outlive this process's end
        try:
            await asyncio.wait_for(
                _db_instance.initialize(fast_mode=fast_mode),
                timeout=_init_timeout,
            )
        except asyncio.TimeoutError:
            # SAY WHICH MODE ACTUALLY TIMED OUT.
            #
            # This message used to read "— retrying with fast_mode
            # (SQLite-first)" unconditionally, which is a claim about the FIRST
            # attempt that it never checked. When fast_mode was already true the
            # line asserted a transition that did not happen.
            #
            # On 2026-08-06 that cost a wrong diagnosis: the log was read as
            # proof that cloud-first init was still running, when the honest
            # reading is that SQLite-first may have timed out on its own. Those
            # point at completely different causes — an unreachable Cloud SQL,
            # versus a starved event loop making 15s of wall clock worth far
            # less than 15s of progress (that run: 30-46% loop availability,
            # 14.05s worst stall).
            #
            # A diagnostic that names the wrong subsystem is worse than none:
            # it spends the next hour of work.
            if fast_mode:
                logger.warning(
                    "[LearningDB] SQLite-first init timed out (%.0fs) — the local "
                    "path alone did not finish. Cloud SQL was NOT the blocker; "
                    "look at event-loop starvation (LoopSentinel/StallSampler) "
                    "or raise JARVIS_LEARNING_DB_INIT_TIMEOUT.",
                    _init_timeout,
                )
            else:
                logger.warning(
                    "[LearningDB] Cloud-first init timed out (%.0fs) — retrying "
                    "with fast_mode (SQLite-first). Set "
                    "JARVIS_LEARNING_DB_LOCAL_FIRST=true to skip this attempt.",
                    _init_timeout,
                )
            # Discard partial state and retry with fast_mode
            discarded, _db_instance = _db_instance, None
            await _discard_instance(discarded)
            _db_instance = JARVISLearningDatabase(config=config)
            _db_instance._singleton_managed = True
            _close_stores_at_exit()          # its connection thread must not outlive this process's end
            try:
                await asyncio.wait_for(
                    _db_instance.initialize(fast_mode=True),
                    timeout=_init_timeout,
                )
            except BaseException:
                discarded, _db_instance = _db_instance, None
                await _discard_instance(discarded)
                raise
        except BaseException:
            # v226.1: Must catch BaseException, not just Exception.
            # In Python 3.9, asyncio.CancelledError is a BaseException subclass.
            # If a caller wraps get_learning_database() in asyncio.wait_for()
            # and the timeout fires during initialize(), CancelledError bypasses
            # `except Exception:`, leaving _db_instance set but _initialized=False
            # — permanently poisoning the singleton. BaseException catches all
            # failure modes (CancelledError, KeyboardInterrupt, SystemExit).
            # We always re-raise, so this is safe cleanup-before-propagation.
            # The instance is CLOSED, not only forgotten: initialize() may have
            # opened its connection before it failed or was cancelled.
            discarded, _db_instance = _db_instance, None
            await _discard_instance(discarded)
            raise

        return _db_instance


async def close_learning_database():
    """Close the global learning database instance"""
    global _db_instance

    async with _db_lock:
        if _db_instance is not None:
            await _db_instance.close(force=True)
            _db_instance = None
            logger.info("✅ Global learning database instance closed")
