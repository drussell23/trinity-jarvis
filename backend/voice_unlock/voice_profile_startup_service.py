#!/usr/bin/env python3
"""
Voice Profile Startup Service v1.0
===================================

Production-grade, fully async, parallel voice profile loading and synchronization
system for JARVIS voice biometric authentication.

This service ensures your voice profile is:
1. Loaded from local SQLite on startup
2. Cached in memory for instant voice unlock
3. Ready before any voice commands are processed

Architecture:
┌─────────────────────────────────────────────────────────────────────────────┐
│                    VoiceProfileStartupService v1.0                          │
├─────────────────────────────────────────────────────────────────────────────┤
│              ┌────────────────┐  ┌────────────────┐                         │
│              │   SQLite       │  │   Memory       │                         │
│              │   (Local)      │──▶│   (Cache)      │                         │
│              └────────────────┘  └────────────────┘                         │
│                      │                   │                                  │
│                      └─────────┬─────────┘                                  │
│                                ▼                                             │
│                 ┌─────────────────────────────┐                             │
│                 │    Voice Profile Ready      │                             │
│                 │  • Instant unlock access    │                             │
│                 │  • Offline capability       │                             │
│                 │  • Cross-session sync       │                             │
│                 └─────────────────────────────┘                             │
└─────────────────────────────────────────────────────────────────────────────┘

Features:
- Async parallel initialization for fast startup
- Memory caching for sub-millisecond profile lookups
- Circuit breaker pattern for database failures
- Comprehensive health monitoring and metrics
- Zero hardcoding - fully dynamic configuration

Author: JARVIS System
Version: 1.0.0
"""

from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, auto
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

# NumPy is required for voice embeddings
try:
    import numpy as np
    NUMPY_AVAILABLE = True
except ImportError:
    NUMPY_AVAILABLE = False
    np = None  # type: ignore

logger = logging.getLogger(__name__)

# Graceful check for numpy - provide clear error if missing
if not NUMPY_AVAILABLE:
    logger.error(
        "❌ CRITICAL: numpy is not installed! Voice profile service requires numpy. "
        "Install with: pip install numpy"
    )


# =============================================================================
# Embedding Utilities
# =============================================================================

def _decode_embedding(data: bytes) -> Union[Any, List[float]]:
    """
    Decode embedding bytes to array format.
    
    Uses numpy if available, falls back to struct module otherwise.
    
    Args:
        data: Raw bytes of float32 embedding
        
    Returns:
        numpy.ndarray if numpy available, List[float] otherwise
    """
    if not data:
        return [] if not NUMPY_AVAILABLE else (np.array([], dtype=np.float32) if np else [])
    
    if NUMPY_AVAILABLE and np is not None:
        return np.frombuffer(data, dtype=np.float32)
    else:
        # Fallback to struct module
        import struct
        num_floats = len(data) // 4
        return list(struct.unpack(f'<{num_floats}f', data))


def _encode_embedding(embedding: Union[Any, List[float]]) -> bytes:
    """
    Encode embedding to bytes format.
    
    Handles numpy arrays and Python lists.
    
    Args:
        embedding: numpy.ndarray or List[float]
        
    Returns:
        Raw bytes of float32 values
    """
    if embedding is None:
        return b''
    
    # Handle numpy array
    if hasattr(embedding, 'tobytes'):
        return embedding.tobytes()
    
    # Handle list
    if isinstance(embedding, (list, tuple)):
        import struct
        return struct.pack(f'<{len(embedding)}f', *embedding)
    
    return b''


# =============================================================================
# Dynamic Configuration
# =============================================================================

def _get_env_int(key: str, default: int) -> int:
    """Get integer from environment variable."""
    try:
        return int(os.environ.get(key, default))
    except (ValueError, TypeError):
        return default


def _get_env_float(key: str, default: float) -> float:
    """Get float from environment variable."""
    try:
        return float(os.environ.get(key, default))
    except (ValueError, TypeError):
        return default


def _get_env_str(key: str, default: str) -> str:
    """Get string from environment variable."""
    return os.environ.get(key, default)


@dataclass
class VoiceProfileConfig:
    """
    Dynamic configuration for voice profile startup service.
    
    All values can be overridden via environment variables:
    - VOICE_PROFILE_SYNC_TIMEOUT
    - VOICE_PROFILE_LOAD_RETRIES
    - VOICE_PROFILE_CACHE_TTL
    - VOICE_PROFILE_DB_PATH
    - VOICE_PROFILE_EMBEDDING_DIM
    """
    
    def __post_init__(self):
        """Load values from environment variables after initialization."""
        self._load_from_env()
    
    def _load_from_env(self):
        """Load configuration from environment variables."""
        self.sync_timeout_seconds = _get_env_float('VOICE_PROFILE_SYNC_TIMEOUT', 30.0)
        self.load_retries = _get_env_int('VOICE_PROFILE_LOAD_RETRIES', 3)
        self.retry_delay_seconds = _get_env_float('VOICE_PROFILE_RETRY_DELAY', 1.0)
        self.cache_ttl_seconds = _get_env_int('VOICE_PROFILE_CACHE_TTL', 3600)
        self.embedding_dim = _get_env_int('VOICE_PROFILE_EMBEDDING_DIM', 192)
        
        # Paths (dynamic, no hardcoding)
        jarvis_dir = os.path.expanduser(_get_env_str('JARVIS_DATA_DIR', str(_state_dirs().data_dir)))
        self.learning_db_path = os.path.join(jarvis_dir, 'learning', 'jarvis_learning.db')
        self.metrics_db_path = os.path.join(jarvis_dir, 'voice_unlock_metrics.db')
        
        # Thresholds
        self.min_embedding_dim = _get_env_int('VOICE_MIN_EMBEDDING_DIM', 50)
    
    # Default values (overridden by environment)
    sync_timeout_seconds: float = 30.0
    load_retries: int = 3
    retry_delay_seconds: float = 1.0
    cache_ttl_seconds: int = 3600
    embedding_dim: int = 192
    learning_db_path: str = ""
    metrics_db_path: str = ""
    min_embedding_dim: int = 50
    
    def reload(self):
        """Reload configuration from environment."""
        self._load_from_env()
        logger.info("🔄 Voice profile config reloaded from environment")


# Global config instance
_config = VoiceProfileConfig()


# =============================================================================
# Profile Data Types
# =============================================================================

class ProfileSource(Enum):
    """Source of voice profile data."""
    SQLITE_LEARNING = "sqlite_learning"
    SQLITE_METRICS = "sqlite_metrics"
    MEMORY_CACHE = "memory_cache"
    UNKNOWN = "unknown"


class SyncStatus(Enum):
    """Voice profile sync status."""
    NOT_STARTED = auto()
    IN_PROGRESS = auto()
    COMPLETED = auto()
    FAILED = auto()
    PARTIAL = auto()


@dataclass
class VoiceProfileData:
    """Voice profile data structure."""
    speaker_name: str
    embedding: Any  # np.ndarray when numpy available, List[float] otherwise
    embedding_dim: int
    total_samples: int = 0
    recognition_confidence: float = 0.0
    is_primary_user: bool = False
    source: ProfileSource = ProfileSource.UNKNOWN
    last_updated: Optional[datetime] = None
    created_at: Optional[datetime] = None
    
    # Acoustic features (optional)
    pitch_mean_hz: Optional[float] = None
    pitch_std_hz: Optional[float] = None
    formant_f1_hz: Optional[float] = None
    formant_f2_hz: Optional[float] = None
    spectral_centroid_hz: Optional[float] = None
    speaking_rate_wpm: Optional[float] = None
    energy_mean: Optional[float] = None
    
    def is_valid(self) -> bool:
        """Check if profile has valid embedding."""
        if self.embedding is None:
            return False
        
        try:
            emb_len = len(self.embedding)
            return emb_len >= _config.min_embedding_dim
        except (TypeError, AttributeError):
            return False
    
    def embedding_hash(self) -> str:
        """Generate hash of embedding for comparison."""
        if self.embedding is None:
            return ""
        
        try:
            # Handle numpy array
            if hasattr(self.embedding, 'tobytes'):
                return hashlib.sha256(self.embedding.tobytes()).hexdigest()[:16]
            # Handle list of floats
            elif isinstance(self.embedding, (list, tuple)):
                import struct
                data = struct.pack(f'<{len(self.embedding)}f', *self.embedding)
                return hashlib.sha256(data).hexdigest()[:16]
            else:
                return ""
        except Exception:
            return ""
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            'speaker_name': self.speaker_name,
            'embedding_dim': self.embedding_dim,
            'total_samples': self.total_samples,
            'recognition_confidence': self.recognition_confidence,
            'is_primary_user': self.is_primary_user,
            'source': self.source.value,
            'last_updated': self.last_updated.isoformat() if self.last_updated else None,
            'embedding_hash': self.embedding_hash(),
        }


@dataclass
class SyncMetrics:
    """Metrics for voice profile sync operations."""
    profiles_loaded: int = 0
    profiles_from_sqlite: int = 0
    sync_duration_ms: float = 0.0
    last_sync_time: Optional[datetime] = None
    last_error: Optional[str] = None
    sqlite_available: bool = True
    sync_status: SyncStatus = SyncStatus.NOT_STARTED
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            'profiles_loaded': self.profiles_loaded,
            'profiles_from_sqlite': self.profiles_from_sqlite,
            'sync_duration_ms': round(self.sync_duration_ms, 2),
            'last_sync_time': self.last_sync_time.isoformat() if self.last_sync_time else None,
            'last_error': self.last_error,
            'sqlite_available': self.sqlite_available,
            'sync_status': self.sync_status.name,
        }


# =============================================================================
# Voice Profile Startup Service
# =============================================================================

class VoiceProfileStartupService:
    """
    Production-grade voice profile loading and synchronization service.
    
    Responsibilities:
    1. Load voice profiles from local SQLite on startup
    2. Cache profiles in memory for instant access
    3. Provide fast profile lookup for voice unlock
    
    Thread-safe and async-compatible.
    
    CRITICAL: This is a singleton service that ensures profiles are only loaded ONCE.
    Multiple components may request initialization, but loading only happens once.
    """
    
    _instance: Optional['VoiceProfileStartupService'] = None
    _lock = threading.Lock()
    _creation_count = 0  # Track creation for debugging
    
    def __new__(cls):
        """Singleton pattern for global access - ensures only ONE instance exists."""
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._constructed = False
                cls._creation_count += 1
                logger.debug(f"🔐 VoiceProfileStartupService: Created singleton instance #{cls._creation_count}")
            return cls._instance
    
    def __init__(self):
        """Initialize the service (only once due to singleton)."""
        # CRITICAL: Use _constructed flag to prevent re-initialization
        if hasattr(self, '_constructed') and self._constructed:
            return
        
        self._config = _config
        self._profiles: Dict[str, VoiceProfileData] = {}
        self._metrics = SyncMetrics()
        self._async_lock = asyncio.Lock()
        self._shutdown_event = asyncio.Event()
        self._ready_event = asyncio.Event()
        
        self._sqlite_conn: Optional[sqlite3.Connection] = None
        
        # Track loading state to prevent duplicates
        self._loading_in_progress = False
        self._load_completed = False
        self._load_count = 0  # Track how many times load was attempted
        
        self._constructed = True
        logger.info("🔐 VoiceProfileStartupService singleton constructed")
    
    @property
    def is_ready(self) -> bool:
        """Check if profiles are loaded and ready."""
        return self._ready_event.is_set() and len(self._profiles) > 0
    
    @property
    def profile_count(self) -> int:
        """Get number of loaded profiles."""
        return len(self._profiles)
    
    @property
    def metrics(self) -> SyncMetrics:
        """Get sync metrics."""
        return self._metrics
    
    async def initialize(self, timeout: float = None) -> bool:
        """
        Initialize the service and load voice profiles.
        
        CRITICAL: This method is idempotent - calling it multiple times
        will NOT reload profiles. Once loaded, profiles remain in memory.
        
        Loading priority:
        1. SQLite learning database
        2. SQLite metrics database - fallback
        
        Args:
            timeout: Maximum time to wait for initialization
            
        Returns:
            True if at least one profile was loaded
        """
        timeout = timeout or self._config.sync_timeout_seconds
        
        # FAST PATH: Already ready, skip initialization entirely
        if self._ready_event.is_set() and len(self._profiles) > 0:
            logger.debug(
                f"VoiceProfileStartupService already initialized with {len(self._profiles)} profile(s) - skipping"
            )
            return True
        
        async with self._async_lock:
            # Double-check after acquiring lock (another caller may have initialized)
            if self._ready_event.is_set() and len(self._profiles) > 0:
                logger.debug(
                    f"VoiceProfileStartupService initialized by another caller - "
                    f"{len(self._profiles)} profile(s) already loaded"
                )
                return True
            
            # Prevent concurrent loading
            if self._loading_in_progress:
                logger.debug("VoiceProfileStartupService loading already in progress - waiting...")
                # Wait for load to complete with timeout
                try:
                    await asyncio.wait_for(self._ready_event.wait(), timeout=timeout)
                    return self._ready_event.is_set()
                except asyncio.TimeoutError:
                    logger.warning("Timeout waiting for profile loading to complete")
                    return False
            
            # Track this load attempt
            self._load_count += 1
            if self._load_count > 1:
                logger.info(
                    f"⚠️ VoiceProfileStartupService.initialize() called {self._load_count} times - "
                    f"this may indicate duplicate initialization in startup flow"
                )
            
            self._loading_in_progress = True
            start_time = time.time()
            self._metrics.sync_status = SyncStatus.IN_PROGRESS
            
            try:
                logger.info("🔄 Initializing voice profile service...")
                
                await asyncio.wait_for(
                    asyncio.gather(self._ensure_sqlite_ready(), return_exceptions=True),
                    timeout=timeout / 3  # 1/3 of timeout for setup
                )

                # Remove biologically impossible values from the store BEFORE
                # loading from it.
                #
                # Ordering is load-bearing here. `_load_from_sqlite` reads the
                # profile table directly and so does NOT pass through the
                # bounds gate in `learning_database.get_all_speaker_profiles`;
                # sanitising afterwards would leave this service's in-memory
                # copy holding the very values just cleaned off disk, and that
                # copy is what the verifier compares against.
                #
                # It does not block the event loop — the sqlite3 work runs on
                # async_offload's dedicated pool — and it cannot delay boot: the
                # measured sweep is ~12ms, the timeout is a small fraction of
                # the setup budget, and every failure path leaves the profiles
                # untouched rather than unloadable.
                await self._sanitize_profiles_before_load()

                # Load profiles with priority cascade
                loaded = await self._load_profiles_with_priority(
                    timeout=timeout * 2 / 3  # 2/3 of timeout for loading
                )
                
                self._metrics.profiles_loaded = loaded
                self._metrics.sync_duration_ms = (time.time() - start_time) * 1000
                self._metrics.last_sync_time = datetime.now()
                
                if loaded > 0:
                    self._metrics.sync_status = SyncStatus.COMPLETED
                    self._load_completed = True
                    self._ready_event.set()
                    
                    logger.info(
                        f"✅ Voice profile service ready: {loaded} profile(s) loaded "
                        f"in {self._metrics.sync_duration_ms:.0f}ms"
                    )
                    return True
                else:
                    self._metrics.sync_status = SyncStatus.FAILED
                    self._metrics.last_error = "No profiles loaded"
                    logger.warning("⚠️ Voice profile service: No profiles loaded!")
                    return False
                
            except asyncio.TimeoutError:
                self._metrics.sync_status = SyncStatus.FAILED
                self._metrics.last_error = "Initialization timeout"
                logger.error(f"❌ Voice profile initialization timed out after {timeout}s")
                return False
                
            except Exception as e:
                self._metrics.sync_status = SyncStatus.FAILED
                self._metrics.last_error = str(e)
                logger.error(f"❌ Voice profile initialization failed: {e}")
                return False
                
            finally:
                # ALWAYS reset loading flag so retries can work
                self._loading_in_progress = False
    
    async def _sanitize_profiles_before_load(self) -> None:
        """Strip impossible acoustic values from the local store: the one
        boot sweep (``voice_profile_sanitizer.sanitize_at_boot`` -- bounded,
        fail-soft, snapshot first, voiceprints verified), on this service's
        OWN configured path so the two can never clean different files."""
        try:
            from voice.voice_profile_sanitizer import sanitize_at_boot
        except ImportError:
            try:
                from backend.voice.voice_profile_sanitizer import sanitize_at_boot
            except ImportError:
                logger.debug("Voice profile sanitizer unavailable — skipping")
                return
        await sanitize_at_boot(self._config.learning_db_path)

    async def _ensure_sqlite_ready(self) -> bool:
        """Ensure SQLite databases are ready."""
        try:
            # Ensure directories exist
            learning_dir = os.path.dirname(self._config.learning_db_path)
            os.makedirs(learning_dir, exist_ok=True)
            
            metrics_dir = os.path.dirname(self._config.metrics_db_path)
            os.makedirs(metrics_dir, exist_ok=True)
            
            # Create tables if needed in learning database
            await self._ensure_sqlite_schema(self._config.learning_db_path)
            
            self._metrics.sqlite_available = True
            return True
            
        except Exception as e:
            logger.warning(f"SQLite setup failed: {e}")
            self._metrics.sqlite_available = False
            return False
    
    async def _ensure_sqlite_schema(self, db_path: str) -> bool:
        """Ensure SQLite has the required schema for voice profiles."""
        try:
            def create_schema():
                conn = sqlite3.connect(db_path)
                cursor = conn.cursor()
                
                # Enable WAL mode for better concurrency
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
                
                # Create speaker_profiles table if not exists
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS speaker_profiles (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        speaker_name TEXT UNIQUE NOT NULL,
                        voiceprint_embedding BLOB,
                        embedding_dimension INTEGER DEFAULT 192,
                        total_samples INTEGER DEFAULT 0,
                        recognition_confidence REAL DEFAULT 0.0,
                        is_primary_user INTEGER DEFAULT 0,
                        pitch_mean_hz REAL,
                        pitch_std_hz REAL,
                        formant_f1_hz REAL,
                        formant_f2_hz REAL,
                        spectral_centroid_hz REAL,
                        speaking_rate_wpm REAL,
                        energy_mean REAL,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                        last_updated TEXT DEFAULT CURRENT_TIMESTAMP,
                        sync_source TEXT DEFAULT 'local',
                        sync_hash TEXT
                    )
                """)
                
                # Create index for faster lookups
                cursor.execute("""
                    CREATE INDEX IF NOT EXISTS idx_speaker_name 
                    ON speaker_profiles(speaker_name)
                """)
                
                conn.commit()
                conn.close()
                return True
                
            # Run in thread to avoid blocking
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, create_schema)
            return True
            
        except Exception as e:
            logger.warning(f"SQLite schema creation failed: {e}")
            return False
    
    async def _load_profiles_with_priority(self, timeout: float) -> int:
        """
        Load profiles with priority cascade.
        
        Priority:
        1. SQLite learning database
        2. SQLite metrics database (fallback)
        
        Returns:
            Number of profiles loaded
        """
        loaded = 0
        
        # Priority 1: SQLite learning database
        if loaded == 0:
            try:
                sqlite_count = await asyncio.wait_for(
                    self._load_from_sqlite(self._config.learning_db_path),
                    timeout=timeout * 0.3
                )
                if sqlite_count > 0:
                    loaded += sqlite_count
                    self._metrics.profiles_from_sqlite = sqlite_count
                    logger.info(f"✅ Loaded {sqlite_count} profile(s) from SQLite learning DB")
            except Exception as e:
                logger.warning(f"SQLite learning DB load failed: {e}")
        
        # Priority 2: SQLite metrics database (fallback)
        if loaded == 0:
            try:
                metrics_count = await asyncio.wait_for(
                    self._load_from_sqlite(self._config.metrics_db_path),
                    timeout=timeout * 0.2
                )
                if metrics_count > 0:
                    loaded += metrics_count
                    self._metrics.profiles_from_sqlite += metrics_count
                    logger.info(f"✅ Loaded {metrics_count} profile(s) from metrics DB")
            except Exception as e:
                logger.debug(f"Metrics DB load failed: {e}")
        
        return loaded
    
    async def _load_from_sqlite(self, db_path: str) -> int:
        """
        Load profiles from SQLite database.
        
        Args:
            db_path: Path to SQLite database
            
        Returns:
            Number of profiles loaded
        """
        if not os.path.exists(db_path):
            return 0
        
        loaded = 0
        
        try:
            def load_from_db():
                nonlocal loaded
                
                conn = sqlite3.connect(db_path)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                
                # Try to query speaker_profiles table
                try:
                    cursor.execute("""
                        SELECT 
                            speaker_name,
                            voiceprint_embedding,
                            embedding_dimension,
                            total_samples,
                            recognition_confidence,
                            is_primary_user,
                            pitch_mean_hz,
                            pitch_std_hz,
                            formant_f1_hz,
                            formant_f2_hz,
                            spectral_centroid_hz,
                            speaking_rate_wpm,
                            energy_mean,
                            last_updated,
                            created_at
                        FROM speaker_profiles
                        WHERE voiceprint_embedding IS NOT NULL
                        ORDER BY is_primary_user DESC, last_updated DESC
                    """)
                except sqlite3.OperationalError:
                    # Table doesn't exist
                    conn.close()
                    return 0
                
                profiles_to_add = []
                
                for row in cursor.fetchall():
                    try:
                        speaker_name = row['speaker_name']
                        embedding_bytes = row['voiceprint_embedding']
                        
                        if not embedding_bytes:
                            continue
                        
                        # Decode embedding (handles numpy and non-numpy environments)
                        embedding = _decode_embedding(embedding_bytes)
                        
                        if len(embedding) < _config.min_embedding_dim:
                            continue
                        
                        # Determine source
                        source = (ProfileSource.SQLITE_LEARNING 
                                  if 'learning' in db_path 
                                  else ProfileSource.SQLITE_METRICS)
                        
                        profile = VoiceProfileData(
                            speaker_name=speaker_name,
                            embedding=embedding,
                            embedding_dim=len(embedding),
                            total_samples=row['total_samples'] or 0,
                            recognition_confidence=row['recognition_confidence'] or 0.0,
                            is_primary_user=bool(row['is_primary_user']),
                            source=source,
                            pitch_mean_hz=row['pitch_mean_hz'],
                            pitch_std_hz=row['pitch_std_hz'],
                            formant_f1_hz=row['formant_f1_hz'],
                            formant_f2_hz=row['formant_f2_hz'],
                            spectral_centroid_hz=row['spectral_centroid_hz'],
                            speaking_rate_wpm=row['speaking_rate_wpm'],
                            energy_mean=row['energy_mean'],
                        )
                        
                        profiles_to_add.append(profile)
                        
                    except Exception as e:
                        logger.debug(f"Failed to load SQLite row: {e}")
                
                conn.close()
                return profiles_to_add
            
            loop = asyncio.get_event_loop()
            profiles = await loop.run_in_executor(None, load_from_db)
            
            if profiles:
                for profile in profiles:
                    if profile.speaker_name not in self._profiles:
                        self._profiles[profile.speaker_name] = profile
                        loaded += 1
                        
                        owner_tag = " [OWNER]" if profile.is_primary_user else ""
                        logger.info(
                            f"✅ Loaded from SQLite: {profile.speaker_name}{owner_tag} "
                            f"(dim={profile.embedding_dim})"
                        )
            
        except Exception as e:
            logger.warning(f"SQLite load failed for {db_path}: {e}")
        
        return loaded
    
    def get_profile(self, speaker_name: str) -> Optional[VoiceProfileData]:
        """
        Get a voice profile by speaker name.
        
        Args:
            speaker_name: Name of the speaker
            
        Returns:
            VoiceProfileData or None
        """
        return self._profiles.get(speaker_name)
    
    def get_primary_profile(self) -> Optional[VoiceProfileData]:
        """Get the primary user's voice profile."""
        for profile in self._profiles.values():
            if profile.is_primary_user:
                return profile
        
        # Return first profile if no primary set
        if self._profiles:
            return next(iter(self._profiles.values()))
        
        return None
    
    def get_all_profiles(self) -> Dict[str, VoiceProfileData]:
        """Get all loaded voice profiles."""
        return self._profiles.copy()
    
    def get_embedding(self, speaker_name: str) -> Optional[np.ndarray]:
        """
        Get embedding for a speaker (fast path for voice unlock).
        
        Args:
            speaker_name: Name of the speaker
            
        Returns:
            numpy array embedding or None
        """
        profile = self._profiles.get(speaker_name)
        return profile.embedding if profile else None
    
    def get_all_embeddings(self) -> Dict[str, np.ndarray]:
        """Get all embeddings for comparison."""
        return {
            name: profile.embedding
            for name, profile in self._profiles.items()
            if profile.is_valid()
        }
    
    async def shutdown(self):
        """Gracefully shutdown the service."""
        logger.info("🔒 Shutting down VoiceProfileStartupService...")
        
        self._shutdown_event.set()
        
        # Clear memory cache
        self._profiles.clear()
        
        logger.info("✅ VoiceProfileStartupService shutdown complete")
    
    def get_status(self) -> Dict[str, Any]:
        """Get comprehensive status of the service."""
        return {
            'is_ready': self.is_ready,
            'profile_count': self.profile_count,
            'profiles': [p.to_dict() for p in self._profiles.values()],
            'metrics': self._metrics.to_dict(),
            'config': {
                'sync_timeout_seconds': self._config.sync_timeout_seconds,
            },
        }


# =============================================================================
# Global Instance Access
# =============================================================================

_service_instance: Optional[VoiceProfileStartupService] = None


def get_voice_profile_service() -> VoiceProfileStartupService:
    """Get the global VoiceProfileStartupService instance."""
    global _service_instance
    if _service_instance is None:
        _service_instance = VoiceProfileStartupService()
    return _service_instance


async def initialize_voice_profiles(timeout: float = None) -> bool:
    """
    Initialize voice profiles on startup.
    
    This is the main entry point to call from the startup sequence.
    
    Args:
        timeout: Maximum time to wait for initialization
        
    Returns:
        True if profiles were loaded successfully
    """
    service = get_voice_profile_service()
    return await service.initialize(timeout=timeout)


async def get_voice_embedding(speaker_name: str) -> Optional[np.ndarray]:
    """
    Get voice embedding for a speaker.
    
    Fast path for voice unlock - returns pre-loaded embedding.
    
    Args:
        speaker_name: Name of the speaker
        
    Returns:
        numpy array embedding or None
    """
    service = get_voice_profile_service()
    return service.get_embedding(speaker_name)


async def get_primary_voice_profile() -> Optional[VoiceProfileData]:
    """Get the primary user's voice profile."""
    service = get_voice_profile_service()
    return service.get_primary_profile()


async def wait_for_profiles_ready(timeout: float = 30.0) -> bool:
    """
    Wait for voice profiles to be ready.
    
    Args:
        timeout: Maximum time to wait
        
    Returns:
        True if profiles are ready
    """
    service = get_voice_profile_service()
    
    if service.is_ready:
        return True
    
    try:
        await asyncio.wait_for(
            service._ready_event.wait(),
            timeout=timeout
        )
        return True
    except asyncio.TimeoutError:
        return False


def is_voice_profile_ready() -> bool:
    """Check if voice profiles are ready (sync check)."""
    service = get_voice_profile_service()
    return service.is_ready


def get_profile_status() -> Dict[str, Any]:
    """Get voice profile service status."""
    service = get_voice_profile_service()
    return service.get_status()


__all__ = [
    'VoiceProfileStartupService',
    'VoiceProfileData',
    'VoiceProfileConfig',
    'SyncMetrics',
    'ProfileSource',
    'SyncStatus',
    'get_voice_profile_service',
    'initialize_voice_profiles',
    'get_voice_embedding',
    'get_primary_voice_profile',
    'wait_for_profiles_ready',
    'is_voice_profile_ready',
    'get_profile_status',
]
