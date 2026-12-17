#!/usr/bin/env python3
"""
The learning database: the operator's VOICEPRINT -- speaker profiles and the
voice samples the voice gate verifies against -- in one local SQLite file
(``~/.jarvis/learning/jarvis_learning.db``), with the async connection,
retry machinery the voice code uses.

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
import logging
import os
import random
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Dict, List, Optional, Tuple

import aiosqlite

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
    Detect transient connection-drop errors of the SQLite connection.

    Message+type based, so a wrapped exception is still recognised.
    """
    if isinstance(error, (ConnectionError, OSError, asyncio.InvalidStateError)):
        return True

    error_name = type(error).__name__.lower()
    if any(
        token in error_name
        for token in ("operationalerror",)
    ):
        return True

    error_text = str(error).lower()
    transient_markers = (
        "connection is closed",
        "connection was closed",
        "connection closed",
        "connection reset by peer",
        "connection reset",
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


class JARVISLearningDatabase:
    """
    The operator's voiceprint store: speaker profiles and voice samples over
    async SQLite (with its column reconciliation).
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
        self.db: Optional[aiosqlite.Connection] = None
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
                      for faster startup.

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
        logger.info(f"   Background tasks: {len(self._background_tasks)} started")

    async def _initialize_fast_mode(self):
        """
        v118.0: Fast parallel initialization for voice biometric startup.

        Opens local SQLite and creates the schema; nothing else is awaited.
        """
        logger.info("🚀 Fast mode: SQLite-first initialization...")
        self.db = await create_sqlite_connection(str(self.sqlite_path))
        await self._ensure_schema_created()
        self._initialized = True

    async def _initialize_standard_mode(self):
        """Standard sequential initialization (original behavior)."""
        await self._init_sqlite()
        self._initialized = True

    async def _create_full_schema(self, db=None, reconcile: bool = True) -> None:
        """Create every table and index (CREATE ... IF NOT EXISTS: idempotent).

        One schema for both init modes. Fast mode used to create only
        `goals`, so on a fresh install every other table (conversation
        memory, preferences, action metrics, display patterns) was missing.

        ``db`` defaults to this instance's connection; the reconciler passes
        an in-memory connection to obtain the canonical shape of each table.
        """
        db = db if db is not None else self._ensure_db_initialized()

        def auto_increment(column_name: str, col_type: str = "INTEGER") -> str:
            return f"{column_name} {col_type} PRIMARY KEY AUTOINCREMENT"

        def bool_default(value: int) -> str:
            return str(value)

        def blob_type() -> str:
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
        if reconcile:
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
        there: a file written by an older build (the retired hybrid sync made
        a narrower ``speaker_profiles``) would fail every profile read on a
        missing column.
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

    def _ensure_db_initialized(self) -> aiosqlite.Connection:
        """Assert that database is initialized and return it with proper type."""
        assert self.db is not None, "Database not initialized. Call initialize() first."
        return self.db

    async def _init_sqlite(self):
        """Open the local SQLite database and create its schema."""
        logger.info("📂 Using SQLite")
        self.db = await create_sqlite_connection(str(self.sqlite_path))
        await self._create_full_schema()


    # ==================== Goal Management (Async + Cached) ====================


    # ==================== Action Tracking (Async + Metrics) ====================


    # ==================== Database Helpers ====================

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

            async with db.cursor() as cursor:
                # Check if profile exists
                await cursor.execute(
                    "SELECT speaker_id FROM speaker_profiles WHERE speaker_name = ?",
                    (speaker_name,),
                )
                row = await cursor.fetchone()

                if row:
                    return row["speaker_id"] if isinstance(row, dict) else row[0]

                # Create new profile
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

            async with db.cursor() as cursor:
                # Find invalid profiles (no embedding or invalid name)
                invalid_names_list = list(self.INVALID_SPEAKER_NAMES)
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

            async with self.db.cursor() as cursor:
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

            logger.debug(f"🎤 Recorded voice sample {sample_id} for {speaker_name}")

            return sample_id

        except Exception as e:
            logger.error(f"Failed to record voice sample: {e}")
            return -1

    async def get_voice_samples_for_speaker(self, speaker_id: int, limit: int = 10) -> list:
        """
        Retrieve stored voice samples for a speaker.

        Args:
            speaker_id: Database ID of the speaker
            limit: Maximum number of samples to retrieve

        Returns:
            List of sample dictionaries with audio_data and metadata
        """
        samples = []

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

            return profiles

        except Exception as e:
            logger.error(f"Failed to get speaker profiles: {e}", exc_info=True)
            return []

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
            stored_audio, stored_words = kept_voice_sample(audio_data, transcription, keep_audio=keep_audio)

            # The local schema keys samples on speaker_id with a foreign key
            # into speaker_profiles (it has no speaker_name or embedding
            # column: measured 2026-08-06, "table voice_samples has no column
            # named speaker_name"), so the name is resolved to an id here.
            async with self.db.execute(
                "SELECT speaker_id FROM speaker_profiles WHERE speaker_name = ?",
                (speaker_name,),
            ) as _sid_cursor:
                speaker_row = await _sid_cursor.fetchone()

            if speaker_row is None:
                # A sample with no owner cannot satisfy the foreign key, and
                # inventing a profile here would create an unenrolled speaker as
                # a side effect of storing telemetry.
                logger.warning(
                    "Voice sample not stored: no speaker_profiles row for %r "
                    "(the local schema keys samples by speaker_id)",
                    speaker_name,
                )
                return -1

            # audio_hash and duration_ms are NOT NULL in the local schema.
            # Derived from the payload rather than defaulted, so a sample is
            # addressable by content and its duration is real.
            _audio_hash = hashlib.sha256(audio_data or b"").hexdigest()
            _duration_ms = float((metadata or {}).get("duration_ms") or 0.0)

            _vs_sql = """
                INSERT INTO voice_samples (
                    speaker_id, audio_hash, audio_data, duration_ms,
                    transcription, recording_timestamp, quality_score,
                    used_for_training
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """
            _vs_params = (
                speaker_row[0], _audio_hash, stored_audio, _duration_ms,
                stored_words, datetime.now().isoformat(),
                quality_score, 1 if verified else 0,
            )

            async with self.db.execute(_vs_sql, _vs_params) as cursor:
                await self.db.commit()
                local_sample_id = cursor.lastrowid

            logger.info(f"✅ Stored voice sample for {speaker_name} (confidence: {confidence:.2%}, verified: {verified})")

            # The voiceprint is not taught from here. It follows the owner's
            # voice through ONE pipeline (backend.voice_unlock.adaptive_enrollment,
            # ACE), fed by the voice gate from commands that proved the owner
            # spoke, live. A stored sample carries none of that evidence: the
            # "incremental learning" that used to run from here could only ever
            # be refused there, and failed first on a method this class never
            # had (21 times in the 2026-11-15 08:25 boot).

            return local_sample_id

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
        Sample freshness statistics. The archiving this did ran only against
        the Cloud SQL schema (removed); the local schema keeps no per-sample
        confidence or archive flag, so every count stays zero.

        Args:
            speaker_name: Speaker to manage samples for
            max_age_days: Maximum age before samples are considered stale
            target_sample_count: Target number of active samples to maintain

        Returns:
            Dict with freshness statistics and actions taken
        """
        try:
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

            logger.info(f"✅ Sample freshness managed for {speaker_name}: {stats['freshness_score']:.1%} fresh")
            return stats

        except Exception as e:
            logger.error(f"Sample freshness management failed: {e}")
            return {'error': str(e)}

    async def get_sample_freshness_report(self, speaker_name: str) -> Dict:
        """
        Freshness report. Its age distribution was read from the Cloud SQL
        schema (removed); on the local store it is empty.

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
                        is_primary_user,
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
    but whose underlying transport was closed (for example after a partial
    shutdown/restart race).
    """
    if db_instance is None or not getattr(db_instance, "_initialized", False):
        return False

    db = getattr(db_instance, "db", None)
    if db is None:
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


async def get_learning_database(
    config: Optional[Dict] = None,
    fast_mode: bool = False,
) -> JARVISLearningDatabase:
    """Get or create the global async learning database.

    v226.0: Self-healing singleton. If a previous initialization failed
    (leaving _db_instance assigned but _initialized=False), the broken
    instance is discarded and a fresh one is created. This prevents
    permanent singleton poisoning from transient failures (e.g., SQLite
    lock contention, filesystem hiccup).

    On initialization failure, _db_instance is reset to None so the next
    call gets a fresh retry opportunity rather than the broken instance.

    Initialization runs under a configurable timeout so the call cannot
    block indefinitely.
    """
    global _db_instance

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
            # The local path alone did not finish: look at event-loop
            # starvation (2026-08-06: 30-46% loop availability, 14.05s worst
            # stall made 15s of wall clock worth far less than 15s of progress).
            logger.warning(
                "[LearningDB] SQLite init timed out (%.0fs) — look at event-loop "
                "starvation (LoopSentinel/StallSampler) or raise "
                "JARVIS_LEARNING_DB_INIT_TIMEOUT; retrying once.",
                _init_timeout,
            )
            # Discard partial state and retry once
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
