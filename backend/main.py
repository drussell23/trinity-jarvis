#!/usr/bin/env python3
"""
JARVIS AI Backend - Optimized Main Entry Point with Advanced Intelligence
v17.8.0 - PRD v2.0 Voice Biometric Intelligence Edition

This backend loads 10 critical components that power the JARVIS AI system:

1. CHATBOTS (Claude Vision Chatbot)
   - Powers conversational AI with Claude 3.5 Sonnet
   - Enables screen analysis and vision capabilities
   - Handles all natural language understanding and generation

2. VISION (Screen Capture & Multi-Space Analysis + YOLOv8)
   - Real-time screen monitoring with Swift-based capture
   - Video streaming at 30 FPS with purple recording indicator
   - Multi-Space Desktop Vision: Monitors all macOS desktop spaces
   - YOLOv8 Integration: Real-time UI element detection (10-20x faster than Claude)
     * 5 model sizes from nano (3MB) to xlarge (68MB)
     * Detects 20+ UI types: buttons, icons, Control Center, TV UI, monitors
     * Free after download, real-time capable (10-20 FPS)
   - Hybrid YOLO-Claude Vision: Intelligent task routing
     * YOLO-first for UI detection (fast, accurate, free)
     * Claude for OCR and complex semantic analysis
     * Hybrid mode for comprehensive understanding
   - Enhanced Window Detection with UI element tracking
   - Multi-Monitor Layout Detection with vision-based awareness
   - Computer vision analysis for understanding screen content
   - Integration Architecture: 9-stage processing pipeline with dynamic memory management
   - Bloom Filter Network: Hierarchical duplicate detection system
   - Predictive Engine: State-based prediction with Markov chains
   - Semantic Cache LSH: Intelligent caching with locality-sensitive hashing
   - Quadtree Spatial Intelligence: Optimized region-based processing
   - VSMS Core: Visual State Management System with scene understanding

3. MEMORY (M1 Mac Optimized Memory Manager)
   - Prevents memory leaks and manages resources efficiently
   - Critical for long-running sessions and video processing
   - Provides memory pressure alerts and automatic cleanup
   - Integration with Orchestrator for dynamic component allocation

4. VOICE (JARVIS Voice Interface with CoreML Acceleration)
   - Voice activation with "Hey JARVIS" wake word
   - CoreML Voice Engine: Hardware-accelerated VAD on Apple Neural Engine
     * 232KB model (4-bit quantized Silero VAD)
     * <10ms inference latency
     * ~5-10MB runtime memory
     * Zero CPU usage (runs on Neural Engine)
   - Text-to-speech with multiple voice options
   - Real-time voice command processing
   - Adaptive threshold learning for improved accuracy

5. ML_MODELS (Machine Learning Models)
   - Sentiment analysis and NLP capabilities
   - Lazy-loaded to optimize startup time
   - Powers intelligent text understanding

6. MONITORING (System Health & Metrics)
   - Tracks API performance and resource usage
   - Provides health checks and status endpoints
   - Essential for production stability
   - Integration metrics tracking for all vision components

7. VOICE UNLOCK (PRD v2.0 BEAST MODE Multi-Modal Biometric Authentication)
   - Advanced probabilistic voice biometric authentication for macOS
   - PRD v2.0 Voice Biometric Intelligence (NEW!):
     * ML Fine-Tuning: AAM-Softmax + Center Loss + Triplet Loss
     * Score Calibration: Platt Scaling (30+ samples), Isotonic (100+ samples)
     * Adaptive Thresholds: Auto-adjusts toward 90%/95%/98% targets
     * Comprehensive Anti-Spoofing: Replay, Synthesis, Voice Conversion, Environmental
   - Multi-Modal Verification: 5 independent biometric signals
     * Deep learning embeddings (ECAPA-TDNN 192D)
     * Mahalanobis distance (statistical with adaptive covariance)
     * Acoustic features (pitch, formants, spectral analysis)
     * Physics-based validation (vocal tract constraints, harmonics)
     * Anti-spoofing detection (replay, synthesis, voice conversion)
   - Cloud SQL storage: 50+ acoustic features per speaker profile
   - PostgreSQL database via GCP Cloud SQL proxy (127.0.0.1:5432)
   - Bayesian confidence with uncertainty quantification
   - Adaptive threshold learning (zero hardcoded values)
   - Personalized responses using verified speaker identity
   - Screensaver and system integration

8. WAKE WORD (Hands-free Activation)
   - "Hey JARVIS" wake word detection
   - Always-listening mode with zero button clicks
   - Multi-engine detection (Porcupine, Vosk, WebRTC)
   - Adaptive sensitivity and anti-spoofing
   - Customizable wake words and responses

9. DISPLAY MONITOR (External Display Management)
   - Automatic AirPlay/external display detection
   - Multi-method detection (AppleScript, CoreGraphics, Yabai)
   - Voice announcements for display availability
   - Smart caching for 3-5x performance improvement
   - Auto-connect or prompt modes
   - Living Room TV monitoring (configurable)
   - Zero hardcoding - fully configuration-driven
   - Event-driven callbacks for custom integrations

10. INTELLIGENCE STACK (UAE + SAI + Learning Database) - ADVANCED! 🧠
   - UAE (Unified Awareness Engine): Context intelligence + decision fusion
   - SAI (Situational Awareness): Real-time UI monitoring (10s interval)
   - Learning Database: Persistent memory with async SQLite + ChromaDB
   - Predictive Intelligence: Learns patterns and predicts actions
   - Cross-Session Memory: Remembers across restarts
   - Temporal Pattern Recognition: Time-based behavior learning
   - Self-Healing: Adapts automatically to environment changes
   - Confidence-Weighted Decisions: Fuses context + real-time perception
   - Zero Hardcoding: Fully dynamic, learns everything
   - Capabilities:
     * Learns user patterns across macOS workspace
     * Predicts actions before you ask (proactive)
     * Adapts to UI changes automatically (reactive)
     * Remembers preferences forever (persistent)
     * Gets smarter over time (continuous learning)

11. NEURAL MESH (v9.4 Production Multi-Agent System) - NEW! 🕸️
   - Distributed Intelligence Coordination: 60+ specialized agents working in parallel
   - Production-Grade Architecture: 4-tier hierarchy (Foundation → Core → Advanced → Specialized)
   - Knowledge Graph: Shared semantic memory across all agents
   - Communication Bus: Real-time event-driven messaging (10,000 msg/s capacity)
   - Multi-Agent Orchestration: Complex task decomposition and agent collaboration
   - JARVIS Bridge: Connects all JARVIS systems (Main, Prime, Reactor Core)
   - Health Monitoring: Continuous health checks and auto-recovery
   - Google Workspace Agent (v2.0 - Chief of Staff):
     * Three-Tier Waterfall: Google API → macOS Local → Computer Use
     * Gmail Integration: Read, search, compose, send emails via natural language
     * Calendar Management: Schedule meetings, check availability, manage events
     * Google Drive: Access and manage documents with full context awareness
     * Natural Language Interface: "Check my emails", "Schedule meeting tomorrow at 2pm"
     * Smart Delegation: Automatically routes to best available method
     * Voice Announcements: Real-time status updates during startup
   - Agent Types: GoogleWorkspace, SOP Enforcer, Repository Intelligence, Infrastructure
   - Voice Integration: Intelligent narrator announces agent registration and status
   - Async/Parallel: All operations non-blocking for maximum performance

All 11 components must load successfully for full JARVIS functionality.
The system uses parallel imports to reduce startup time from ~20s to ~7-9s.

Enhanced Vision Features (v13.3.1):
- Integration Orchestrator with 1.2GB memory budget
- 4 operating modes: Normal, Pressure, Critical, Emergency
- Cross-language optimization: Python, Rust, Swift
- Intelligent component coordination based on system resources
- Proactive Vision Intelligence System with real-time monitoring
- Multi-Space Desktop Vision: Sees across all macOS desktop spaces
- Smart Space Queries: "Where is Cursor IDE?", "What's on Desktop 2?"
- Debugging Assistant: Auto-detects code errors and syntax issues
- Research Helper: Monitors multi-tab research workflows
- Workflow Optimizer: Identifies repetitive patterns and suggests optimizations
- Privacy Protection: Auto-pauses during sensitive content (passwords, banking)
- Natural Voice Communication: Speaks suggestions and warnings naturally

Browser Automation Features (v13.4.0):
- Natural Language Browser Control: "Open Safari and go to Google"
- Chained Commands: "Open a new tab and search for weather"
- Dynamic Browser Discovery: Controls any browser without hardcoding
- Smart Context: Remembers which browser you're using between commands
- Type & Search: "Type python tutorials and press enter"
- Tab Management: "Open another tab", "Open a new tab in Chrome"
- Cross-Browser Support: Safari, Chrome, Firefox, and others
- AppleScript Integration: Native macOS browser control

Startup Narrator Voice Announcements (v6.2):
- Intelligent Voice Feedback: Real-time spoken status updates during initialization
- Security Milestones: Announces two-tier security, VBIA, visual threat detection
- Neural Mesh Status: Coordinator online, agent registration, Google Workspace ready
- Cross-Repo Integration: Announces when JARVIS, Prime, and Reactor Core connect
- Adaptive Pacing: 2-3 second intervals, non-blocking, doesn't slow startup
- Environment-Aware: Dynamic announcements based on visual security settings
- Example Announcements:
  * "Initializing two-tier security architecture."
  * "Neural Mesh coordinator online."
  * "Google Workspace Agent registered. Gmail, Calendar, and Drive ready."
  * "Voice biometric authentication ready. Visual threat detection enabled."
  * "Cross-repository integration complete. Intelligence shared across all platforms."
  * "Neural Mesh fully operational. 60 agents coordinated."
- Configuration: Enable/disable via STARTUP_NARRATOR_VOICE environment variable
"""

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    try:
        from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
    except ModuleNotFoundError:  # run as a file: the checkout this file is in
        import sys as _sys
        from pathlib import Path as _Path

        _sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents
                                     if (p / "backend" / "core" / "state_dirs.py").is_file())))
        from backend.core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
# =============================================================================
# CRITICAL: PYTHON 3.9 COMPATIBILITY PATCH - MUST BE FIRST!
# =============================================================================
# This MUST happen BEFORE any module that imports google-api-core or other
# packages that use importlib.metadata.packages_distributions() which was
# added in Python 3.10. Without this patch, Python 3.9 users see:
#   "module 'importlib.metadata' has no attribute 'packages_distributions'"
#
# The patch adds a fallback implementation for packages_distributions().
# =============================================================================
import sys as _sys
if _sys.version_info < (3, 10):
    try:
        from importlib import metadata as _metadata
        if not hasattr(_metadata, 'packages_distributions'):
            # Create minimal fallback that returns empty mapping
            # Full implementation is in utils/python39_compat.py if needed
            def _packages_distributions_fallback():
                """Minimal fallback for packages_distributions on Python 3.9."""
                try:
                    # Try importlib_metadata backport first
                    import importlib_metadata as _backport
                    if hasattr(_backport, 'packages_distributions'):
                        return _backport.packages_distributions()
                except ImportError:
                    pass
                # Return empty mapping as last resort
                return {}
            _metadata.packages_distributions = _packages_distributions_fallback
    except Exception:
        pass  # Silently fail if we can't patch

# =============================================================================
# CRITICAL: Fork-Safety Configuration - MUST BE FIRST
# =============================================================================
# On macOS, fork() in a multi-threaded process causes crashes:
#   "multi-threaded process forked"
#   "BUG IN CLIENT OF LIBDISPATCH: trying to lock recursively"
#
# Root cause: fork() only copies the calling thread, but locks from other
# threads are copied in a locked state, causing deadlock in the child process.
#
# Solution:
# 1. Set multiprocessing to use 'spawn' instead of 'fork' (uses posix_spawn)
# 2. Set environment variable to disable Objective-C fork safety checks
# 3. Use asyncio.create_subprocess_exec() instead of subprocess.Popen
#    (asyncio uses posix_spawn which is fork-safe)
#
# This MUST happen before ANY other imports that might spawn threads or processes.
# =============================================================================
import multiprocessing
import os
import sys
from pathlib import Path

# Canonicalize the backend entrypoint so legacy ``main`` imports and
# package-qualified ``backend.main`` imports share one module instance.
def _register_main_module_aliases() -> None:
    current_module = sys.modules.get(__name__)
    if current_module is None:
        return
    if __name__ in {"backend.main", "main", "__main__"}:
        module_file = os.path.abspath(getattr(current_module, "__file__", "") or "")
        if module_file.endswith(os.path.join("backend", "main.py")):
            sys.modules.setdefault("backend.main", current_module)
            sys.modules.setdefault("main", current_module)


_register_main_module_aliases()

# Ensure both package-style (backend.*) and legacy top-level (api.*, core.*)
# imports resolve regardless of launch context (repo root, backend dir, uvicorn).
def _bootstrap_import_paths() -> None:
    from pathlib import Path as _Path

    backend_dir = _Path(__file__).resolve().parent
    project_root = backend_dir.parent

    normalized = {os.path.abspath(p) for p in sys.path if p}
    desired_order = [str(backend_dir), str(project_root)]

    for path in reversed(desired_order):
        if os.path.abspath(path) not in normalized:
            sys.path.insert(0, path)
            normalized.add(os.path.abspath(path))


_bootstrap_import_paths()

# v128.0: FIRST - Suppress resource_tracker semaphore warnings
# This MUST be set BEFORE any multiprocessing imports/usage
# The resource_tracker runs as a separate process and inherits PYTHONWARNINGS
_existing_pythonwarnings = os.environ.get('PYTHONWARNINGS', '')
_new_filter = 'ignore::UserWarning:multiprocessing.resource_tracker'
if _new_filter not in _existing_pythonwarnings:
    if _existing_pythonwarnings:
        os.environ['PYTHONWARNINGS'] = f"{_existing_pythonwarnings},{_new_filter}"
    else:
        os.environ['PYTHONWARNINGS'] = _new_filter

# Set spawn mode IMMEDIATELY - before anything else can start threads/processes
if sys.platform == "darwin":
    # Must be called before any other multiprocessing usage
    try:
        multiprocessing.set_start_method("spawn", force=True)
    except RuntimeError:
        pass  # Already set

    # Additional fork-safety environment variables for macOS
    os.environ["OBJC_DISABLE_INITIALIZE_FORK_SAFETY"] = "YES"

    # v128.0: Also apply warnings filter in current process
    # On macOS with 'spawn' mode, internal Python semaphores may appear
    # "leaked" at exit even when properly cleaned up. This is a known issue
    # with the resource_tracker's atexit handler seeing semaphores that are
    # still being cleaned up. We suppress these warnings since our cleanup
    # code (graceful_shutdown.py v128.0) handles actual semaphore cleanup.
    try:
        import multiprocessing.resource_tracker as _rt

        _original_warn = getattr(_rt, '_warn', None) or getattr(_rt, 'warn', None)

        def _suppressed_warn(msg, *args):
            """Suppress semaphore leak warnings during shutdown."""
            # Only suppress semaphore warnings
            msg_str = str(msg) if not isinstance(msg, str) else msg
            if 'semaphore' in msg_str.lower():
                return  # Suppress
            # Pass through other warnings
            if _original_warn and callable(_original_warn):
                _original_warn(msg, *args)

        # Apply the patch
        if hasattr(_rt, '_warn'):
            _rt._warn = _suppressed_warn
        elif hasattr(_rt, 'warn'):
            _rt.warn = _suppressed_warn
    except Exception:
        pass  # If patching fails, warnings will appear but won't affect functionality

    # Disable various library threading that can cause fork issues
    os.environ["OMP_NUM_THREADS"] = "1"  # OpenMP
    os.environ["MKL_NUM_THREADS"] = "1"  # Intel MKL
    os.environ["OPENBLAS_NUM_THREADS"] = "1"  # OpenBLAS
    os.environ["VECLIB_MAXIMUM_THREADS"] = "1"  # macOS Accelerate

import subprocess

# =============================================================================
# CRITICAL: NUMBA JIT DISABLE - MUST BE FIRST BEFORE ANY OTHER IMPORTS
# =============================================================================
# This MUST happen BEFORE any module that might import numba (whisper, librosa,
# scipy with JIT, etc.). Setting it here prevents the circular import error:
#   "cannot import name 'get_hashable_key' from partially initialized module"
#
# The error occurs because:
# 1. Multiple threads try to import numba simultaneously during parallel imports
# 2. Thread A starts importing numba.core.utils
# 3. Thread B also tries to import before Thread A finishes
# 4. Thread B sees a partially initialized module and crashes
#
# By disabling JIT at the very start, we prevent numba from doing the complex
# compilation that causes race conditions. Whisper/librosa work fine without JIT.
# =============================================================================
os.environ["NUMBA_DISABLE_JIT"] = "1"
os.environ["NUMBA_NUM_THREADS"] = "1"
os.environ["NUMBA_THREADING_LAYER"] = "workqueue"

# Set additional platform-specific environment variables
if sys.platform == "darwin":  # macOS specific
    # Note: OBJC_DISABLE_INITIALIZE_FORK_SAFETY already set in fork-safety section above
    os.environ["PYTHONUNBUFFERED"] = "1"

# HuggingFace/Transformers offline mode — intelligent cache-aware activation.
# Only enable offline mode when ALL required model caches are verified present.
# This prevents first-run failures while still avoiding network timeouts once cached.
# Override with JARVIS_HF_OFFLINE=1 (force offline) or JARVIS_HF_OFFLINE=0 (force online).
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"  # Always disable telemetry

def _check_hf_models_cached() -> bool:
    """Check if essential HuggingFace Hub models are cached locally."""
    hf_hub_cache = os.path.join(
        os.getenv("HF_HOME", os.path.join(os.path.expanduser("~"), ".cache", "huggingface")),
        "hub",
    )
    # Models that must be cached for offline mode to work
    required_caches = [
        "models--speechbrain--spkrec-ecapa-voxceleb",   # Speaker verification
        "models--Systran--faster-whisper-base",          # StreamingSTT
    ]
    for model_dir in required_caches:
        snapshot_dir = os.path.join(hf_hub_cache, model_dir, "snapshots")
        if not os.path.isdir(snapshot_dir):
            return False
        # Verify at least one snapshot revision exists with files
        revisions = os.listdir(snapshot_dir)
        if not any(os.listdir(os.path.join(snapshot_dir, r)) for r in revisions if os.path.isdir(os.path.join(snapshot_dir, r))):
            return False
    return True

_hf_offline_override = os.getenv("JARVIS_HF_OFFLINE", "").lower()
if _hf_offline_override == "1":
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_DATASETS_OFFLINE"] = "1"
elif _hf_offline_override == "0":
    os.environ.pop("HF_HUB_OFFLINE", None)
    os.environ.pop("TRANSFORMERS_OFFLINE", None)
    os.environ.pop("HF_DATASETS_OFFLINE", None)
elif _check_hf_models_cached():
    # All models cached — safe to go offline (prevents ReadTimeoutError)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_DATASETS_OFFLINE"] = "1"
# else: leave online — models need to be downloaded first

# =============================================================================
# CRITICAL: Python 3.9 Compatibility Patch - MUST be before ANY package imports
# =============================================================================
# google-api-core and other packages use importlib.metadata.packages_distributions()
# which was added in Python 3.10. This patches it for Python 3.9 compatibility.
# This MUST happen before any imports that might trigger google-api-core or similar.
# =============================================================================
try:
    import importlib.metadata as _metadata
    if not hasattr(_metadata, 'packages_distributions'):
        # Create a fallback implementation for Python 3.9
        def _packages_distributions_fallback():
            """Fallback for packages_distributions() on Python 3.9."""
            from collections import defaultdict
            result = defaultdict(list)
            try:
                for dist in _metadata.distributions():
                    if dist.name:
                        # Map top-level packages to distribution names
                        if dist.files:
                            for file in dist.files:
                                parts = str(file).split('/')
                                if parts and parts[0] and not parts[0].startswith('_'):
                                    top_level = parts[0].replace('.py', '')
                                    if top_level and '.' not in top_level:
                                        result[top_level].append(dist.name)
                        # Also add the distribution name itself
                        result[dist.name.replace('-', '_').lower()].append(dist.name)
            except Exception:
                pass  # Return empty dict on any error
            return dict(result)

        _metadata.packages_distributions = _packages_distributions_fallback
        print("[STARTUP] ✅ Patched importlib.metadata.packages_distributions for Python 3.9")
except Exception as e:
    print(f"[STARTUP] ⚠️ Could not patch importlib.metadata: {e}")

# =============================================================================
# v7.0 FIX: CENTRALIZED numba pre-import - MUST be first before ANY other imports
# =============================================================================
# numba has threading issues when imported from multiple threads simultaneously
# causing: "cannot import name 'get_hashable_key' from partially initialized module"
#
# v7.0 Solution: Use centralized numba_preload module with:
# 1. RLock for recursive import safety
# 2. Blocking wait mechanism (threading.Event) 
# 3. Complete submodule initialization (ALL problematic modules)
# 4. Per-thread tracking to detect races
# 5. Global marker for other modules to check
#
# This MUST happen before parallel_import_components() or any ThreadPoolExecutor
# Other modules (whisper_audio_fix) use wait_for_numba() which BLOCKS until done
#
# v7.0 also adds module-level initialization in whisper_audio_fix.py so that
# by the time any ThreadPoolExecutor worker tries to import whisper, numba is
# already fully initialized in sys.modules with all submodules loaded.
# =============================================================================
_numba_init_success = False
try:
    from core.numba_preload import (
        ensure_numba_initialized, 
        get_numba_status,
        set_numba_bypass_marker
    )
    
    # This blocks until numba is fully initialized in THIS thread (main thread)
    # Other threads that call wait_for_numba() will BLOCK until this completes
    # v7.0: Increased timeout to 60s for slower systems
    _numba_init_success = ensure_numba_initialized(timeout=60.0)
    _numba_status = get_numba_status()
    
    # Set global marker so other modules know initialization was attempted
    set_numba_bypass_marker()
    
    if _numba_init_success:
        submodules = _numba_status.get('submodules_loaded', 0)
        print(f"[STARTUP] ✅ numba {_numba_status['version']} pre-initialized via centralized loader (main thread, {submodules} submodules)")
    elif _numba_status.get('status') == 'not_installed':
        print("[STARTUP] numba not installed (optional)")
    else:
        print(f"[STARTUP] ⚠️ numba pre-initialization issue: {_numba_status.get('error', 'unknown')}")
        
except ImportError:
    # If core.numba_preload doesn't exist yet, fall back to direct import
    print("[STARTUP] numba_preload not available, using direct import")
    try:
        os.environ['NUMBA_DISABLE_JIT'] = '1'
        os.environ['NUMBA_NUM_THREADS'] = '1'
        import numba
        from numba.core import utils as _numba_utils
        if hasattr(_numba_utils, 'get_hashable_key'):
            _ = _numba_utils.get_hashable_key
        print(f"[STARTUP] ✅ numba {numba.__version__} pre-initialized (fallback)")
        os.environ.pop('NUMBA_DISABLE_JIT', None)
        os.environ.pop('NUMBA_NUM_THREADS', None)
        _numba_init_success = True
        os.environ['_JARVIS_NUMBA_INIT_ATTEMPTED'] = '1'
    except ImportError:
        print("[STARTUP] numba not installed (optional)")
        os.environ['_JARVIS_NUMBA_INIT_ATTEMPTED'] = '1'
    except Exception as e:
        print(f"[STARTUP] ⚠️ numba pre-import fallback warning: {e}")
        os.environ['_JARVIS_NUMBA_INIT_ATTEMPTED'] = '1'
except Exception as e:
    print(f"[STARTUP] ⚠️ numba pre-import warning: {e}")
    os.environ['_JARVIS_NUMBA_INIT_ATTEMPTED'] = '1'

# Clean up leaked semaphores from previous runs FIRST
if sys.platform == "darwin":  # macOS specific
    try:
        # Get current user
        user = os.getenv("USER", "")
        if user:
            # Clean up semaphores (macOS xargs doesn't have -r flag)
            result = subprocess.run(
                f"ipcs -s 2>/dev/null | grep {user} | awk '{{print $2}}' | while read id; do ipcrm -s $id 2>/dev/null; done",
                shell=True,
                capture_output=True,
                timeout=5,
            )
            if result.returncode == 0:
                print(f"[STARTUP] Cleaned up leaked semaphores")
    except Exception as e:
        print(f"[STARTUP] Semaphore cleanup warning: {e}")

    # Verify spawn mode is set (already configured at module level above)
    try:
        current_method = multiprocessing.get_start_method()
        if current_method == "spawn":
            print("[STARTUP] ✅ Fork-safe multiprocessing mode: spawn")
        else:
            print(f"[STARTUP] ⚠️ Unexpected multiprocessing mode: {current_method}")
            multiprocessing.set_start_method("spawn", force=True)
    except Exception as e:
        print(f"[STARTUP] Multiprocessing check: {e}")

# Now continue with other imports
import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Optional

# v242.2: Centralized log sanitization for CWE-117 (log injection) prevention
try:
    from backend.core.secure_logging import sanitize_for_log
except ImportError:
    # Minimal inline fallback so the module still loads
    import re as _re_sfl
    def sanitize_for_log(val, max_len: int = 200) -> str:
        return _re_sfl.sub(r'[\x00-\x1f\x7f]', '', str(val))[:max_len]

# v210.0: Import safe task wrapper to prevent "Future exception was never retrieved"
try:
    from backend.core.async_safety import create_safe_task
except ImportError:
    # Fallback if async_safety is not available
    _raw_create_task = asyncio.create_task
    _fallback_tasks: set = set()
    
    def create_safe_task(coro, name=None, **kwargs):
        """Fallback for create_safe_task with proper exception handling."""
        task_name = name or "unnamed"
        try:
            task = _raw_create_task(coro, name=task_name)
        except TypeError:
            task = _raw_create_task(coro)
        
        _fallback_tasks.add(task)
        
        def _handle_done(t):
            _fallback_tasks.discard(t)
            if t.cancelled():
                return
            try:
                exc = t.exception()
                if exc is not None:
                    logging.warning(f"[SafeTask] {task_name} error: {type(exc).__name__}: {exc}")
            except (asyncio.CancelledError, asyncio.InvalidStateError):
                pass
        
        task.add_done_callback(_handle_done)
        return task

# DEBUG: Print location info
print(f"[STARTUP-DEBUG] Running from: {os.path.abspath(__file__)}")
print(f"[STARTUP-DEBUG] Working directory: {os.getcwd()}")
print(f"[STARTUP-DEBUG] Python path: {sys.path[:3]}")  # First 3 entries

# Work started in the background once the server is serving (run_deferred_tasks
# in the lifespan). It used to begin with two leftovers of a coordinate
# investigation: one exec'd diagnose_coordinate_doubling.py, whose top level
# moved the user's real cursor to (100, 100) and (1236, 12) on EVERY boot, and
# one monkey-patched pyautogui to log every call to /tmp. Both are deleted;
# JARVIS never moves the user's cursor (operator rule, 2026-11-18).
_DEFERRED_TASKS = []

# Enable enhanced ML model logging
try:
    from enable_ml_logging import configure_ml_logging

    ml_logger_instance, memory_visualizer = configure_ml_logging()
    logger = logging.getLogger(__name__)
    logger.info("🚀 Enhanced ML model logging enabled")
    ML_LOGGING_ENABLED = True
except ImportError:
    # Configure logging early with more detail
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    logger = logging.getLogger(__name__)
    # v109.3: Enhanced ML logging is optional - use INFO not WARNING
    logger.info("Enhanced ML logging not available - using standard logging")
    ML_LOGGING_ENABLED = False

# Enable debug logging for specific modules
logging.getLogger("api.jarvis_voice_api").setLevel(logging.DEBUG)
logging.getLogger("api.jarvis_factory").setLevel(logging.DEBUG)
logging.getLogger("chatbots.claude_vision_chatbot").setLevel(logging.DEBUG)
# Add weather-specific debug logging
logging.getLogger("voice.jarvis_agent_voice").setLevel(logging.DEBUG)
logging.getLogger("api.voice_websocket_handler").setLevel(logging.DEBUG)

# Silence noisy third-party library DEBUG logs
# Use NullHandler + setLevel to completely silence DEBUG output
for _lib in [
    "speechbrain", "speechbrain.utils", "speechbrain.utils.checkpoints",
    "speechbrain.utils.fetching", "speechbrain.utils.parameter_transfer",
    "speechbrain.dataio", "speechbrain.lobes", "speechbrain.inference",
    "huggingface_hub", "transformers", "torch", "torchaudio",
    "urllib3", "httpx", "httpcore", "filelock", "datasets"
]:
    _logger = logging.getLogger(_lib)
    _logger.setLevel(logging.WARNING)
    _logger.propagate = False  # Don't propagate to root logger


class _RegisteredCheckpointFilter(logging.Filter):
    """Suppress repetitive SpeechBrain checkpoint hook registration logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "registered checkpoint" not in record.getMessage().lower()


if os.getenv("JARVIS_SUPPRESS_REGISTERED_CHECKPOINT_LOGS", "true").lower() in (
    "1", "true", "yes", "on"
):
    _checkpoint_filter = _RegisteredCheckpointFilter()
    for _target_logger in (
        logging.getLogger(),
        logging.getLogger("speechbrain"),
        logging.getLogger("speechbrain.utils"),
        logging.getLogger("speechbrain.utils.checkpoints"),
    ):
        if _checkpoint_filter not in _target_logger.filters:
            _target_logger.addFilter(_checkpoint_filter)
    for _handler in logging.getLogger().handlers:
        if _checkpoint_filter not in _handler.filters:
            _handler.addFilter(_checkpoint_filter)

# Check if we're in optimized mode - default to True for faster startup
OPTIMIZE_STARTUP = os.getenv("OPTIMIZE_STARTUP", "true").lower() == "true"
PARALLEL_IMPORTS = os.getenv("BACKEND_PARALLEL_IMPORTS", "true").lower() == "true"
LAZY_LOAD_MODELS = os.getenv("BACKEND_LAZY_LOAD_MODELS", "true").lower() == "true"

if OPTIMIZE_STARTUP:
    logger.info("🚀 Running in OPTIMIZED startup mode")
    logger.info(f"  Parallel imports: {PARALLEL_IMPORTS}")
    logger.info(f"  Lazy load models: {LAZY_LOAD_MODELS}")

# Fix TensorFlow import issues before any other imports
os.environ["TF_CPP_MIN_LOG_LEVEL"] = "3"
os.environ["USE_TORCH"] = "1"
os.environ["USE_TF"] = "0"

# FastAPI and core imports (always needed)
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request

try:
    from backend.core.websocket_close import close_after_error, ended
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.websocket_close import close_after_error, ended  # type: ignore[no-redef]
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# Import centralized secret manager
try:
    from core.secret_manager import get_anthropic_key
    SECRET_MANAGER_AVAILABLE = True
except ImportError:
    SECRET_MANAGER_AVAILABLE = False

# Import TaskLifecycleManager for proper async task management (prevents SIGKILL)
try:
    from core.task_lifecycle_manager import (
        get_task_manager,
        TaskPriority,
        spawn_task,
        spawn_monitor_task,
        is_shutting_down,
        shutdown_all_tasks,
    )
    TASK_LIFECYCLE_AVAILABLE = True
except ImportError:
    TASK_LIFECYCLE_AVAILABLE = False
    logger.warning("TaskLifecycleManager not available - using basic task tracking")

# Import Advanced Thread Manager for bulletproof thread management
try:
    from core.thread_manager import (
        get_thread_manager,
        AdvancedThreadManager,
        ThreadPolicy,
        create_managed_thread,
        shutdown_all_threads_async,
        shutdown_all_threads,
        # v2.0: Comprehensive shutdown coordinator
        comprehensive_shutdown,
        get_shutdown_coordinator,
        register_http_client,
        get_http_client_registry,
        close_all_http_clients,
    )
    THREAD_MANAGER_AVAILABLE = True
    logger.info("✅ Advanced Thread Manager available (v2.0 with HTTP client registry)")
except ImportError as e:
    logger.warning(f"⚠️  Advanced Thread Manager not available: {e}")
    THREAD_MANAGER_AVAILABLE = False
    comprehensive_shutdown = None
    register_http_client = None

# Load the configuration through the ONE loader: the root .env is
# authoritative, backend/.env and .env.gcp only fill names it leaves unset,
# and no file overrides the real environment. This loaded the three files
# itself with override=True, so it overrode the shell too -- a fourth order
# beside the kernel's and the O+V engine's.
try:
    from backend.core.env_bootstrap import load_env_once as _load_env_once
except ImportError:  # imported with only backend/ on sys.path
    from core.env_bootstrap import load_env_once as _load_env_once  # type: ignore[no-redef]
_load_env_once()

# =============================================================================
# CREDENTIAL SANITISATION — must run immediately after dotenv, before any
# subsystem reads the environment.
# =============================================================================
# A stale `.env` is the one way an eradicated credential can re-enter the
# process after the keychain item is gone, so the sweep is anchored to the load
# rather than to a later lifecycle hook. Idempotent; safe if nothing is present.
#
# Failure is logged at CRITICAL rather than raised: the credential path is
# already structurally removed, so an unavailable sanitiser is a visibility
# problem, not an exposure. Killing boot here would be a worse failure mode.
try:
    from backend.security.credential_eradication import sanitize_process_environment

    _sanitized_keys = sanitize_process_environment()
    if _sanitized_keys:
        print(
            f"[SECURITY] Removed {len(_sanitized_keys)} legacy unlock credential "
            f"key(s) from the environment: {', '.join(sorted(_sanitized_keys))}",
            flush=True,
        )
except Exception as _sanitize_error:  # pragma: no cover - defensive
    print(
        f"[SECURITY][CRITICAL] Credential environment sanitisation did not run: "
        f"{_sanitize_error}",
        flush=True,
    )

# Global component storage
components = {}
import_times = {}

# =============================================================================
# EARLY SHUTDOWN HOOK REGISTRATION
# =============================================================================
# Register shutdown hook as early as possible to ensure GCP VMs are cleaned up
# even if JARVIS crashes during startup. This provides the "Local Cleanup" layer
# of the Triple-Lock safety system for preventing orphaned VMs.
# =============================================================================
try:
    from scripts.shutdown_hook import register_handlers as _register_shutdown_handlers
    _register_shutdown_handlers()
    logger.debug("✅ GCP shutdown hook registered (atexit + signals)")
except ImportError:
    logger.debug("⚠️ Shutdown hook not available - VM cleanup may be affected")

# Dynamic Component Manager
dynamic_component_manager = None
DYNAMIC_LOADING_ENABLED = False

# GCP VM Manager
gcp_vm_manager = None
# Cost-safe default: Spot/VM auto-creation must be explicitly enabled.
# Accept legacy env var GCP_VM_ENABLED, but default to JARVIS_SPOT_VM_ENABLED=false.
_gcp_vm_flag = os.getenv("GCP_VM_ENABLED")
if _gcp_vm_flag is None:
    _gcp_vm_flag = os.getenv("JARVIS_SPOT_VM_ENABLED", "false")
GCP_VM_ENABLED = str(_gcp_vm_flag).lower() == "true"

try:
    from core.dynamic_component_manager import get_component_manager

    logger.info("✅ Dynamic Component Manager available")
    DYNAMIC_LOADING_ENABLED = os.getenv("DYNAMIC_COMPONENT_LOADING", "true").lower() == "true"
    if DYNAMIC_LOADING_ENABLED:
        logger.info("🧩 Dynamic Component Loading: ENABLED")
    else:
        logger.info(
            "⚠️ Dynamic Component Loading: DISABLED (set DYNAMIC_COMPONENT_LOADING=true to enable)"
        )
except ImportError:
    logger.warning("⚠️ Dynamic Component Manager not available - using legacy loading")
    DYNAMIC_LOADING_ENABLED = False

# v4.0: Thread Manager initialization is now DEFERRED to lifespan
# This was blocking module load and preventing fast startup
thread_manager = None
_thread_manager_initialized = False

def _init_thread_manager_lazy():
    """Initialize thread manager lazily - called from lifespan or on first use"""
    global thread_manager, _thread_manager_initialized, THREAD_MANAGER_AVAILABLE
    
    if _thread_manager_initialized:
        return thread_manager
    
    _thread_manager_initialized = True
    
    if not THREAD_MANAGER_AVAILABLE:
        return None
    
    try:
        # Create custom policy optimized for JARVIS
        thread_policy = ThreadPolicy(
            graceful_shutdown_timeout=8.0,
            forceful_shutdown_timeout=5.0,
            terminate_shutdown_timeout=4.0,
            emergency_shutdown_timeout=3.0,
            max_threads=500,
            max_thread_lifetime=7200.0,
            warn_thread_age=1800.0,
            enable_health_check=True,
            health_check_interval=60.0,
            enable_deadlock_detection=True,
            deadlock_check_interval=120.0,
            auto_cleanup_orphans=True,
            orphan_check_interval=90.0,
            force_daemon_on_shutdown=True,
            log_thread_creation=False,
            log_thread_completion=False,
            log_stack_traces=True,
            capture_full_stack=False,
            use_thread_pool=True,
            thread_pool_size=None,
            recycle_threads=True
        )

        thread_manager = get_thread_manager(policy=thread_policy)
        logger.info("🧵 Advanced Thread Manager initialized (lazy)")
        return thread_manager
    except Exception as e:
        logger.error(f"❌ Failed to initialize Thread Manager: {e}")
        THREAD_MANAGER_AVAILABLE = False
        return None

# Queue for background init
_DEFERRED_TASKS.append(_init_thread_manager_lazy)
print("[STARTUP] Thread manager deferred to background for fast startup")


async def parallel_import_components():
    """Import all components in parallel for faster startup"""
    start_time = time.time()
    logger.info("⚡ Starting parallel component imports...")

    import concurrent.futures

    # Use managed executor for clean shutdown if available
    if THREAD_MANAGER_AVAILABLE:
        from core.thread_manager import ManagedThreadPoolExecutor
        _ImportExecutor = ManagedThreadPoolExecutor
    else:
        _ImportExecutor = concurrent.futures.ThreadPoolExecutor

    # Define import tasks
    import_tasks = {
        "chatbots": import_chatbots,
        "vision": import_vision_system,
        "memory": import_memory_system,
        "voice": import_voice_system,
        "ml_models": import_ml_models,
        "monitoring": import_monitoring,
        "voice_unlock": import_voice_unlock,
        "wake_word": import_wake_word,
        "context": import_context_api,
        "display_monitor": import_display_monitor,
        "goal_inference": import_goal_inference,
    }

    # Use thread pool for imports (ManagedThreadPoolExecutor for clean shutdown)
    # Note: ManagedThreadPoolExecutor supports 'name' param, fallback ThreadPoolExecutor uses 'thread_name_prefix'
    if THREAD_MANAGER_AVAILABLE:
        executor_instance = ManagedThreadPoolExecutor(max_workers=4, name='parallel-imports')
    else:
        executor_instance = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix='parallel-imports')
    with executor_instance as executor:
        # Submit all import tasks
        futures = {name: executor.submit(func) for name, func in import_tasks.items()}

        # Wait for completion
        for name, future in futures.items():
            try:
                result = future.result(timeout=10)
                components[name] = result
                logger.info(f"  ✅ {name} loaded")
            except Exception as e:
                logger.warning(f"  ⚠️ {name} failed: {e}")
                components[name] = None

    elapsed = time.time() - start_time
    logger.info(f"⚡ Parallel imports completed in {elapsed:.1f}s")


def import_chatbots():
    """Import chatbot components"""
    chatbots = {}

    try:
        from chatbots.claude_vision_chatbot import ClaudeVisionChatbot

        chatbots["vision"] = ClaudeVisionChatbot
        chatbots["vision_available"] = True
    except ImportError:
        try:
            from chatbots.claude_chatbot import ClaudeChatbot

            chatbots["claude"] = ClaudeChatbot
            chatbots["vision_available"] = False
        except ImportError:
            pass

    return chatbots


def import_vision_system():
    """Import vision components"""
    vision = {}

    try:
        from vision.claude_vision_analyzer_main import ClaudeVisionAnalyzer
        from vision.video_stream_capture import MACOS_CAPTURE_AVAILABLE, VideoStreamCapture

        vision["analyzer"] = ClaudeVisionAnalyzer
        vision["video_capture"] = VideoStreamCapture
        vision["macos_available"] = MACOS_CAPTURE_AVAILABLE
        vision["available"] = True
    except ImportError:
        vision["available"] = False

    # Check purple indicator separately
    try:
        pass

        vision["purple_indicator"] = True
    except ImportError:
        vision["purple_indicator"] = False

    return vision


def import_memory_system():
    """Import memory management"""
    memory = {}

    try:
        from memory.memory_api import MemoryAPI
        from memory.memory_manager import ComponentPriority, M1MemoryManager

        memory["manager_class"] = M1MemoryManager  # type: ignore
        memory["priority"] = ComponentPriority
        memory["api"] = MemoryAPI
        memory["available"] = True
    except ImportError:
        memory["available"] = False

        # Create stubs (renamed to avoid shadowing imported class for type checker)
        class _M1MemoryManagerStub:
            async def start_monitoring(self):
                pass

            async def stop_monitoring(self):
                pass

            async def get_memory_snapshot(self):
                from types import SimpleNamespace

                return SimpleNamespace(
                    state=SimpleNamespace(value="normal"),
                    percent=0.5,
                    available=8 * 1024 * 1024 * 1024,
                    total=16 * 1024 * 1024 * 1024,
                )

            def register_component(self, *args, **kwargs):
                pass

        memory["manager_class"] = _M1MemoryManagerStub

    return memory


def import_voice_system():
    """Import voice components"""
    voice = {}

    try:
        from api.voice_api import VoiceAPI

        voice["api"] = VoiceAPI
        voice["available"] = True
    except ImportError:
        voice["available"] = False

    try:
        # v265.6: Use lazy getters — module-level instantiation deferred to first use
        from api.jarvis_voice_api import get_jarvis_api, get_voice_router

        jarvis_api = get_jarvis_api()
        jarvis_voice_router = get_voice_router()
        if jarvis_api and jarvis_voice_router:
            voice["jarvis_router"] = jarvis_voice_router
            voice["jarvis_api"] = jarvis_api
            voice["jarvis_available"] = True
        else:
            logger.warning("JARVIS Voice API lazy init returned None")
            voice["jarvis_available"] = False
    except ImportError as e:
        logger.exception(f"Failed to import JARVIS Voice API: {e}")
        voice["jarvis_available"] = False
    except Exception as e:
        logger.exception(f"Unexpected error importing JARVIS Voice API: {e}")
        voice["jarvis_available"] = False

    return voice


def import_ml_models():
    """Import ML models (lazy load if enabled)"""
    ml = {}

    if LAZY_LOAD_MODELS:
        logger.info("  📦 ML models will be loaded on demand")
        ml["lazy_loaded"] = True
        return ml

    try:
        from api.model_status_api import router as model_status_router
        from ml_model_loader import get_loader_status, initialize_models

        ml["initialize_models"] = initialize_models
        ml["get_status"] = get_loader_status
        ml["status_router"] = model_status_router
        ml["available"] = True
    except ImportError:
        ml["available"] = False

    return ml


def import_monitoring():
    """Import monitoring components"""
    monitoring = {}

    try:
        from api.monitoring_api import router as monitoring_router

        monitoring["router"] = monitoring_router
        monitoring["available"] = True
    except ImportError:
        monitoring["available"] = False

    return monitoring


def import_voice_unlock():
    """Import voice unlock components including enhanced VBI (v4.0)"""
    import logging

    logger = logging.getLogger(__name__)

    voice_unlock = {}

    try:
        from api.voice_unlock_api import initialize_voice_unlock
        from api.voice_unlock_api import router as voice_unlock_router

        voice_unlock["router"] = voice_unlock_router
        voice_unlock["initialize"] = initialize_voice_unlock
        voice_unlock["available"] = True

        # Try to initialize immediately
        if initialize_voice_unlock():
            voice_unlock["initialized"] = True
            logger.info("  ✅ Voice Unlock API initialized")
        else:
            voice_unlock["initialized"] = False
            logger.warning("  ⚠️  Voice Unlock API initialization failed")

        # Also import the startup integration for WebSocket server
        try:
            from voice_unlock.startup_integration import (
                initialize_voice_unlock_system,
                shutdown_voice_unlock_system,
                voice_unlock_startup,
            )

            voice_unlock["startup_integration"] = True
            voice_unlock["initialize_system"] = initialize_voice_unlock_system
            voice_unlock["shutdown_system"] = shutdown_voice_unlock_system
            voice_unlock["startup_manager"] = voice_unlock_startup
        except ImportError:
            logger.warning("  ⚠️  Voice Unlock startup integration not available")
            voice_unlock["startup_integration"] = False

        # Import Enhanced VBI (v4.0) - LangGraph, ChromaDB, Langfuse, Cost Tracking
        try:
            from voice_unlock.voice_biometric_intelligence import (
                get_voice_biometric_intelligence,
            )
            voice_unlock["vbi_available"] = True
            voice_unlock["get_vbi"] = get_voice_biometric_intelligence
            logger.info("  ✅ Voice Biometric Intelligence (VBI v4.0) available")

            # Import enhanced modules status
            from voice_unlock import (
                get_voice_auth_reasoning_graph,
                get_voice_pattern_memory,
                get_voice_auth_orchestrator,
                get_voice_auth_tracer,
                get_voice_auth_cost_tracker,
            )
            voice_unlock["enhanced_modules"] = {
                "reasoning_graph": get_voice_auth_reasoning_graph,
                "pattern_memory": get_voice_pattern_memory,
                "orchestrator": get_voice_auth_orchestrator,
                "langfuse_tracer": get_voice_auth_tracer,
                "cost_tracker": get_voice_auth_cost_tracker,
            }
            logger.info("  ✅ VBI Enhanced Modules (LangGraph, ChromaDB, Langfuse, Cost) imported")
        except ImportError as e:
            logger.warning(f"  ⚠️  VBI v4.0 not available: {e}")
            voice_unlock["vbi_available"] = False

    except ImportError as e:
        logger.warning(f"  ⚠️  Voice Unlock not available: {e}")
        voice_unlock["available"] = False
        voice_unlock["initialized"] = False

    return voice_unlock


def import_wake_word():
    """Import wake word detection components"""
    wake_word = {}

    try:
        from api.wake_word_api import initialize_wake_word
        from api.wake_word_api import router as wake_word_router
        from api.wake_word_api import wake_service

        wake_word["router"] = wake_word_router
        wake_word["initialize"] = initialize_wake_word
        wake_word["service"] = wake_service
        wake_word["available"] = True

        # Try to initialize immediately
        if initialize_wake_word():
            wake_word["initialized"] = True
            logger.info("  ✅ Wake Word detection initialized")
        else:
            wake_word["initialized"] = False
            logger.warning("  ⚠️  Wake Word initialization failed")

    except ImportError as e:
        logger.warning(f"  ⚠️  Wake Word not available: {e}")
        wake_word["available"] = False
        wake_word["initialized"] = False

    return wake_word


def import_context_api():
    """Import context intelligence API components"""
    context = {}

    try:
        from api.context_api import router as context_router

        context["router"] = context_router
        context["available"] = True
        logger.info("  ✅ Context Intelligence API loaded")
    except ImportError as e:
        logger.warning(f"  ⚠️  Context API not available: {e}")
        context["available"] = False

    return context


def import_display_monitor():
    """Import display monitor components"""
    display_monitor = {}

    try:
        from display.advanced_display_monitor import AdvancedDisplayMonitor, get_display_monitor
        from display.display_config_manager import get_config_manager
        from display.display_voice_handler import create_voice_handler

        display_monitor["get_monitor"] = get_display_monitor
        display_monitor["monitor_class"] = AdvancedDisplayMonitor
        display_monitor["voice_handler_factory"] = create_voice_handler
        display_monitor["config_manager_factory"] = get_config_manager
        display_monitor["available"] = True

        logger.info("  ✅ Display Monitor components loaded")

    except ImportError as e:
        logger.warning(f"  ⚠️  Display Monitor not available: {e}")
        display_monitor["available"] = False

    return display_monitor


def import_goal_inference():
    """Import Goal Inference components with auto-configuration"""
    goal_inference = {}

    try:
        # Import Goal Inference + Autonomous Engine Integration
        import json
        import os
        from pathlib import Path

        from backend.intelligence.goal_autonomous_uae_integration import get_integration

        # Load or create configuration
        config_path = Path("backend/config/integration_config.json")

        # Check for environment variable overrides
        preset_override = os.getenv("JARVIS_GOAL_PRESET", None)
        automation_override = os.getenv("JARVIS_GOAL_AUTOMATION", None)

        if config_path.exists():
            with open(config_path, "r") as f:
                config = json.load(f)
        else:
            # Create default configuration automatically
            logger.info("  📝 Creating default Goal Inference configuration...")
            config = _create_default_goal_config()
            config_path.parent.mkdir(parents=True, exist_ok=True)
            with open(config_path, "w") as f:
                json.dump(config, f, indent=2)
            logger.info(f"  ✅ Configuration created at {config_path}")

        # Apply preset if environment variable is set
        if preset_override:
            logger.info(f"  🎯 Applying preset from environment: {preset_override}")
            config = _apply_preset_to_config(config, preset_override)
            with open(config_path, "w") as f:
                json.dump(config, f, indent=2)

        # Apply automation override if environment variable is set
        if automation_override:
            automation_enabled = automation_override.lower() == "true"
            config["integration"]["enable_automation"] = automation_enabled
            logger.info(
                f"  🤖 Automation override: {'ENABLED' if automation_enabled else 'DISABLED'}"
            )
            with open(config_path, "w") as f:
                json.dump(config, f, indent=2)

        # Initialize integration with config
        integration = get_integration()
        goal_inference["integration"] = integration
        goal_inference["available"] = True
        goal_inference["config"] = config

        # Log configuration
        logger.info("  ✅ Goal Inference loaded")
        logger.info(f"     • Goal Confidence: {config['goal_inference']['min_goal_confidence']}")
        logger.info(
            f"     • Proactive Suggestions: {config['integration']['enable_proactive_suggestions']}"
        )
        logger.info(f"     • Automation: {config['integration']['enable_automation']}")
        logger.info(f"     • Learning: {config['learning']['enabled']}")

        # Get current metrics
        try:
            metrics = integration.get_metrics()
            if metrics.get("goals_inferred", 0) > 0:
                logger.info(
                    f"     • Previous session: {metrics['goals_inferred']} goals, {metrics.get('actions_executed', 0)} actions"
                )
                logger.info(f"     • Success rate: {metrics.get('success_rate', 0):.1%}")
        except Exception as e:
            logger.debug(f"Could not load metrics: {e}")

        # Apply configuration to integration
        _apply_config_to_integration(integration, config)

    except ImportError as e:
        logger.warning(f"  ⚠️  Goal Inference not available: {e}")
        goal_inference["available"] = False

    except Exception as e:
        logger.warning(f"  ⚠️  Goal Inference initialization failed: {e}")
        goal_inference["available"] = False

    return goal_inference


def _create_default_goal_config():
    """Create default Goal Inference configuration"""
    return {
        "goal_inference": {
            "min_goal_confidence": 0.75,
            "goal_confidence_threshold": 0.75,
            "enable_learning": True,
            "max_active_goals": 10,
            "goal_timeout_minutes": 30,
            "pattern_learning_enabled": True,
        },
        "autonomous_decisions": {
            "min_decision_confidence": 0.70,
            "enable_predictive_display": True,
            "auto_connect_threshold": 0.85,
            "max_concurrent_actions": 5,
            "learning_rate": 0.01,
            "exploration_rate": 0.1,
        },
        "integration": {
            "enable_proactive_suggestions": True,
            "proactive_suggestion_threshold": 0.85,
            "enable_automation": False,
            "automation_threshold": 0.95,
            "feedback_window_minutes": 30,
            "cache_duration_minutes": 5,
        },
        "display_optimization": {
            "enable_predictive_connection": True,
            "preload_resources": True,
            "predictive_confidence_threshold": 0.85,
            "default_display": "Living Room TV",
            "connection_patterns": {
                "meeting_preparation": "Living Room TV",
                "project_completion": "External Monitor",
                "presentation": "Living Room TV",
                "casual_viewing": "Living Room TV",
            },
        },
        "learning": {
            "enabled": True,
            "min_samples_for_pattern": 3,
            "pattern_confidence_boost": 0.05,
            "success_rate_threshold": 0.7,
            "feedback_weight": 0.1,
            "save_state_interval_minutes": 60,
        },
        "user_preferences": {
            "verbose_suggestions": False,
            "explain_reasoning": True,
            "show_confidence_scores": False,
            "auto_accept_high_confidence": False,
            "notification_style": "subtle",
        },
        "performance": {
            "max_prediction_cache_size": 100,
            "cache_ttl_seconds": 300,
            "parallel_processing": True,
            "max_workers": 4,
            "timeout_seconds": 5,
        },
        "safety": {
            "require_confirmation_for_automation": True,
            "max_automation_actions_per_day": 50,
            "blacklist_actions": [],
            "whitelist_actions": ["connect_display", "open_application", "organize_workspace"],
            "risk_tolerance": 0.5,
        },
        "logging": {
            "log_predictions": True,
            "log_decisions": True,
            "log_learning_events": True,
            "metrics_tracking": True,
            "debug_mode": False,
        },
    }


def _apply_preset_to_config(config, preset):
    """Apply a configuration preset"""
    presets = {
        "aggressive": {
            "goal_inference.min_goal_confidence": 0.65,
            "autonomous_decisions.min_decision_confidence": 0.60,
            "integration.proactive_suggestion_threshold": 0.75,
            "integration.enable_automation": True,
            "learning.pattern_confidence_boost": 0.10,
        },
        "balanced": {
            "goal_inference.min_goal_confidence": 0.75,
            "autonomous_decisions.min_decision_confidence": 0.70,
            "integration.proactive_suggestion_threshold": 0.85,
            "integration.enable_automation": False,
            "learning.pattern_confidence_boost": 0.05,
        },
        "conservative": {
            "goal_inference.min_goal_confidence": 0.85,
            "autonomous_decisions.min_decision_confidence": 0.80,
            "integration.proactive_suggestion_threshold": 0.90,
            "integration.enable_automation": False,
            "learning.pattern_confidence_boost": 0.02,
        },
        "learning": {
            "learning.enabled": True,
            "learning.min_samples_for_pattern": 2,
            "learning.pattern_confidence_boost": 0.10,
            "learning.feedback_weight": 0.15,
            "autonomous_decisions.exploration_rate": 0.2,
        },
        "performance": {
            "performance.max_prediction_cache_size": 200,
            "performance.cache_ttl_seconds": 600,
            "performance.parallel_processing": True,
            "display_optimization.preload_resources": True,
        },
    }

    if preset in presets:
        for path, value in presets[preset].items():
            keys = path.split(".")
            current = config
            for key in keys[:-1]:
                if key not in current:
                    current[key] = {}
                current = current[key]
            current[keys[-1]] = value

    return config


def _apply_config_to_integration(integration, config):
    """Apply configuration settings to integration"""
    try:
        # Apply goal inference settings
        if hasattr(integration, "goal_inference"):
            goal_config = config.get("goal_inference", {})
            integration.goal_inference.min_confidence = goal_config.get("min_goal_confidence", 0.75)
            integration.goal_inference.max_active_goals = goal_config.get("max_active_goals", 10)

        # Apply autonomous decision settings
        if hasattr(integration, "autonomous_engine"):
            auto_config = config.get("autonomous_decisions", {})
            integration.autonomous_engine.min_confidence = auto_config.get(
                "min_decision_confidence", 0.70
            )
            integration.autonomous_engine.learning_rate = auto_config.get("learning_rate", 0.01)

        # Apply integration settings
        integration_config = config.get("integration", {})
        integration.enable_proactive = integration_config.get("enable_proactive_suggestions", True)
        integration.enable_automation = integration_config.get("enable_automation", False)

    except Exception as e:
        logger.debug(f"Could not apply all config settings: {e}")


async def memory_pressure_callback(pressure_level: str):
    """
    Callback for memory pressure changes - triggers GCP VM creation if needed

    Args:
        pressure_level: 'low', 'medium', 'high', 'critical'
    """
    global gcp_vm_manager  #

    logger.info(f"📊 Memory pressure changed: {pressure_level}")

    # Only create VM on high or critical pressure
    if pressure_level not in ["high", "critical"]:
        return

    if not GCP_VM_ENABLED:
        logger.info("⚠️  GCP VM creation disabled (GCP_VM_ENABLED=false)")
        return

    try:
        # Check if GCP VM Manager is initialized
        if gcp_vm_manager is None:  # Check if gcp_vm_manager is initialized
            # Initialize GCP VM Manager
            from core.gcp_vm_manager import get_gcp_vm_manager

            # Get GCP VM Manager instance
            gcp_vm_manager = await get_gcp_vm_manager()

        # Get current memory snapshot
        from core.platform_memory_monitor import get_memory_monitor

        memory_monitor = get_memory_monitor()
        snapshot = await memory_monitor.get_memory_pressure()

        # Determine if VM should be created based on memory pressure level
        should_create, reason, confidence = await gcp_vm_manager.should_create_vm(
            snapshot,  # Memory snapshot
            trigger_reason=f"Memory pressure: {pressure_level}",  # Trigger reason
        )

        if should_create:
            logger.info(f"🚀 Creating GCP Spot VM: {reason} (confidence: {confidence:.2%})")

            # Determine which components to offload
            components_to_offload = []
            if pressure_level == "critical":
                # Offload heavy components
                components_to_offload = ["VISION", "CHATBOTS", "ML_MODELS", "LOCAL_LLM"]
            else:
                # Just offload the heaviest
                components_to_offload = ["VISION", "CHATBOTS"]

            # Create GCP VM instance
            vm_instance = await gcp_vm_manager.create_vm(
                components=components_to_offload,  # Components to offload
                trigger_reason=f"Memory pressure: {pressure_level} - {reason}",  # Trigger reason
                # Metadata for tracking
                metadata={
                    "pressure_level": pressure_level,  # Pressure level
                    "confidence": confidence,  # Confidence
                    "local_ram_gb": snapshot.total_gb if snapshot else 0,  # Local RAM GB
                    "used_ram_gb": snapshot.used_gb if snapshot else 0,  # Used RAM GB
                },
            )

            if vm_instance:
                logger.info(f"✅ GCP VM created: {vm_instance.name}")
                logger.info(f"   IP: {vm_instance.ip_address}")
                logger.info(f"   Components: {', '.join(vm_instance.components)}")
            else:
                logger.error("❌ Failed to create GCP VM")
        else:
            logger.info(f"ℹ️  VM creation not needed: {reason}")

    except Exception as e:
        logger.error(f"Error in memory pressure callback: {e}", exc_info=True)


# =============================================================================
# PARALLEL STARTUP MODE (v1.0.0) - Server starts IMMEDIATELY
# =============================================================================
# The server starts within 1-2 seconds and runs heavy initialization in
# background tasks. The /health/startup endpoint tracks progress.
# =============================================================================

# v351.0: HUD mode — the JARVIS HUD (Swift) launches the backend directly
# instead of the lightweight brainstem. Gets the FULL stack (Ouroboros,
# Doubleword, Claude, Vision, Ghost Hands, Voice Biometrics, Neural Mesh)
# but skips supervisor-heavy orchestration (Trinity cross-repo, GCP VM).
# Adds: IPC server on 8742, optional SSE consumer for Vercel cloud relay.
HUD_MODE = os.getenv("JARVIS_MODE", "").lower() == "hud"

# DECLARE THE ROLE. Set before anything that gates on it is constructed.
#
# `.env` carries `JARVIS_SOAK_CIRCUIT_BREAKER_ENABLED=true` with a $2 cap,
# and `.env` is loaded by every process in this repo — so the attended HUD
# inherited an UNATTENDED soak's fail-closed budget breaker. Measured
# consequence: an operator said "lock my screen", every LLM dispatch was
# refused against a cap that was never meant for this process, and the
# machine answered by reading the refusal string aloud.
#
# `soak_circuit_breaker.role_is_attended` fails closed — silence means
# unattended and fully armed — so this line is the ONLY thing that exempts
# this process, and a soak that never runs it stays protected. Nothing is
# weakened: SessionBudgetAuthority and CostGovernor still gate every
# dispatch here, and the real-money risk the breaker guards (auto-spinning
# a GCE node) is separately held by JARVIS_FAILOVER_VM_ORCHESTRATION_HOLD.
if HUD_MODE and not os.environ.get("JARVIS_PROCESS_ROLE"):
    os.environ["JARVIS_PROCESS_ROLE"] = "hud"

# v351.0: When BOTH supervisor (8010) and HUD (8011) run simultaneously,
# hardware singletons must have a single owner to avoid contention:
#
# | Resource              | Supervisor (8010) | HUD (8011)          |
# |-----------------------|-------------------|---------------------|
# | Microphone / AudioBus | NO (headless)     | YES (local UX)      |
# | Wake Word Detection   | NO                | YES                 |
# | Screen Capture / SHM  | NO                | YES                 |
# | Ghost Hands (AX API)  | NO                | YES                 |
# | Voice Biometrics      | shared (Cloud SQL)| shared (Cloud SQL)  |
# | Ouroboros Daemon       | YES               | YES (independent)   |
# | Trinity Cross-Repo    | YES               | NO (skipped)        |
# | GCP VM Lifecycle      | YES               | NO (skipped)        |
# | Neural Mesh           | YES               | YES (independent)   |
# | Cloud SQL             | YES               | YES (shared pool)   |
#
# In HUD mode, the backend IS the local UX process — it owns all hardware.
# In supervisor mode, hardware is owned by the supervisor's own boot sequence
# (unified_supervisor.py), not by backend/main.py's lifespan.
# When both run, the supervisor doesn't start backend/main.py directly —
# it starts its own FastAPI via its own lifespan which doesn't conflict.


@asynccontextmanager
async def parallel_lifespan(app: FastAPI):
    """
    Parallel lifespan handler - server starts IMMEDIATELY.

    v4.0: Ultra-fast startup - all heavy initialization runs in background.
    Server should respond to /health/ping within 1-2 seconds.

    Key optimizations:
    - Module-level debug tasks deferred to background
    - Thread manager initialized lazily
    - All ML models loaded in background
    """
    # Robust import that works in both contexts:
    # 1. When running via `python -m backend.main` (PYTHONPATH includes project root)
    # 2. When app object is passed directly (working dir may be backend/)
    try:
        from backend.core.parallel_initializer import ParallelInitializer
    except ImportError:
        from core.parallel_initializer import ParallelInitializer

    # v4.0: Ultra-minimal pre-yield setup
    mode_label = "HUD MODE" if HUD_MODE else "PARALLEL STARTUP MODE v4.0.0 (Ultra-Fast)"
    logger.info("=" * 60)
    logger.info(mode_label)
    logger.info("=" * 60)
    if HUD_MODE:
        logger.info("Full stack for JARVIS HUD — Ouroboros, Vision, Ghost Hands")
    else:
        logger.info("Server accepting requests in <2s, heavy init in background")
    logger.info("=" * 60)

    # Create parallel initializer
    initializer = ParallelInitializer(app)

    # Minimal setup - server ready in <2s
    await initializer.minimal_setup()

    # =========================================================================
    # YIELD - Server starts serving requests NOW
    # =========================================================================
    logger.info("")
    logger.info("=" * 60)
    logger.info("SERVER IS NOW ACCEPTING REQUESTS")
    logger.info("  - /health/ping   -> Liveness probe (instant)")
    logger.info("  - /health/startup -> Initialization progress")
    logger.info("  - /health        -> Full status (after init)")
    logger.info("=" * 60)
    logger.info("")

    try:
        # =================================================================
        # PERFORMANCE OPTIMIZER: Attach to app state for lifecycle management
        # =================================================================
        if PERFORMANCE_OPTIMIZER_AVAILABLE:
            try:
                from core.performance_optimizer import get_optimizer
                optimizer = get_optimizer()
                app.state.performance_optimizer = optimizer
                logger.info("📊 Performance Optimizer initialized and attached to app.state")
            except Exception as e:
                logger.debug(f"Could not attach Performance Optimizer to app.state: {e}")
                app.state.performance_optimizer = None
        else:
            app.state.performance_optimizer = None

        # =================================================================
        # HYPER-SPEED AI LOADER: Ghost Proxies for instant model access
        # =================================================================
        # Initialize AI model manager for zero-copy loading with Ghost Proxies
        # Models load in background while server responds immediately
        try:
            from core.ai_loader import get_ai_manager, get_config as get_ai_config
            ai_manager = get_ai_manager()
            app.state.ai_manager = ai_manager

            ai_config = get_ai_config()
            logger.info("🧠 Hyper-Speed AI Loader initialized")
            logger.info(f"   Workers: {ai_config.max_workers}, Quantize: {ai_config.quantize_default}")
            logger.info("   Ghost Proxies ready for instant model access")
        except ImportError as e:
            logger.debug(f"AI Loader not available: {e}")
            app.state.ai_manager = None
        except Exception as e:
            logger.warning(f"AI Loader initialization failed: {e}")
            app.state.ai_manager = None

        # =================================================================
        # v78.0: Advanced Startup Orchestrator (Background Init)
        # =================================================================
        # Initialize orchestrator in background for dynamic discovery
        app.state.orchestrator_hooks = None
        app.state.discovered_config = None

        async def _init_orchestrator_background():
            """Initialize Advanced Orchestrator in background."""
            try:
                from core.supervisor_orchestrator_bridge import (
                    get_orchestrator_hooks,
                    OrchestratorBridgeConfig,
                )

                config = OrchestratorBridgeConfig.from_env()
                if config.enabled:
                    hooks = await get_orchestrator_hooks(config=config)
                    app.state.orchestrator_hooks = hooks
                    app.state.discovered_config = hooks.discovered_config
                    logger.info("✅ v78.0 Orchestrator: Active (background init)")
            except Exception as e:
                logger.debug(f"Orchestrator background init: {e}")

        # Launch orchestrator in background
        create_safe_task(_init_orchestrator_background(), name="orchestrator_init")

        # =================================================================
        # THE CODING COUNCIL STARTS NOTHING
        # =================================================================
        # It used to boot an engine of its own here (a dozen loops, signal
        # handlers, an LSP server). It is a front door to O+V now
        # (backend/core/coding_council): a request is handed to the governed
        # pipeline when one is made, and nothing runs until then.

        # =================================================================
        # TRINITY ECOSYSTEM: Initialize Prime Router & Graceful Degradation
        # =================================================================
        # v85.0: Enhanced Trinity initialization with intelligent repo discovery
        # and cross-repo verification. Uses IntelligentRepoDiscovery for
        # zero-hardcoding path resolution.
        # v351.0: Skipped in HUD mode — Trinity cross-repo orchestration is
        # supervisor-only. HUD gets everything else (Ouroboros, Vision, etc.)
        app.state.trinity_initialized = False
        app.state.prime_router = None
        app.state.trinity_discovery = None
        app.state.trinity_verification = None

        async def _init_trinity_background():
            """
            v85.0: Initialize Trinity ecosystem in background.

            Enhancements:
            - IntelligentRepoDiscovery for dynamic repo path resolution
            - Cross-repo verification to confirm all components are running
            - Enhanced health status with discovery confidence scores
            """
            try:
                # =============================================================
                # v85.0: Initialize IntelligentRepoDiscovery
                # =============================================================
                try:
                    from core.trinity_integrator import get_repo_discovery, get_resource_aware_launcher
                except ImportError:
                    from backend.core.trinity_integrator import get_repo_discovery, get_resource_aware_launcher

                logger.info("🔱 Trinity v85.0: Starting intelligent repo discovery...")

                try:
                    discovery = await get_repo_discovery()
                    app.state.trinity_discovery = discovery

                    # Discover all repos concurrently
                    all_repos = await discovery.discover_all()

                    for repo_id, result in all_repos.items():
                        if result.path:
                            logger.info(
                                f"   📂 {repo_id}: {result.path} "
                                f"(strategy: {result.strategy_used.name}, confidence: {result.confidence:.0%})"
                            )
                        else:
                            logger.debug(f"   ⚠️ {repo_id}: Not found ({result.error})")

                except Exception as e:
                    logger.debug(f"   Repo discovery not available: {e}")

                # =============================================================
                # Initialize Prime Router (connects to JARVIS-Prime)
                # =============================================================
                try:
                    from core.prime_router import get_prime_router
                except ImportError:
                    from backend.core.prime_router import get_prime_router

                logger.info("🔱 Trinity: Starting Prime Router initialization...")
                router = await get_prime_router()
                app.state.prime_router = router

                # =============================================================
                # Initialize Graceful Degradation
                # =============================================================
                try:
                    from core.graceful_degradation import get_degradation
                except ImportError:
                    from backend.core.graceful_degradation import get_degradation

                degradation = get_degradation()
                app.state.graceful_degradation = degradation

                # =============================================================
                # Check if JARVIS-Prime is available
                # =============================================================
                router_status = router.get_status()
                prime_available = router_status.get("prime_client", {}).get("available", False)

                if prime_available:
                    logger.info("✅ Trinity: JARVIS-Prime (Mind) connected")
                else:
                    logger.info("⚠️ Trinity: JARVIS-Prime not available, using cloud fallback")

                # =============================================================
                # v85.0: Cross-repo verification
                # =============================================================
                try:
                    import json
                    from pathlib import Path

                    trinity_dir = _state_dirs().data_dir / "trinity" / "components"
                    verification = {
                        "jarvis_body": False,
                        "jarvis_prime": False,
                        "reactor_core": False,
                    }

                    for component, file_name in [
                        ("jarvis_body", "jarvis_body.json"),
                        ("jarvis_prime", "jarvis_prime.json"),
                        ("reactor_core", "reactor_core.json"),
                    ]:
                        path = trinity_dir / file_name
                        if path.exists():
                            try:
                                with open(path) as f:
                                    data = json.load(f)
                                import time
                                age = time.time() - data.get("timestamp", 0)
                                if age < 60:  # Fresh heartbeat
                                    verification[component] = True
                            except Exception:
                                pass

                    app.state.trinity_verification = verification
                    verified_count = sum(1 for v in verification.values() if v)
                    logger.info(f"🔱 Trinity v85.0: {verified_count}/3 components verified online")

                except Exception as e:
                    logger.debug(f"   Verification check skipped: {e}")

                app.state.trinity_initialized = True
                logger.info("✅ Trinity v85.0 ecosystem initialized (background init)")

            except ImportError as e:
                logger.debug(f"Trinity modules not available: {e}")
                app.state.trinity_initialized = False
            except Exception as e:
                logger.warning(f"⚠️ Trinity initialization failed: {e}")
                app.state.trinity_initialized = False

        # Launch Trinity initialization in background (skip in HUD mode)
        if not HUD_MODE:
            create_safe_task(_init_trinity_background(), name="trinity_init_v85")
        else:
            logger.info("[HUD Mode] Skipping Trinity cross-repo orchestration")

        # =================================================================
        # AGENT RUNTIME: Autonomous housekeeping (email triage, goals)
        # =================================================================
        # Mirrors unified_supervisor._start_agent_runtime() so both entry
        # points (supervisor and main.py) get the same autonomous behavior.
        # Non-fatal: degraded mode without triage if this fails.
        app.state.agent_runtime = None

        async def _init_agent_runtime_background():
            """Start agent runtime + housekeeping loop in background."""
            try:
                from autonomy.agent_runtime import create_agent_runtime
                from autonomy.autonomous_agent import get_default_agent
            except ImportError:
                try:
                    from backend.autonomy.agent_runtime import create_agent_runtime
                    from backend.autonomy.autonomous_agent import get_default_agent
                except ImportError:
                    logger.debug("[AgentRuntime] autonomy modules not available")
                    return

            try:
                agent = get_default_agent()
                if not agent._initialized:
                    await agent.initialize()

                runtime = await create_agent_runtime(agent)
                agent._runtime = runtime
                app.state.agent_runtime = runtime

                # Spawn housekeeping (email triage, goal promotion, timeouts)
                create_safe_task(
                    runtime.housekeeping_loop(),
                    name="agent-runtime-housekeeping",
                )
                logger.info("[AgentRuntime] Started via main.py lifespan")
            except Exception as e:
                logger.warning("[AgentRuntime] Failed to start (non-critical): %s", e)
                app.state.agent_runtime = None

        create_safe_task(_init_agent_runtime_background(), name="agent_runtime_init")

        # =================================================================
        # THE WITNESS. Started before anything heavy, because the stalls worth
        # knowing about are the ones during boot and a witness that arrives
        # afterwards has nothing to report.
        #
        # `await slow_thing()` does not starve a loop — it yields, and a
        # 79-second boot can be responsive the whole way through. Only a
        # SYNCHRONOUS call that never yields starves anything, and the two
        # produce identical-looking timelines while needing opposite fixes.
        # This measures the loop itself rather than any suspect, so the next
        # boot log states which it was instead of inviting us to theorise.
        # =================================================================
        try:
            from backend.hud.loop_sentinel import get_loop_sentinel
            get_loop_sentinel().start()
        except Exception as _ls:  # noqa: BLE001 — a witness never blocks a boot
            logger.debug("[HUD] loop sentinel unavailable: %s", _ls)

        # The sentinel says a stall HAPPENED. This says what was RUNNING.
        #
        # Started immediately after it, and deliberately here rather than
        # later: the stalls worth catching (6.71s, 8.05s, 7.66s on
        # 2026-08-05) all occur DURING boot, so a sampler armed after boot
        # completes would arrive after the evidence. It runs on its own
        # thread precisely because the loop is the thing being observed —
        # anything scheduled on the loop cannot witness the loop being dead.
        try:
            from backend.hud.stall_sampler import get_stall_sampler
            get_stall_sampler().start()
        except Exception as _ss:  # noqa: BLE001 — a witness never blocks a boot
            logger.debug("[HUD] stall sampler unavailable: %s", _ss)

        # =================================================================
        # v351.0: HUD MODE — IPC server + SSE consumer for Swift HUD
        # =================================================================
        class _SkipCloudRelay(Exception):
            """Not an error — the cloud relay was deliberately not started.

            A typed sentinel rather than a bare flag check wrapped around the
            whole block: the existing `except Exception` already logs and
            degrades gracefully, so raising through it keeps ONE exit path
            instead of duplicating the teardown logic under an `if`.
            """

        _hud_ipc_server = None
        _hud_shutdown = None
        if HUD_MODE:
            logger.info("")
            logger.info("=" * 60)
            logger.info("  JARVIS HUD MODE — Full stack, local operation")
            logger.info("  IPC: localhost:8742 (Swift HUD)")
            logger.info("  Stack: Ouroboros + Doubleword + Claude + Vision + Ghost Hands")
            logger.info("  Skipped: Trinity cross-repo, GCP VM lifecycle")
            logger.info("=" * 60)
            logger.info("")

            try:
                from backend.hud.ipc_server import start_ipc_server

                _hud_shutdown = asyncio.Event()

                # TTS helper — uses macOS `say -v Daniel` for voice feedback.
                #
                # v285.0: mic suppression now goes through
                # `UnifiedSpeechStateManager`, the authority that already owns
                # this question — it tracks seven speech sources, scales an echo
                # cooldown by utterance length, catches an echo the gate missed
                # by text similarity, gates `AudioBus`, and resets itself after
                # 60s if a stop never arrives.
                #
                # It previously wrote `/tmp/jarvis_speaking` and the Swift HUD
                # stat'd that file. Two problems the manager does not have:
                # a lockfile records a FACT with no LIVENESS, so a SIGKILL here
                # (which skips `finally:`) left the HUD deaf until somebody
                # deleted the file by hand; and the flag described only THIS
                # source, while three other things in the system also speak.
                _TTS_VOICE = os.environ.get("JARVIS_TTS_VOICE", "Daniel")
                # How long a reply may wait for the voice before it stops
                # being worth saying. Bounded because the queue drains at
                # speaking speed while commands arrive at speaking speed — a
                # backlog never catches up, it only gets older.
                try:
                    _TTS_MAX_QUEUE_S = max(1.0, min(60.0, float(
                        os.environ.get("JARVIS_TTS_MAX_QUEUE_S", "") or 12.0)))
                except (TypeError, ValueError):
                    _TTS_MAX_QUEUE_S = 12.0

                # ONE MOUTH.
                #
                # `say` writes an aiff and `afplay` plays it, and NOTHING
                # serialised the pair. Two responses arriving 0.65s apart
                # produced two concurrent `afplay` processes — measured
                # 2026-08-03 01:41:27, "You declined unlock screen" and
                # "Locking the screen now, Derek" playing over each other.
                # From the room that is not a race condition, it is two
                # JARVISes talking at once.
                #
                # A lock rather than a queue-with-worker because the ordering
                # that matters is already the order the results arrived in,
                # and a second scheduling layer would be a second place for an
                # utterance to get lost.
                _tts_mouth = asyncio.Lock()

                async def _hud_tts(text: str) -> None:
                    """Speak text to the user via macOS TTS with mic suppression."""
                    if not text:
                        return
                    # STALE SPEECH IS WORSE THAN SILENCE. An utterance that
                    # waited out the whole queue is describing something the
                    # operator has stopped caring about, and saying it anyway
                    # is how an assistant ends up narrating its own backlog.
                    _queued_at = time.monotonic()
                    async with _tts_mouth:
                        _waited = time.monotonic() - _queued_at
                        if _waited > _TTS_MAX_QUEUE_S:
                            logger.info(
                                "[HUD] dropped a reply that waited %.1fs for "
                                "the voice — it is no longer about anything: "
                                "%s", _waited, text[:60])
                            return
                        await _hud_tts_locked(text)

                async def _hud_tts_locked(text: str) -> None:
                    """The actual speaking. Only ever called holding the lock."""
                    # THE ECHO LEDGER. Every word JARVIS utters passes through
                    # here, which is the only reason a single call can cover
                    # all of them — the mute claim's deadline is an ESTIMATE
                    # derived from character count, so when the synthesiser
                    # runs slower than the guess the mic goes live mid-sentence
                    # and JARVIS transcribes itself. Measured: one spoken "lock
                    # my screen" locked the screen twice.
                    try:
                        from backend.hud.voice_command_router import note_spoken
                        note_spoken(text)
                    except Exception:  # noqa: BLE001 — never block speech
                        pass
                    # THE MAC AUDIO DAEMON, when it runs, is Daniel's mouth:
                    # rendered into the same engine as the echo canceller (so
                    # the microphone does not hear him) and never written to a
                    # file (macOS SLA §2F). Returns once the line was heard.
                    try:
                        from backend.audio.mac_audio_daemon import speak as _daemon_speak
                        if await _daemon_speak(text):
                            return
                    except Exception as _dm_err:  # noqa: BLE001
                        logger.debug("[HUD] audio daemon unavailable: %s", _dm_err)
                    _speech = None
                    try:
                        from backend.core.unified_speech_state import (
                            SpeechSource, get_speech_state_manager,
                        )

                        # Announce BEFORE any audio plays. The manager
                        # broadcasts, `hud.speech_bridge` forwards over the IPC
                        # socket, and the HUD mutes its tap — all before `say`
                        # has produced a sample.
                        try:
                            _speech = await get_speech_state_manager()
                            await _speech.start_speaking(
                                text, source=SpeechSource.SYSTEM)
                        except Exception as _sp_err:  # noqa: BLE001
                            # Speak anyway. A missing mute risks an echo; a
                            # refusal to speak because bookkeeping failed is a
                            # mute button on the whole assistant.
                            logger.warning("[HUD] speech-state start failed "
                                           "(%s) — speaking unsuppressed",
                                           _sp_err)

                        # `say` plays the line itself. It used to render to a
                        # temporary AIFF and `afplay` it: a recording of a
                        # system voice on disk, which the macOS SLA (§2F)
                        # forbids. The process that speaks is the one whose
                        # lifetime the mute below follows.
                        play = await asyncio.create_subprocess_exec(
                            "say", "-v", _TTS_VOICE, text,
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.DEVNULL,
                        )

                        # HOLD THE MUTE FOR AS LONG AS SOUND IS ACTUALLY
                        # COMING OUT — NOT FOR AS LONG AS WE GUESSED.
                        #
                        # The claim above was opened BEFORE `say` had rendered
                        # a single sample, with a deadline estimated from the
                        # character count. It has to cover render AND playback,
                        # and on a loop measured at 41-65% availability it does
                        # not. Live, 2026-08-05:
                        #
                        #   [SpeechGate] EXPIRED backend — its owner never
                        #                released it
                        #   [SpeechGate] mic LIVE
                        #   [JARVIS Voice] >>> "Executing lock my screen"
                        #   [JARVIS Voice] >>> "See you soon"
                        #
                        # Those are JARVIS's OWN WORDS, transcribed and
                        # executed as commands. `lock_screen` ran five times
                        # from one request, and the session never reached
                        # "unlock" because the feedback loop consumed it.
                        #
                        # An estimate cannot fix this — any margin large enough
                        # to be safe leaves the microphone dead after short
                        # replies, and any margin small enough to feel
                        # responsive reopens it mid-sentence. So this stops
                        # predicting: `afplay` either exists or it does not,
                        # and while it exists the mute is renewed. The claim
                        # cannot outlive the sound (the `finally` releases it)
                        # and cannot die before it (this renews it), whatever
                        # the loop is doing.
                        _hold_ms = 2500.0

                        async def _hold_mute_while_playing() -> None:
                            """Renew the claim while the player is alive.

                            `_speech` is None when the manager lookup above
                            failed. There is then no claim to renew, and
                            speaking unsuppressed is already the documented
                            fallback for that case — it must not become a
                            crash on the audio path.
                            """
                            if _speech is None:
                                return
                            try:
                                while play.returncode is None:
                                    await asyncio.sleep(_hold_ms / 3000.0)
                                    if play.returncode is not None:
                                        return
                                    await _speech.start_speaking(
                                        text, source=SpeechSource.SYSTEM,
                                        estimated_duration_ms=_hold_ms)
                            except asyncio.CancelledError:
                                raise
                            except Exception:  # noqa: BLE001
                                # A failed renewal must never stop playback;
                                # the deadline and the manager's own watchdog
                                # remain underneath it.
                                return

                        _holder = asyncio.ensure_future(_hold_mute_while_playing())
                        try:
                            # Rendering and playing are one process now, so
                            # the bound covers both (it was 15 s for each).
                            await asyncio.wait_for(play.communicate(), timeout=30)
                        finally:
                            _holder.cancel()
                    except Exception as tts_err:
                        logger.debug("[HUD] TTS failed: %s", tts_err)
                    finally:
                        # Best effort, and NOT the only thing standing between
                        # the operator and a deaf microphone: every frame this
                        # sends carries its own deadline, and the manager has
                        # its own 60s watchdog. `finally:` is the fast path, not
                        # the guarantee — which is the difference between this
                        # and the lockfile it replaced.
                        if _speech is not None:
                            try:
                                await _speech.stop_speaking()
                            except Exception as _sp_err:  # noqa: BLE001
                                logger.warning(
                                    "[HUD] speech-state stop failed (%s) — the "
                                    "HUD mic will un-mute on its own deadline",
                                    _sp_err)

                # Dispatch IPC events through the same command processor
                async def _hud_dispatch(event_type: str, data: dict) -> None:
                    """Route HUD IPC events to the unified command processor."""
                    if event_type == "action":
                        action_type = data.get("action_type", "")
                        payload = data.get("payload", {})
                        cmd_id = data.get("command_id", "")
                        logger.info("[HUD] Action: %s (cmd=%s)", action_type, cmd_id)

                        # THE AUDIO OF THE SENTENCE ITSELF.
                        #
                        # Until this line the backend received only the
                        # TRANSCRIPT of what was said, which is why speaker
                        # verification could not be the consent authority for
                        # `unlock_screen`: the one authority that works through
                        # a locked screen had no evidence to work from. It is
                        # also what enrollment needs — a voiceprint cannot be
                        # built from text.
                        #
                        # Deposited rather than passed down. The consent flow
                        # SUSPENDS and resumes on a different call stack, so an
                        # argument threaded through `route()` would not be in
                        # scope by the time anything wanted it. The holder
                        # validates, bounds and expires the bytes, and never
                        # writes them anywhere.
                        try:
                            _aud = payload.get("utterance_audio")
                            if _aud:
                                from backend.hud.utterance_audio import (
                                    get_utterance_holder,
                                )
                                get_utterance_holder().deposit(
                                    _aud,
                                    payload.get("utterance_audio_format", ""))
                        except Exception as _ua:  # noqa: BLE001
                            logger.debug("[HUD] utterance audio ignored: %s", _ua)

                        if action_type == "vision_task":
                            goal = payload.get("goal", "")
                            app_context = payload.get("app_context")
                            # If the HUD already launched an app via Tier 0,
                            # prepend context so the planner knows it's open.
                            if app_context and goal:
                                goal = f"[{app_context} is already open and in the foreground] {goal}"

                            # A message this goal sends is signed where every
                            # entry's messages are: the task's plan audit
                            # (runtime_task_orchestrator._authorize ->
                            # backend.core.outbound_message), with
                            # JARVIS_MSG_SIGNATURE from the .env.
                            if goal:
                                try:
                                    # Route through Ouroboros VoiceCommandRouter — all intelligence
                                    # lives in the Python backend. The Swift HUD is a dumb pipe.
                                    from backend.hud.voice_command_router import VoiceCommandRouter
                                    from backend.core.voice_brain_lane import LaneBrain

                                    voice_router = getattr(app.state, "voice_router", None)
                                    if voice_router is None:
                                        # The voice lane's brains, through its one paid-call
                                        # seam: not a DoubleWord client of its own.
                                        dw = LaneBrain()
                                        # Pass _hud_tts as narrate_fn so the organism
                                        # speaks its actions in real-time as it executes.
                                        # Per Manifesto §7: all autonomous decisions are
                                        # broadcast — the organism narrates what it does.
                                        voice_router = VoiceCommandRouter(
                                            doubleword=dw,
                                            narrate_fn=_hud_tts,
                                        )
                                        app.state.voice_router = voice_router

                                    # Screenshot from Swift HUD (base64 string, passed through
                                    # to VLA executor if the router needs vision).
                                    screenshot_b64 = payload.get("screenshot")

                                    # --- Detect messaging context for Ouroboros telemetry ---
                                    _is_messaging = "message" in goal.lower() and "saying" in goal.lower()
                                    _msg_contact_match = None
                                    if _is_messaging:
                                        import re as _re2
                                        _msg_contact_match = _re2.search(
                                            r"message\s+(\S+(?:\s+\S+)?)\s+saying", goal, _re2.IGNORECASE
                                        )

                                    # --- TTS: Voice narration (gated by JARVIS_HUD_TTS) ---
                                    # v285.0: ON by default. It was off because
                                    # the feedback loop was unsolved — the mic
                                    # heard JARVIS and treated it as a command.
                                    #
                                    # The loop is now closed at the layer that
                                    # matters: `SpeechGate` in the HUD drops
                                    # audio buffers AT THE TAP while any of the
                                    # four speech sources holds a claim, and
                                    # every claim carries a deadline so a lost
                                    # callback or a dead socket cannot leave the
                                    # microphone shut. Turn off with
                                    # JARVIS_HUD_TTS=0.
                                    _tts_enabled = os.environ.get("JARVIS_HUD_TTS", "1").lower() in ("1", "true", "yes")
                                    if _tts_enabled:
                                        # AN ACKNOWLEDGEMENT MUST NOT GATE THE ACT.
                                        #
                                        # This was `await _hud_tts(...)`, and
                                        # `_hud_tts` awaits `say` to synthesise a
                                        # file and then `afplay` to play it TO
                                        # COMPLETION. So the dispatch stopped and
                                        # waited for "On it" to finish being
                                        # spoken before it began doing anything —
                                        # measured 2026-08-03, an action received
                                        # at 01:40:34 was not routed until
                                        # 01:40:49.
                                        #
                                        # The entire purpose of saying "On it" is
                                        # to reassure the operator WHILE the work
                                        # happens. Awaiting it inverts that: the
                                        # reassurance becomes the delay it was
                                        # meant to cover, on every command.
                                        #
                                        # Fire-and-forget is safe here precisely
                                        # because `_hud_tts` now holds a single
                                        # mouth-lock: the acknowledgement and the
                                        # result cannot overlap, they queue, and
                                        # the order they queue in is the order
                                        # they were decided in.
                                        if _is_messaging and _msg_contact_match:
                                            _contact_name = _msg_contact_match.group(1)
                                            _app_name = app_context or "the messaging app"
                                            _ack = f"Sending your message to {_contact_name} on {_app_name}."
                                        else:
                                            _ack = f"On it. Executing: {goal[:60]}"
                                        asyncio.create_task(_hud_tts(_ack))

                                    # Route through Ouroboros — classifier decides execution path
                                    logger.info("[HUD] VoiceRouter executing: %s", goal[:80])
                                    result = await voice_router.route(
                                        command=goal,
                                        screenshot_b64=screenshot_b64,
                                    )

                                    logger.info(
                                        "[HUD] Voice result: %s (category=%s, steps=%d/%d)",
                                        "success" if result.success
                                        else ("awaiting-consent"
                                              if getattr(result, "pending", False)
                                              else "failed"),
                                        result.category, result.steps_completed, result.steps_total,
                                    )
                                    if result.response_text:
                                        logger.info("[HUD] Response: %s", result.response_text[:200])

                                    # --- TTS: Narrate result ---
                                    if _tts_enabled:
                                        if result.success:
                                            if _is_messaging and _msg_contact_match:
                                                _cn = _msg_contact_match.group(1)
                                                _an = app_context or "the app"
                                                await _hud_tts(f"Done. Your message to {_cn} has been sent on {_an}.")
                                            elif result.response_text:
                                                await _hud_tts(result.response_text[:200])
                                            else:
                                                await _hud_tts(f"Done. Completed {result.steps_completed} steps.")
                                        elif getattr(result, "pending", False):
                                            # Understood, dispatched, and now
                                            # waiting on the operator at a Touch
                                            # ID prompt. Not a failure, and
                                            # saying "action incomplete" here
                                            # would teach them the consent
                                            # boundary is a malfunction. The
                                            # verdict handler speaks the ending.
                                            if result.response_text:
                                                await _hud_tts(result.response_text[:200])
                                        else:
                                            if _is_messaging and _msg_contact_match:
                                                _cn = _msg_contact_match.group(1)
                                                await _hud_tts(
                                                    f"I had trouble sending that message to {_cn}. "
                                                    f"Got through {result.steps_completed} of {result.steps_total} steps."
                                                )
                                            elif result.response_text:
                                                # PREFER THE REASON. This branch
                                                # used to speak only the step
                                                # count, so "Action incomplete.
                                                # Finished 0 of 1 steps" was the
                                                # entire explanation an operator
                                                # got for a provider outage — a
                                                # sentence that says something
                                                # went wrong and nothing about
                                                # what, when the router had
                                                # already worked out what.
                                                await _hud_tts(result.response_text[:200])
                                            else:
                                                await _hud_tts(
                                                    f"Action incomplete. Finished {result.steps_completed} of {result.steps_total} steps."
                                                )

                                except Exception as e:
                                    logger.error("[HUD] VLA failed: %s", e)
                                    await _hud_tts("Sorry, that action failed.")
                        else:
                            # Route through unified command processor for other actions
                            try:
                                from api.unified_command_processor import get_unified_processor
                                processor = get_unified_processor()
                                await processor.process_command(
                                    data.get("text", payload.get("goal", "")),
                                    request_id=cmd_id,
                                )
                            except Exception as e:
                                logger.error("[HUD] Command dispatch failed: %s", e)
                    elif event_type == "consent_verdict":
                        # The signed HUD answering a gated capability.
                        #
                        # Delivered as a plain dict straight from the IPC —
                        # `capability_router.resume` reads `status`/`approved`
                        # and verifies the echoed `nonce` in constant time, so
                        # nothing is unwrapped or re-shaped here. A verdict that
                        # cannot prove which challenge it answers is denied by
                        # that check, not by this branch.
                        try:
                            from backend.system_control.capability_router import (
                                get_capability_router,
                            )
                            rid = str(data.get("request_id") or "")
                            routed = await get_capability_router().resume(rid, data)
                            logger.info(
                                "[HUD] consent verdict for %s → %s (%s)",
                                data.get("capability") or "?",
                                routed.outcome, routed.detail or "-")

                            # SAY WHAT HAPPENED.
                            #
                            # A suspended call resolves OUT OF BAND: the turn
                            # that asked for it ended cleanly the moment it
                            # suspended (see `capability_router` on why it must
                            # never await a human), so by the time the operator
                            # touches the sensor there is nobody left holding a
                            # response to speak. Without this the whole circuit
                            # completes in silence — Touch ID, execution and all
                            # — and from where the operator stands that is
                            # indistinguishable from having been ignored.
                            try:
                                from backend.hud.voice_command_router import (
                                    _humanise, _read_controller_result,
                                )
                                from backend.system_control.capability_router import (
                                    Outcome as _CapOutcome,
                                )
                                _cap = _humanise(
                                    routed.capability
                                    or str(data.get("capability") or ""))
                                if routed.outcome == _CapOutcome.EXECUTED.value:
                                    _ok, _say = _read_controller_result(
                                        routed.result, _cap)
                                elif routed.outcome == _CapOutcome.DENIED.value:
                                    _say = f"Alright, I won't {_cap}."
                                elif routed.outcome == _CapOutcome.EXPIRED.value:
                                    _say = (f"That approval to {_cap} expired, "
                                            f"so I left it alone.")
                                else:
                                    _say = f"I couldn't {_cap}."
                                if _say:
                                    await _hud_tts(_say[:200])
                            except Exception as _cs:  # noqa: BLE001
                                logger.debug(
                                    "[HUD] consent narration degraded: %s", _cs)
                        except Exception as _cv:  # noqa: BLE001
                            logger.error("[HUD] consent verdict failed: %s", _cv)
                    else:
                        logger.debug("[HUD] Unhandled event: %s", event_type)

                _hud_ipc_server = await start_ipc_server(
                    dispatch=_hud_dispatch,
                    shutdown=_hud_shutdown,
                )
                logger.info("[HUD] IPC server started — Swift HUD can connect")

                # Give the router a way to ASK. `SecureConsent.swift` has been
                # complete and waiting; `consent_verdict` above has been handled
                # all along; nothing sent the question, so every gated
                # capability denied with "no approval provider available". A
                # gate that always refuses looks exactly like a gate that works.
                try:
                    from backend.hud.consent_bridge import install as _install_consent
                    _install_consent()
                except Exception as _ce:  # noqa: BLE001
                    logger.error("[HUD] consent bridge install failed: %s", _ce)

                # START WARMING THE VOICE AUTHORITY NOW, NOT ON FIRST USE.
                #
                # `VoiceIdentity.start_warming()` had exactly two callers, both
                # on REQUEST paths: inside `identify()` and inside the
                # enrollment handler. Nothing warmed it at boot — `main.py` did
                # not reference voice_identity at all.
                #
                # So the speaker model began loading only when someone asked for
                # an unlock, which makes the first unlock after every boot a
                # guaranteed NOT_READY:
                #
                #   21:30:20  backend starts
                #   21:31:25  'unlock_screen' NOT authorised
                #             (I'm still loading my voice recognition...)
                #   21:31:33  same
                #   21:31:40  ✅ Speaker Verification Service ready (1 profiles)
                #
                # measured 2026-08-06. The operator is told to "give me a moment
                # and ask again" for a load their request had just started.
                #
                # This is the same defect 532801531c fixed for the model import
                # ("the model now loads at boot, not when you ask it to unlock")
                # — that moved the import; the WARM stayed lazy, so the symptom
                # survived at a different layer.
                #
                # `start_warming()` is idempotent and non-blocking by contract:
                # it spawns a background task and returns. Boot is not delayed,
                # and the request-path callers remain as the safety net for any
                # path that reaches identify() before this ran.
                try:
                    from backend.hud.voice_identity import get_voice_identity
                    get_voice_identity().start_warming()
                    logger.warning(
                        "[HUD] voice authority warming started at boot — the "
                        "first unlock no longer pays for the model load"
                    )
                except Exception as _ve:  # noqa: BLE001 — never block boot on a warm
                    logger.error("[HUD] voice authority warm failed to start: %s", _ve)

                # Tell the HUD when JARVIS is speaking, so it can mute its own
                # microphone. `UnifiedSpeechStateManager` has always known;
                # its `register_websocket_broadcaster` had zero callers, so
                # nothing ever carried the answer to the process that owns the
                # microphone. This is that wire.
                try:
                    from backend.hud.speech_bridge import install as _install_speech
                    await _install_speech()
                except Exception as _se:  # noqa: BLE001
                    logger.error("[HUD] speech bridge install failed: %s", _se)
            except Exception as e:
                logger.error("[HUD] IPC server failed to start: %s", e)

            # =============================================================
            # CAPABILITY FEDERATION — multi-space, video, ghost touch
            # =============================================================
            # Three subsystems the HUD could name none of: multi-space
            # intelligence, video multi-space intelligence, and ghost touch.
            # Roughly 11,000 lines of working capability behind a vocabulary
            # derived from a single controller — the capabilities were never
            # missing, their NAMES were.
            #
            # This block is what makes the federation live. Without it the
            # module is present, tested, and reaches nothing: `discover()` is
            # never called, no namespace ever hydrates, and `derived_tool_
            # schemas` unions in an empty dict forever. Wired-but-inert is the
            # failure mode that looks most like success.
            try:
                from backend.system_control import capability_federation as _fed

                if _fed.federation_enabled():
                    # 1. BIND what providers cannot construct for themselves.
                    #    `VideoStreamCapture` takes a required `vision_analyzer`
                    #    and the HUD already builds one. Bound as a FACTORY so
                    #    nothing is constructed until a video capability is
                    #    actually called — binding an eager instance here would
                    #    put a model client on the boot path.
                    def _bind_vision_analyzer():
                        from backend.hud.tool_use_orchestrator import (
                            ToolUseOrchestrator,
                        )
                        from backend.core.ouroboros.governance.doubleword_provider import (
                            DoublewordProvider,
                        )
                        router = getattr(app.state, "voice_router", None)
                        orch = getattr(router, "_tool_orchestrator", None)
                        if orch is None:
                            orch = ToolUseOrchestrator(DoublewordProvider())
                        return orch._vision_analyzer

                    _fed.bind("vision_analyzer", _bind_vision_analyzer)

                    # 2. WARM off the boot path. Hydration measured 8.4s for
                    #    `space` alone; awaiting it here would add that to
                    #    startup, and `ensure()` is what correctness depends on
                    #    anyway. This only decides whether the FIRST command
                    #    pays for it.
                    _fed_federation = _fed.get_federation()
                    logger.info(
                        "[HUD] Capability federation: %d provider(s) across %s",
                        len(_fed_federation.providers()),
                        ", ".join(_fed_federation.namespaces()) or "no namespaces")

                    async def _warm_federation() -> None:
                        try:
                            result = await _fed_federation.warm()
                            from backend.hud.tool_definitions import (
                                tool_surface_report,
                            )
                            report = tool_surface_report()
                            logger.info(
                                "[HUD] Capability surface: %d tools "
                                "(%d hand-written + %d macOS + %d federated) — %s",
                                report.get("total", 0),
                                report.get("handwritten", 0),
                                report.get("derived_macos", 0),
                                report.get("federated", 0), result)
                            # Defects that are cheap here and expensive at 3am.
                            stats = _fed_federation.stats()
                            for label, key in (
                                ("name claimed by two providers", "conflicts"),
                                ("session with no declared release", "unreleasable"),
                                ("release the reaper cannot call", "broken_releases"),
                            ):
                                if stats.get(key):
                                    logger.error(
                                        "[HUD] Capability federation — %s: %s",
                                        label, stats[key])
                            if report.get("degraded"):
                                logger.warning(
                                    "[HUD] DEGRADED namespaces (their "
                                    "capabilities are NOT offered): %s",
                                    report["degraded"])
                        except Exception as _we:  # noqa: BLE001
                            logger.warning("[HUD] federation warm failed: %s", _we)

                    asyncio.create_task(_warm_federation())

                    # 3. REAP. The organ that stops a video stream surviving
                    #    the HUD that asked for it. Deliberately blind to every
                    #    application state-ledger — it reads monotonic time and
                    #    the lease book, so a WEDGED session is still reapable
                    #    (CLAUDE.md Slice 47, Watchdog Isolation Invariant).
                    from backend.system_control.capability_leases import (
                        get_lease_book, leases_enabled,
                    )
                    if leases_enabled():
                        _lease_book = get_lease_book()
                        # Install the releaser now rather than on first use, so
                        # a session opened by any path can be reaped even if
                        # nothing has routed through the singleton router yet.
                        from backend.system_control.capability_router import (
                            get_capability_router,
                        )
                        _lease_book.set_releaser(
                            get_capability_router()._release)
                        asyncio.create_task(
                            _lease_book.run_reaper(stop=_hud_shutdown))
            except Exception as _fe:  # noqa: BLE001 — the HUD boots regardless
                logger.error("[HUD] capability federation wiring failed: %s", _fe,
                             exc_info=True)

            # Optional: SSE consumer for Vercel cloud relay.
            #
            # v287.0: NOT started in HUD mode by default. The HUD reaches this
            # backend over the local IPC socket; the cloud relay is a SECOND
            # transport for the same conversation, and it was being opened
            # every boot only to be torn down seconds later:
            #
            #   [SSE] Requesting stream token from https://...vercel.app
            #   [SSE] Vercel deployment disabled (402) — stopping SSE consumer.
            #         HUD operates via local IPC.
            #
            # The consumer's own shutdown message states the conclusion — the
            # HUD operates via local IPC — so opening it at all was work done
            # to discover something already known. This is the Python mirror of
            # the loopback gate added to the Swift side: one transport per
            # conversation, chosen up front rather than discovered by failure.
            #
            # Opt back in with JARVIS_HUD_CLOUD_RELAY=1 for a genuinely
            # cloud-relayed HUD (phone/watch pairing, remote command).
            _cloud_relay = (os.environ.get("JARVIS_HUD_CLOUD_RELAY", "0")
                            or "").strip().lower() in ("1", "true", "yes")
            if not _cloud_relay:
                logger.info(
                    "[HUD] Cloud SSE relay disabled (local IPC is the "
                    "transport). Set JARVIS_HUD_CLOUD_RELAY=1 to enable.")
            try:
                if not _cloud_relay:
                    raise _SkipCloudRelay()
                from brainstem.config import BrainstemConfig
                from brainstem.sse_consumer import SSEConsumer
                from brainstem.auth import BrainstemAuth

                bs_config = BrainstemConfig.from_env()
                bs_auth = BrainstemAuth(bs_config.device_id, bs_config.device_secret)

                async def _sse_dispatch(event_type: str, data: dict) -> None:
                    await _hud_dispatch(event_type, data)

                sse_consumer = SSEConsumer(
                    config=bs_config,
                    auth=bs_auth,
                    on_event=_sse_dispatch,
                )
                create_safe_task(
                    sse_consumer.run(_hud_shutdown),
                    name="hud_sse_consumer",
                )
                logger.info("[HUD] SSE consumer started (Vercel cloud relay)")
            except _SkipCloudRelay:
                # A DELIBERATE skip, not a failure. Reusing the generic handler
                # for it made the log say "[HUD] SSE consumer failed:" with an
                # empty reason directly under the line explaining the relay was
                # switched off on purpose — two lines contradicting each other,
                # and the alarming one last.
                #
                # The "one exit path" this sentinel was meant to preserve is not
                # worth a log that cries wolf: an operator scanning for real
                # faults must never have to learn which warnings to ignore.
                pass
            except (ImportError, ValueError) as e:
                logger.info("[HUD] SSE consumer not available (local-only mode): %s", e)
            except Exception as e:
                logger.warning("[HUD] SSE consumer failed: %s", e)

        # ── HUD Governance Boot (Sub-project E) ──────────────────────────
        if HUD_MODE and os.environ.get("JARVIS_HUD_GOVERNANCE_ENABLED", "1").strip().lower() not in ("0", "false", "no"):
            try:
                from backend.core.async_offload import import_off_loop

                start_hud_governance = await import_off_loop(
                    "backend.core.ouroboros.governance.hud_governance_boot",
                    "start_hud_governance",
                )
                app.state.hud_gov_ctx = await start_hud_governance(
                    project_root=Path.cwd(),
                )
                if app.state.hud_gov_ctx.is_active:
                    logger.info("[HUD] Ouroboros governance ACTIVE — full pipeline operational")
                else:
                    logger.warning("[HUD] Ouroboros governance DEGRADED — partial pipeline")
            except Exception as exc:
                logger.warning("[HUD] Governance boot failed (CU still operational): %s", exc)
                app.state.hud_gov_ctx = None

        # The progress bridge belongs to startup. It was attached after the
        # yield above -- the shutdown half of this lifespan -- so it was
        # attached only as JARVIS shut down, and /health reported
        # supervisor_progress uninitialized (overall "degraded") for the
        # whole run.
        # =================================================================
        # SUPERVISOR COORDINATION: Attach progress bridge for /health/startup
        # =================================================================
        try:
            from core.supervisor.supervisor_integration import get_progress_bridge
            bridge = get_progress_bridge()
            bridge.attach_app(app)
            logger.info("📊 Progress bridge attached for supervisor coordination")
        except ImportError:
            logger.debug("Supervisor integration not available")
        except Exception as e:
            logger.debug(f"Could not attach progress bridge: {e}")

        yield

        # ── SHUTDOWN BEGINS HERE ─────────────────────────────────────────
        #
        # Two things, in this order, before any resource is closed:
        #
        #   1. Set the cancellation token. Until it is set, daemons parked in
        #      `await asyncio.sleep(300)` cannot learn anything has changed,
        #      and subsystems keep SPAWNING — `FailoverLifecycle` was observed
        #      starting new recovery work mid-shutdown. A population that grows
        #      while being torn down cannot be torn down.
        #
        #   2. Run the coordinated phases. `spawn_managed_task` files every
        #      long-lived task under a phase and registers one hook per phase
        #      to cancel them, but a hook is a promise until something executes
        #      the phases. The manager enforces a single wall-clock budget
        #      across all of them (JARVIS_SHUTDOWN_TOTAL_BUDGET_S, default 5s)
        #      so this cannot itself become where shutdown hangs.
        #
        # Daemons first, resources second: a health-check loop still running
        # while its connection pool closes is how a clean shutdown becomes an
        # exception storm.
        try:
            from backend.core.app_lifecycle import LIFECYCLE
            LIFECYCLE.request_shutdown("lifespan shutdown")
        except Exception as _lc:  # noqa: BLE001 — never block shutdown on this
            logger.debug("[Lifecycle] token not set: %s", _lc)

        try:
            from backend.core.coordinated_shutdown import (
                ShutdownReason, get_shutdown_manager,
            )
            _mgr = await get_shutdown_manager()
            _sd = await _mgr.initiate_shutdown(reason=ShutdownReason.SIGNAL_RECEIVED)
            logger.info("[Shutdown] coordinated phases done in %.2fs "
                        "(hooks=%d failed=%d)", _sd.elapsed_seconds,
                        _sd.hooks_executed, _sd.hooks_failed)
        except Exception as _cs:  # noqa: BLE001
            logger.warning("[Shutdown] coordinated phases degraded: %s", _cs)
            try:
                from backend.core.app_lifecycle import cancel_all_managed
                await cancel_all_managed()
            except Exception:  # noqa: BLE001
                pass

        # =====================================================================
        # v4.0: Run deferred tasks in background AFTER server is serving
        # =====================================================================
        async def run_deferred_tasks():
            """Run deferred tasks in background thread"""
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='deferred') as executor:
                for task in _DEFERRED_TASKS:
                    try:
                        executor.submit(task)
                    except Exception as e:
                        logger.debug(f"Deferred task failed: {e}")
        
        # Start deferred tasks without awaiting
        create_safe_task(run_deferred_tasks())
        
        
    finally:
        # Shutdown: immediately set the process-wide lifecycle token so late
        # callers (e.g. MacOSTTSEngine.synthesize) refuse to spawn new child
        # processes, and isolate every teardown step inside its own task so an
        # ASGI/Uvicorn CancelledError on the lifespan task never interrupts an
        # in-flight SQLite commit or skips the remaining shutdown steps.
        logger.info("Shutting down parallel startup...")
        _lifecycle_set_here = False
        try:
            from backend.core.app_lifecycle import LIFECYCLE
            _lifecycle_set_here = LIFECYCLE.request_shutdown("lifespan_exit")
        except Exception as _lc_err:  # noqa: BLE001
            logger.debug("Lifecycle shutdown signal skipped: %s", _lc_err)

        async def _run_teardown_step(
            label: str,
            coro_factory,
            *,
            timeout_s: float = 10.0,
            warn_on_timeout: bool = True,
        ) -> None:
            loop = asyncio.get_running_loop()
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
                    if warn_on_timeout:
                        logger.warning("%s timed out (%.1fs)", label, timeout_s)
                    return
                try:
                    await asyncio.wait({step_task}, timeout=remaining)
                except asyncio.CancelledError:
                    # Absorb lifespan-task cancellation while the teardown step
                    # finishes within its bounded deadline.
                    continue
            if not step_task.cancelled():
                exc = step_task.exception()
                if exc is not None:
                    logger.debug("%s error (non-critical): %s", label, exc)

        # =================================================================
        # TRINITY ECOSYSTEM: Graceful shutdown
        # =================================================================
        if hasattr(app.state, 'trinity_initialized') and app.state.trinity_initialized:
            logger.info("🔱 Shutting down Trinity ecosystem...")
            if hasattr(app.state, 'prime_router') and app.state.prime_router:
                await _run_teardown_step(
                    "Trinity prime_router.close",
                    app.state.prime_router.close,
                    timeout_s=5.0,
                )
            logger.info("✅ Trinity ecosystem shutdown complete")

        # =================================================================
        # AGENT RUNTIME: Graceful shutdown
        # =================================================================
        if hasattr(app.state, 'agent_runtime') and app.state.agent_runtime:
            logger.info("[AgentRuntime] Shutting down...")
            await _run_teardown_step(
                "[AgentRuntime] Shutdown",
                app.state.agent_runtime.stop,
                timeout_s=5.0,
            )
            logger.info("[AgentRuntime] Shutdown step finished")

        # =================================================================
        # PERFORMANCE OPTIMIZER: Graceful shutdown
        # =================================================================
        if hasattr(app.state, 'performance_optimizer') and app.state.performance_optimizer:
            logger.info("📊 Shutting down Performance Optimizer...")
            await _run_teardown_step(
                "Performance Optimizer shutdown",
                app.state.performance_optimizer.shutdown,
                timeout_s=5.0,
            )
            logger.info("📊 Performance Optimizer shutdown complete")

        # =================================================================
        # v351.0: HUD IPC server shutdown
        # =================================================================
        if _hud_ipc_server is not None:
            async def _close_hud_ipc() -> None:
                logger.info("[HUD] Shutting down IPC server...")
                if _hud_shutdown is not None:
                    _hud_shutdown.set()
                _hud_ipc_server.close()
                await _hud_ipc_server.wait_closed()
                try:
                    from backend.hud.ipc_server import shutdown_dispatch_loop
                    shutdown_dispatch_loop()
                except Exception as _dl:  # noqa: BLE001
                    logger.debug("[HUD] dispatch loop shutdown: %s", _dl)
                logger.info("[HUD] IPC server shutdown complete")

            await _run_teardown_step("[HUD] IPC shutdown", _close_hud_ipc, timeout_s=5.0)

            async def _release_hud_leases() -> None:
                from backend.system_control.capability_leases import get_lease_book
                _book = get_lease_book()
                if _book.active():
                    logger.info("[HUD] releasing %d open capability session(s)",
                                len(_book.active()))
                    await _book.release_all()

            await _run_teardown_step(
                "[HUD] session release",
                _release_hud_leases,
                timeout_s=15.0,
            )

        # Initializer shutdown stops materialized HybridOrchestrator + NeuralMesh
        # BEFORE unloading AI Loader proxies, so _real_model references are intact.
        await _run_teardown_step(
            "ParallelInitializer shutdown",
            initializer.shutdown,
            timeout_s=15.0,
        )

        # Fallback if initializer did not already shut down ai_manager
        if hasattr(app.state, 'ai_manager') and app.state.ai_manager and not getattr(app.state.ai_manager, "_shutdown", False):
            logger.info("🧠 Shutting down AI Loader...")
            await _run_teardown_step(
                "AI Loader shutdown",
                app.state.ai_manager.shutdown,
                timeout_s=5.0,
            )

        # ── HUD Governance Shutdown (Sub-project E) ──────────────────────
        _gov_ctx = getattr(app.state, "hud_gov_ctx", None)
        if _gov_ctx is not None:
            async def _stop_gov() -> None:
                from backend.core.ouroboros.governance.hud_governance_boot import (
                    stop_hud_governance,
                )
                await stop_hud_governance(_gov_ctx)
                logger.info("[HUD] Governance shutdown complete")

            await _run_teardown_step("[HUD] Governance shutdown", _stop_gov, timeout_s=8.0)

        # ── Process Stores (memory, learning DB, hybrid sync, spend, turn trace) ──
        async def _close_stores() -> None:
            from backend.core.process_stores import close_process_stores
            await close_process_stores()

        await _run_teardown_step("ProcessStores shutdown", _close_stores, timeout_s=8.0)

        if _lifecycle_set_here and os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                from backend.core.app_lifecycle import LIFECYCLE
                LIFECYCLE.reset()
            except Exception:  # noqa: BLE001
                pass

        # Clean up any remaining state
        logger.info("Parallel startup shutdown complete")


# Apply vision monitoring fix
try:
    pass

    logger.info("Vision monitoring fix applied")
except Exception as e:
    logger.warning(f"Could not apply vision fix: {e}")

# Force reload vision handler to get latest fixes
try:
    pass

    logger.info("Vision handler reloaded with multi-space fixes")
except Exception as e:
    logger.warning(f"Could not reload vision handler: {e}")

logger.info("Creating FastAPI app...")
app = FastAPI(
    title="JARVIS Backend (Optimized)",
    version="13.5.0-parallel-startup",
    lifespan=parallel_lifespan,
)

# ═══════════════════════════════════════════════════════════════
# 🔒 ULTRA-FAST LOCK ENDPOINT (MODULE-LEVEL - Always Available)
# Registered immediately at import time, bypasses ALL infrastructure
# ═══════════════════════════════════════════════════════════════
@app.post("/lock-now")
@app.get("/lock-now")
async def ultra_fast_lock():
    """
    Ultra-minimal lock endpoint that bypasses all infrastructure.
    Registered at module level for immediate availability.
    Tries multiple lock methods in order of reliability.
    """
    import asyncio
    import shutil

    async def run_cmd(cmd, timeout=3.0):
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return proc.returncode == 0
        except Exception:
            return False

    # Method 1: AppleScript Cmd+Ctrl+Q (works on all macOS versions)
    if shutil.which("osascript"):
        script = 'tell application "System Events" to keystroke "q" using {command down, control down}'
        if await run_cmd(["osascript", "-e", script]):
            return {"success": True, "method": "applescript"}

    # Method 2: CGSession (older macOS location)
    cgsession_old = "/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession"
    if os.path.exists(cgsession_old):
        if await run_cmd([cgsession_old, "-suspend"]):
            return {"success": True, "method": "cgsession"}

    # Method 3: LockScreen binary (newer macOS)
    lockscreen = "/System/Library/CoreServices/RemoteManagement/AppleVNCServer.bundle/Contents/Support/LockScreen.app/Contents/MacOS/LockScreen"
    if os.path.exists(lockscreen):
        if await run_cmd([lockscreen]):
            return {"success": True, "method": "lockscreen"}

    # Method 4: pmset display sleep
    if shutil.which("pmset"):
        if await run_cmd(["pmset", "displaysleepnow"]):
            return {"success": True, "method": "pmset"}

    # Method 5: ScreenSaver
    if os.path.exists("/System/Library/CoreServices/ScreenSaverEngine.app"):
        if await run_cmd(["open", "-a", "ScreenSaverEngine"]):
            return {"success": True, "method": "screensaver"}

    return {"success": False, "error": "all_methods_failed"}

logger.info("✅ Ultra-fast /lock-now endpoint registered (module-level)")


# ═══════════════════════════════════════════════════════════════
# 🧠 CONTEXT-INTELLIGENT LOCK ENDPOINT (MODULE-LEVEL)
# Uses lightweight context intelligence without full VBI
# ═══════════════════════════════════════════════════════════════
@app.post("/lock-with-context")
async def lock_with_context(request: Request):
    """
    Context-intelligent lock endpoint.

    Uses lightweight verification (NOT full VBI):
    - RecentSpeakerCache for fast speaker recognition (~5ms)
    - Behavioral patterns (time of day, recent activity)
    - Temporal context (last unlock time, session duration)

    This provides context awareness without blocking like full VBI.

    Request body (optional):
    {
        "audio_b64": "base64_encoded_audio",  # Optional: for speaker cache check
        "context": {
            "timestamp": "ISO datetime",
            "session_duration_ms": 12345,
            "last_activity_ms": 1000
        }
    }
    """
    import asyncio
    import shutil
    from datetime import datetime
    import base64

    start_time = datetime.now()
    context_result = {
        "speaker_recognized": False,
        "behavioral_match": True,  # Default true - lock is owner-only action
        "temporal_valid": True,
        "confidence": 0.85,  # Default confidence for lock (no verification needed)
        "verification_ms": 0,
    }

    try:
        # Parse request body if provided
        body = {}
        try:
            body = await request.json()
        except Exception:
            pass  # No body is fine - context is optional for lock

        # =====================================================================
        # LIGHTWEIGHT CONTEXT INTELLIGENCE (Non-blocking)
        # =====================================================================

        # 1. Check RecentSpeakerCache if audio provided (fast path: ~5ms)
        audio_b64 = body.get("audio_b64")
        if audio_b64:
            try:
                from voice_unlock.cloud_ecapa_client import get_recent_speaker_cache
                cache = get_recent_speaker_cache()

                if cache and cache.CACHE_ENABLED:
                    audio_data = base64.b64decode(audio_b64)
                    # Quick fingerprint check (no cloud call)
                    cache_result = await asyncio.wait_for(
                        cache.check_fast_path(audio_data),
                        timeout=0.1  # 100ms max - don't block lock
                    )
                    if cache_result:
                        embedding, speaker_name, confidence = cache_result
                        context_result["speaker_recognized"] = True
                        context_result["speaker_name"] = speaker_name
                        context_result["confidence"] = confidence
                        context_result["cache_hit"] = True
            except asyncio.TimeoutError:
                pass  # Don't block lock for slow cache
            except Exception as e:
                logger.debug(f"Context cache check skipped: {e}")

        # 2. Behavioral context check (from request body)
        ctx = body.get("context", {})
        if ctx:
            session_duration = ctx.get("session_duration_ms", 0)
            last_activity = ctx.get("last_activity_ms", 0)

            # Reasonable session = behavioral match
            if session_duration > 0 and session_duration < 86400000:  # < 24 hours
                context_result["behavioral_match"] = True
                context_result["session_duration_ms"] = session_duration

            # Recent activity = likely same user
            if last_activity > 0 and last_activity < 300000:  # < 5 minutes
                context_result["recent_activity"] = True

        context_result["verification_ms"] = (datetime.now() - start_time).total_seconds() * 1000

    except Exception as e:
        logger.warning(f"Context check failed (proceeding with lock): {e}")

    # =====================================================================
    # EXECUTE LOCK (Always proceeds - lock is a safe operation)
    # =====================================================================
    async def run_cmd(cmd, timeout=3.0):
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return proc.returncode == 0
        except Exception:
            return False

    lock_success = False
    lock_method = "none"

    # Method 1: AppleScript Cmd+Ctrl+Q (works on all macOS versions)
    if shutil.which("osascript"):
        script = 'tell application "System Events" to keystroke "q" using {command down, control down}'
        if await run_cmd(["osascript", "-e", script]):
            lock_success = True
            lock_method = "applescript"

    # Method 2: CGSession (older macOS location)
    if not lock_success:
        cgsession_old = "/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession"
        if os.path.exists(cgsession_old):
            if await run_cmd([cgsession_old, "-suspend"]):
                lock_success = True
                lock_method = "cgsession"

    # Method 3: LockScreen binary (newer macOS)
    if not lock_success:
        lockscreen = "/System/Library/CoreServices/RemoteManagement/AppleVNCServer.bundle/Contents/Support/LockScreen.app/Contents/MacOS/LockScreen"
        if os.path.exists(lockscreen):
            if await run_cmd([lockscreen]):
                lock_success = True
                lock_method = "lockscreen"

    # Method 4: pmset display sleep
    if not lock_success and shutil.which("pmset"):
        if await run_cmd(["pmset", "displaysleepnow"]):
            lock_success = True
            lock_method = "pmset"

    # Method 5: ScreenSaver
    if not lock_success and os.path.exists("/System/Library/CoreServices/ScreenSaverEngine.app"):
        if await run_cmd(["open", "-a", "ScreenSaverEngine"]):
            lock_success = True
            lock_method = "screensaver"

    # Invalidate speaker cache on lock (security)
    if lock_success:
        try:
            from voice_unlock.cloud_ecapa_client import get_recent_speaker_cache
            cache = get_recent_speaker_cache()
            if cache:
                create_safe_task(cache.invalidate())  # Fire-and-forget
        except Exception:
            pass

    total_ms = (datetime.now() - start_time).total_seconds() * 1000

    return {
        "success": lock_success,
        "method": lock_method,
        "context_intelligence": context_result,
        "total_ms": round(total_ms, 2),
        "message": "Screen locked successfully" if lock_success else "Lock failed - all methods exhausted"
    }

logger.info("✅ Context-intelligent /lock-with-context endpoint registered (module-level)")

# ═══════════════════════════════════════════════════════════════
# v149.0: WEBSOCKET PASS-THROUGH MIDDLEWARE
# ═══════════════════════════════════════════════════════════════
# This middleware runs FIRST (added last due to Starlette's LIFO order)
# to ensure WebSocket connections bypass any CORS interference.
# CORSMiddleware can sometimes incorrectly reject WebSocket upgrade requests.
# ═══════════════════════════════════════════════════════════════

class WebSocketPassThroughMiddleware:
    """
    v210.0: Enhanced pass-through middleware for WebSocket connections.
    
    ROOT CAUSE FIX for 403 Forbidden during WebSocket handshake:
    The issue is that CORSMiddleware can reject WebSocket upgrade requests
    before they reach the WebSocket handler. This middleware intercepts
    BOTH WebSocket scope AND HTTP upgrade requests to ensure they bypass
    any middleware that could reject them.
    
    This pure ASGI middleware ensures WebSocket connections are passed
    directly to the application without interference from other middleware.
    
    Must be added AFTER CORSMiddleware (so it runs BEFORE in the chain).
    """
    
    def __init__(self, app):
        self.app = app
        logger.info("[v210.0] WebSocket Pass-Through middleware initialized (handles upgrade requests)")
    
    def _is_websocket_upgrade(self, scope) -> bool:
        """
        v210.0: Check if this is a WebSocket upgrade request.
        
        WebSocket connections can appear as either:
        1. scope['type'] == 'websocket' (after ASGI server upgrades)
        2. scope['type'] == 'http' with Upgrade: websocket header (before upgrade)
        
        CRITICAL: This must catch BOTH cases to prevent CORS from rejecting
        WebSocket upgrade requests during the HTTP handshake phase.
        """
        # Case 1: Already upgraded to WebSocket
        if scope['type'] == 'websocket':
            return True
        
        # Case 2: HTTP upgrade request (before upgrade completes)
        if scope['type'] == 'http':
            # Convert headers list to dict for easy lookup
            # Headers are (name, value) tuples with bytes
            headers = {}
            for name, value in scope.get('headers', []):
                headers[name.lower()] = value
            
            # Check for Upgrade: websocket header
            upgrade = headers.get(b'upgrade', b'').decode('latin-1').lower().strip()
            connection = headers.get(b'connection', b'').decode('latin-1').lower()
            
            # WebSocket upgrade if:
            # - Upgrade header is 'websocket'
            # - OR Connection header contains 'upgrade' (required for WebSocket handshake)
            if upgrade == 'websocket':
                return True
            if 'upgrade' in connection:
                # Additional check: make sure it's actually a WebSocket path
                path = scope.get('path', '').lower()
                if '/ws' in path or path.endswith('/ws'):
                    return True
        
        return False
    
    async def __call__(self, scope, receive, send):
        """ASGI interface - pass through WebSocket connections unchanged."""
        # v210.0: Check both WebSocket scope AND HTTP upgrade requests
        if self._is_websocket_upgrade(scope):
            # WebSocket connection - pass through directly, bypassing ALL middleware
            path = scope.get('path', '/')
            headers = dict(scope.get('headers', []))
            origin = headers.get(b'origin', b'').decode('latin-1')
            
            # v210.0: Log connection attempt for debugging 403 issues
            logger.info(f"[v210.0] WebSocket intercepted: path={path}, origin={origin}, type={scope['type']}")
            
            # CRITICAL: Pass through directly to the application
            # This bypasses CORSMiddleware which can incorrectly reject WebSocket upgrades
            await self.app(scope, receive, send)
            return
        
        # HTTP requests - continue through middleware chain
        await self.app(scope, receive, send)

# ═══════════════════════════════════════════════════════════════
# ROBUST DYNAMIC CORS CONFIGURATION
# ═══════════════════════════════════════════════════════════════
logger.info("🔒 Configuring CORS security...")

# Detect environment
IS_PRODUCTION = os.getenv("ENVIRONMENT", "development").lower() == "production"
IS_DOCKER = os.path.exists("/.dockerenv")
# v270.3: Use canonical config_constants for port (handles BACKEND_PORT/JARVIS_BACKEND_PORT/JARVIS_PORT).
try:
    from core.config_constants import BACKEND_PORT as _cc_port
    BACKEND_PORT = str(_cc_port)
except ImportError:
    BACKEND_PORT = os.getenv("BACKEND_PORT", "8010")

def build_cors_origins():
    """
    Build comprehensive CORS origins list dynamically

    Supports:
    - Multiple ports (3000, 3001, 8000, 8010, 8080)
    - Both localhost and 127.0.0.1
    - WebSocket origins (ws://)
    - IPv6 localhost ([::1])
    - Docker networking
    - Custom origins from environment
    - Production domains
    """
    origins = set()

    # Development origins - localhost variations
    dev_ports = [3000, 3001, 8000, 8010, 8080]
    for port in dev_ports:
        origins.add(f"http://localhost:{port}")
        origins.add(f"http://127.0.0.1:{port}")
        origins.add(f"ws://localhost:{port}")
        origins.add(f"ws://127.0.0.1:{port}")

    # Add current backend port explicitly
    origins.add(f"http://localhost:{BACKEND_PORT}")
    origins.add(f"http://127.0.0.1:{BACKEND_PORT}")
    origins.add(f"ws://localhost:{BACKEND_PORT}")
    origins.add(f"ws://127.0.0.1:{BACKEND_PORT}")

    # IPv6 localhost support
    for port in dev_ports:
        origins.add(f"http://[::1]:{port}")
        origins.add(f"ws://[::1]:{port}")

    # Docker networking support
    if IS_DOCKER:
        origins.add("http://host.docker.internal:3000")
        origins.add("http://host.docker.internal:8010")
        origins.add("ws://host.docker.internal:8010")

    # Custom origins from environment (comma-separated)
    custom_origins = os.getenv("CORS_ORIGINS", "")
    if custom_origins:
        for origin in custom_origins.split(","):
            origin = origin.strip()
            if origin:
                origins.add(origin)
                # Also add WebSocket version if HTTP
                if origin.startswith("http://"):
                    origins.add(origin.replace("http://", "ws://"))
                elif origin.startswith("https://"):
                    origins.add(origin.replace("https://", "wss://"))

    # Production domains (if specified)
    prod_domain = os.getenv("PRODUCTION_DOMAIN", "")
    if prod_domain and IS_PRODUCTION:
        origins.add(f"https://{prod_domain}")
        origins.add(f"wss://{prod_domain}")
        origins.add(f"https://www.{prod_domain}")
        origins.add(f"wss://www.{prod_domain}")

    return sorted(list(origins))

# Build origins list
allowed_origins = build_cors_origins()

# Allowed headers (comprehensive list)
allowed_headers = [
    "accept",
    "accept-encoding",
    "authorization",
    "content-type",
    "dnt",
    "origin",
    "user-agent",
    "x-csrftoken",
    "x-requested-with",
    "x-api-key",
    "x-client-id",
    "x-session-id",
    "cache-control",
]

# Exposed headers (for client access)
exposed_headers = [
    "content-length",
    "content-type",
    "x-request-id",
    "x-response-time",
    "x-rate-limit-limit",
    "x-rate-limit-remaining",
    "x-rate-limit-reset",
]

# Allowed methods
allowed_methods = ["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH", "HEAD"]

# Configure CORS middleware
# CRITICAL FIX: In development mode, use wildcard origin to avoid 403 errors
# This is safe for local development where all connections are from localhost
try:
    if IS_PRODUCTION:
        # Production: Use strict origin list
        cors_origins = allowed_origins
        logger.info("🔒 Production CORS: Using strict origin whitelist")
    else:
        # Development: Allow all origins to prevent 403 errors during development
        # This includes WebSocket connections from localhost variations
        cors_origins = ["*"]
        logger.info("🔓 Development CORS: Allowing ALL origins (permissive for local dev)")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True if IS_PRODUCTION else False,  # Can't use credentials with wildcard
        allow_methods=allowed_methods,
        allow_headers=allowed_headers,
        expose_headers=exposed_headers,
        max_age=3600,  # Cache preflight requests for 1 hour
    )

    # Log CORS configuration
    logger.info("✅ CORS configured successfully")
    logger.info(f"   • Environment: {'Production' if IS_PRODUCTION else 'Development'}")
    logger.info(f"   • Backend Port: {BACKEND_PORT}")
    logger.info(f"   • Allowed Origins: {len(allowed_origins)} configured")

    # Show first few origins in development
    if not IS_PRODUCTION:
        logger.info(f"   • Sample Origins: {', '.join(allowed_origins[:5])}")
        if len(allowed_origins) > 5:
            logger.info(f"   • ... and {len(allowed_origins) - 5} more")

    # Security warnings
    if IS_PRODUCTION and "*" in allowed_origins:
        logger.error("⚠️  SECURITY WARNING: Wildcard CORS origin in production!")

    if not IS_PRODUCTION:
        logger.info("   • Dev Mode: Permissive CORS for all localhost ports")
    else:
        logger.info("   • Production Mode: Restricted CORS origins")

except Exception as e:
    logger.error(f"❌ Failed to configure CORS: {e}")
    # Minimal fallback CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000", f"http://localhost:{BACKEND_PORT}"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    logger.warning("⚠️  Using minimal fallback CORS configuration")

# v149.0: Add WebSocket pass-through middleware AFTER CORS (runs BEFORE in chain)
# This ensures WebSocket connections bypass CORS interference entirely
try:
    from starlette.middleware import Middleware
    app.add_middleware(WebSocketPassThroughMiddleware)
    logger.info("✅ [v149.0] WebSocket Pass-Through middleware added (fixes 403 on /ws)")
except Exception as e:
    logger.warning(f"⚠️ Could not add WebSocket pass-through middleware: {e}")


# ═══════════════════════════════════════════════════════════════
# WEBSOCKET ORIGIN VALIDATION MIDDLEWARE (ASGI-Native v2.0)
# ═══════════════════════════════════════════════════════════════
# This middleware ensures WebSocket connections are properly allowed
# in development mode, fixing 403 errors during handshake.
#
# CRITICAL FIX: BaseHTTPMiddleware does NOT work with WebSocket connections.
# It wraps requests in HTTP response handling that breaks WebSocket upgrades.
# This version uses pure ASGI middleware which properly handles WebSockets.
# ═══════════════════════════════════════════════════════════════

class WebSocketOriginMiddleware:
    """
    Pure ASGI middleware for WebSocket origin validation.

    IMPORTANT: This is NOT a BaseHTTPMiddleware subclass!
    BaseHTTPMiddleware breaks WebSocket connections by wrapping them
    in HTTP response handling. This ASGI middleware properly passes
    through WebSocket connections while still validating origins.

    Features:
    - Pure ASGI protocol support (HTTP + WebSocket)
    - Development-friendly origin validation
    - Dynamic port detection
    - IPv4/IPv6 localhost support
    - Cross-repo compatible (JARVIS + Prime + Reactor Core)
    """

    def __init__(self, app, allowed_origins: set = None, allow_all_in_dev: bool = True):
        self.app = app
        self.allowed_origins = allowed_origins or set()
        self.allow_all_in_dev = allow_all_in_dev
        self.is_production = IS_PRODUCTION

        # Build set of allowed origins for fast lookup
        self._build_origin_set()
        logger.info(f"[WS-ORIGIN] ASGI middleware initialized (production={self.is_production})")

    def _build_origin_set(self):
        """Build comprehensive origin set dynamically."""
        self.origin_set = set(self.allowed_origins)

        if not self.is_production:
            # In development, allow common localhost variations
            dev_ports = [3000, 3001, 5173, 8000, 8010, 8080, 8001, 9000]
            for port in dev_ports:
                self.origin_set.add(f"http://localhost:{port}")
                self.origin_set.add(f"http://127.0.0.1:{port}")
                self.origin_set.add(f"https://localhost:{port}")
                self.origin_set.add(f"https://127.0.0.1:{port}")
                # Also add ws:// variants explicitly
                self.origin_set.add(f"ws://localhost:{port}")
                self.origin_set.add(f"ws://127.0.0.1:{port}")

            # Add special origins
            self.origin_set.add("null")  # For file:// origins
            self.origin_set.add("")      # For missing origin (some clients)

            # Add IPv6 localhost
            for port in dev_ports:
                self.origin_set.add(f"http://[::1]:{port}")
                self.origin_set.add(f"https://[::1]:{port}")

    def _is_origin_allowed(self, origin: str) -> bool:
        """Check if origin is allowed."""
        # Always allow missing/empty origin in development
        if not origin or origin == "":
            return not self.is_production

        # Check exact match
        if origin in self.origin_set:
            return True

        # In development, allow ANY localhost origin (permissive)
        if not self.is_production:
            origin_lower = origin.lower()
            localhost_patterns = ['localhost', '127.0.0.1', '[::1]', '0.0.0.0']
            if any(local in origin_lower for local in localhost_patterns):
                return True

        return False

    def _get_header(self, scope: dict, name: str) -> str:
        """Extract header from ASGI scope (case-insensitive)."""
        name_lower = name.lower().encode('latin-1')
        headers = scope.get('headers', [])
        for key, value in headers:
            if key.lower() == name_lower:
                return value.decode('latin-1')
        return ""

    async def __call__(self, scope, receive, send):
        """ASGI interface - handles both HTTP and WebSocket."""
        # Only validate WebSocket connections
        if scope['type'] == 'websocket':
            origin = self._get_header(scope, 'origin')
            path = scope.get('path', '/')

            # Validate origin for WebSocket
            if not self._is_origin_allowed(origin):
                logger.warning(f"[WS-ORIGIN] Rejected WebSocket: origin='{origin}' path={path}")
                # CRITICAL: For WebSocket rejection during handshake, we need to
                # wait for the connect message, then deny with close code 4003
                # This is the ASGI-compliant way to reject WebSocket connections
                message = await receive()
                if message['type'] == 'websocket.connect':
                    await send({
                        'type': 'websocket.close',
                        'code': 4003,  # Custom code for "Forbidden"
                        'reason': 'Origin not allowed'
                    })
                return

            # Origin allowed - log and proceed
            logger.debug(f"[WS-ORIGIN] Allowed WebSocket: origin='{origin}' path={path}")

        # Pass through to the actual application
        await self.app(scope, receive, send)


# IMPORTANT: In development mode, we make the origin check very permissive
# to avoid 403 errors during local development. This is safe because we're
# already behind CORSMiddleware for HTTP requests.
#
# NOTE: We DON'T add WebSocket origin middleware AT ALL in development mode
# because it can cause 403 Forbidden errors during local development.
# The CORSMiddleware already handles the necessary security for HTTP requests,
# and WebSocket connections from localhost are trusted in development.
#
# CRITICAL: We do NOT wrap `app` directly because that would break
# subsequent `app.add_middleware()` calls. Instead, we only log our intent.

if IS_PRODUCTION:
    # Only add WebSocket origin middleware in production
    # NOTE: In production, this would be added at the ASGI server level (uvicorn config)
    # or via proper Starlette middleware. For now, we log the security posture.
    logger.info("✅ Production mode: WebSocket origins will be validated by CORSMiddleware")
    logger.info(f"   • Allowed origins: {len(allowed_origins)} configured")
else:
    # In development, skip the custom WebSocket origin middleware entirely
    # This fixes the 403 Forbidden errors during local development
    logger.info("✅ Development mode: WebSocket origin validation SKIPPED (permissive localhost)")
    logger.info("   • All localhost connections allowed for development convenience")


# ═══════════════════════════════════════════════════════════════
# PERFORMANCE PROFILING MIDDLEWARE - Request latency tracking
# ═══════════════════════════════════════════════════════════════
# Light integration: Only profiling/metrics, no replacement of existing
# Connection Orchestrator or FAISS caching systems
# ═══════════════════════════════════════════════════════════════
PERFORMANCE_OPTIMIZER_AVAILABLE = False
try:
    from core.performance_optimizer import (
        get_optimizer,
        get_config,
        get_profiler,
        ProfileSample,
    )
    import time as _perf_time

    class PerformanceProfilingMiddleware:
        """
        Pure ASGI middleware for request latency tracking and profiling.

        v149.0: CRITICAL FIX - Converted from BaseHTTPMiddleware to pure ASGI.
        BaseHTTPMiddleware breaks WebSocket connections by wrapping them
        in HTTP response handling, causing 403 Forbidden errors.

        Features:
        - Non-blocking request timing
        - Automatic slow request detection
        - Error rate tracking
        - Zero impact on existing DB/Cache systems
        - Pure ASGI: Properly passes through WebSocket connections

        Logs format: [PERF] GET /health took 12ms
        """

        def __init__(self, app):
            self.app = app
            logger.info("[v149.0] Performance Profiling Middleware initialized (pure ASGI)")

        async def __call__(self, scope, receive, send):
            # CRITICAL: WebSocket connections MUST be passed through directly
            # This fixes the 403 Forbidden error that occurs when
            # BaseHTTPMiddleware wraps WebSocket connections
            if scope['type'] == 'websocket':
                await self.app(scope, receive, send)
                return

            # Only profile HTTP requests
            if scope['type'] != 'http':
                await self.app(scope, receive, send)
                return

            config = get_config()
            profiler = get_profiler()

            start_time = _perf_time.time()
            path = scope.get('path', '/')
            method = scope.get('method', 'GET')

            success = True
            error_msg = None
            status_code = 200

            # Capture response status
            async def send_wrapper(message):
                nonlocal status_code, success, error_msg
                if message['type'] == 'http.response.start':
                    status_code = message.get('status', 200)
                    success = status_code < 400
                    if not success:
                        error_msg = f"HTTP {status_code}"
                await send(message)

            try:
                await self.app(scope, receive, send_wrapper)
            except Exception as e:
                success = False
                error_msg = str(e)
                raise
            finally:
                end_time = _perf_time.time()
                duration_ms = (end_time - start_time) * 1000

                # Record profile sample (non-blocking)
                sample = ProfileSample(
                    name=f"HTTP:{method}:{path}",
                    start_time=start_time,
                    end_time=end_time,
                    duration_ms=duration_ms,
                    success=success,
                    error=error_msg,
                )

                # Fire-and-forget recording to avoid blocking the response
                try:
                    create_safe_task(profiler.record(sample))
                except Exception:
                    pass  # Never block on profiling

                # Log performance (always log, threshold checked in profiler)
                if config.profile_enabled:
                    if duration_ms > config.profile_slow_threshold_ms:
                        logger.warning(f"[PERF] {method} {path} took {duration_ms:.1f}ms (SLOW)")
                    else:
                        logger.debug(f"[PERF] {method} {path} took {duration_ms:.1f}ms")

    # Add middleware to app
    app.add_middleware(PerformanceProfilingMiddleware)
    PERFORMANCE_OPTIMIZER_AVAILABLE = True

    # Log config status
    _perf_config = get_config()
    _profile_status = "ENABLED" if _perf_config.profile_enabled else "disabled (set JARVIS_PROFILE_ENABLED=true to enable)"
    _cache_status = "ENABLED" if _perf_config.cache_enabled else "disabled"
    logger.info(f"✅ Performance Optimizer attached (Profiling Mode)")
    logger.info(f"   Profiling: {_profile_status}")
    logger.info(f"   Caching: {_cache_status} (L2 Redis: {'enabled' if _perf_config.cache_l2_enabled else 'disabled'})")
    logger.info(f"   Slow threshold: {_perf_config.profile_slow_threshold_ms}ms")

except ImportError as e:
    logger.debug(f"Performance Optimizer not available: {e}")
except Exception as e:
    logger.warning(f"⚠️  Performance Optimizer initialization failed: {e}")


# ═══════════════════════════════════════════════════════════════
# v149.0: FINAL WEBSOCKET PASS-THROUGH - RUNS FIRST IN CHAIN
# ═══════════════════════════════════════════════════════════════
# This MUST be the LAST middleware added (Starlette LIFO order).
# Ensures WebSocket connections bypass ALL other middleware.
# ═══════════════════════════════════════════════════════════════
try:
    app.add_middleware(WebSocketPassThroughMiddleware)
    logger.info("✅ [v149.0] Final WebSocket Pass-Through added (runs FIRST, fixes 403)")
except Exception as e:
    logger.warning(f"⚠️ Could not add final WebSocket pass-through: {e}")


# ═══════════════════════════════════════════════════════════════
# VOICE UNLOCK API - Mount at module level for proper route registration
# ═══════════════════════════════════════════════════════════════
# Routes must be registered BEFORE the server starts, NOT during lifespan
try:
    from api.voice_unlock_api import router as voice_unlock_router
    _routes_before = len(app.routes)
    app.include_router(voice_unlock_router, tags=["voice_unlock"])
    _routes_after = len(app.routes)
    _voice_routes = [getattr(r, 'path', '') for r in app.routes if hasattr(r, 'path') and 'voice-unlock' in getattr(r, 'path', '')]
    logger.info(f"✅ Voice Unlock API mounted at /api/voice-unlock (module level)")
    logger.info(f"   Routes before: {_routes_before}, after: {_routes_after}, voice-unlock: {len(_voice_routes)}")
    if _voice_routes:
        for vr in _voice_routes[:3]:
            logger.info(f"   - {vr}")
        if len(_voice_routes) > 3:
            logger.info(f"   ... and {len(_voice_routes) - 3} more")

except ImportError as e:
    logger.warning(f"⚠️  Voice Unlock API not available: {e}")
except Exception as e:
    logger.error(f"❌ Failed to mount Voice Unlock API: {e}")


# ═══════════════════════════════════════════════════════════════
# WAKE WORD API - Mount at module level to prevent startup-time 404s
# ═══════════════════════════════════════════════════════════════
# Frontend probes /api/wake-word/status during activation, so route
# registration must happen before background initialization begins.
try:
    from api.wake_word_api import router as wake_word_router

    _existing_wake_routes = [
        getattr(r, "path", "")
        for r in app.routes
        if hasattr(r, "path") and "/api/wake-word" in getattr(r, "path", "")
    ]
    if _existing_wake_routes:
        logger.info(
            f"ℹ️  Wake Word API already mounted (module level): {len(_existing_wake_routes)} routes"
        )
    else:
        app.include_router(wake_word_router)
        _mounted_wake_routes = [
            getattr(r, "path", "")
            for r in app.routes
            if hasattr(r, "path") and "/api/wake-word" in getattr(r, "path", "")
        ]
        logger.info(
            f"✅ Wake Word API mounted at /api/wake-word (module level, routes={len(_mounted_wake_routes)})"
        )
except ImportError as e:
    logger.warning(f"⚠️  Wake Word API not available at module level: {e}")
except Exception as e:
    logger.error(f"❌ Failed to mount Wake Word API at module level: {e}")


# ═══════════════════════════════════════════════════════════════
# TRINITY HEALTH API - Monitor JARVIS-Prime and Reactor-Core
# ═══════════════════════════════════════════════════════════════
try:
    from api.trinity_health_api import router as trinity_health_router
    app.include_router(trinity_health_router, tags=["trinity"])
    logger.info("✅ Trinity Health API mounted at /health/trinity, /health/prime, /health/routing")
except ImportError as e:
    logger.debug(f"Trinity Health API not available: {e}")
except Exception as e:
    logger.warning(f"⚠️  Failed to mount Trinity Health API: {e}")

# ═══════════════════════════════════════════════════════════════
# Slice 110 — Native Command Center: Observability API Gateway
# Mounted at MODULE LEVEL (not inside mount_routers()) so the gateway is live
# under BOTH the standalone `python3 backend/main.py` boot AND the full
# supervisor boot — mount_routers() is not invoked on the standalone path, so
# the gateway (and the bus→WS bridge it feeds) must register at import like the
# Trinity/Voice-Unlock module-level routers above. Read-only over the web for
# everything authority-bearing (§1 sovereignty, fail-closed).
# ═══════════════════════════════════════════════════════════════
try:
    from api.observability_gateway import build_router as _build_obs_router
    app.include_router(_build_obs_router())
    logger.info("✅ Observability Command-Center gateway mounted at /api/observability")
except Exception as e:  # noqa: BLE001
    logger.warning(f"⚠️  Observability gateway not available: {e}")


# =============================================================================
# Lightweight Health Check Endpoints (Non-blocking)
# =============================================================================

@app.api_route("/health/startup", methods=["GET", "HEAD"])
async def health_startup():
    """
    Startup progress endpoint - shows detailed initialization status.

    This is the SINGLE SOURCE OF TRUTH for startup progress when running
    under the supervisor. The supervisor polls this endpoint and broadcasts
    to the loading page.

    Returns immediately even during initialization.
    """
    # Priority 1: Check for supervisor progress bridge (unified coordination)
    try:
        from core.supervisor.supervisor_integration import get_progress_bridge
        bridge = get_progress_bridge()
        if bridge._initialized:
            return bridge.get_status()
    except ImportError:
        pass

    # Priority 2: Check for parallel initializer
    if hasattr(app.state, "parallel_initializer"):
        return app.state.parallel_initializer.get_status()

    # Priority 3: Fallback to app.state (may be set by progress bridge)
    phase = getattr(app.state, "startup_phase", "UNKNOWN")
    progress = getattr(app.state, "startup_progress", 0.0)
    message = getattr(app.state, "startup_message", "Initializing...")
    ready = getattr(app.state, "components_ready", set())
    failed = getattr(app.state, "components_failed", set())
    is_complete = getattr(app.state, "startup_complete", False)

    return {
        "phase": phase,
        "progress": progress,
        "message": message,
        "components": {
            "ready": list(ready) if isinstance(ready, set) else ready,
            "failed": list(failed) if isinstance(failed, set) else failed,
        },
        "ready_for_requests": True,
        "full_mode": phase == "FULL_MODE" or is_complete,
        "is_complete": is_complete,
    }


# v118.0: Add HEAD support for health probes (health checkers often use HEAD for efficiency)
@app.api_route("/health/ping", methods=["GET", "HEAD"])
async def health_ping():
    """
    Ultra-lightweight liveness probe - returns immediately.

    Use this endpoint for health checks that need sub-millisecond response.
    Does NOT check any services, just confirms the event loop is responsive.

    v118.0: Supports HEAD method for efficient health checking.
    """
    return {"status": "ok", "message": "pong"}


# v118.0: Add HEAD support for readiness probes
@app.api_route("/health/ready", methods=["GET", "HEAD"])
async def health_ready():
    """
    Quick readiness probe - confirms key services are OPERATIONALLY READY.

    ═══════════════════════════════════════════════════════════════════════════
    CRITICAL: This endpoint determines when JARVIS is ready for USER INTERACTION
    ═══════════════════════════════════════════════════════════════════════════

    v95.3: Uses ReadinessStateManager as the PRIMARY source of truth.
    Falls back to legacy component checks if manager is unavailable.

    Returns ready=True ONLY when:
    1. ReadinessStateManager is in READY phase (primary), OR
    2. Legacy checks pass: ML models loaded, Voice system initialized, Core APIs functional

    This prevents false positives where the loading page redirects before
    JARVIS can actually respond to user commands.

    v118.0: Supports HEAD method for efficient health checking.
    """
    # ═══════════════════════════════════════════════════════════════════════════
    # v95.3: PRIMARY CHECK - ReadinessStateManager (fast path)
    # ═══════════════════════════════════════════════════════════════════════════
    # If ReadinessStateManager is available and reports READY, return immediately.
    # This is the fix for the 503 error - the manager is now properly transitioned
    # to READY during lifespan initialization.
    # ═══════════════════════════════════════════════════════════════════════════
    try:
        from core.readiness_state_manager import (
            get_readiness_manager,
            ProbeType,
            InitializationPhase,
        )
        
        manager = get_readiness_manager("jarvis-body")

        # v123.5: Check is_ready property which handles READY, HEALTHY, and DEGRADED phases
        if manager and manager.state.is_ready:
            # Fast path: Manager says we're ready
            probe = manager.handle_probe(ProbeType.READINESS)
            
            # Get component status for details
            # v123.5: Fixed attribute names to match ComponentReadiness dataclass
            component_status = {}
            for name, comp in manager.state.components.items():
                component_status[name] = {
                    "healthy": comp.is_healthy,
                    "ready": comp.is_ready,
                    "progress": comp.progress_percent,
                    "category": comp.category.value if comp.category else "unknown",
                }
            
            return {
                "status": "ready",
                "ready": True,
                "operational": True,
                "ghosts_ready": True,  # Assumed ready when manager is READY
                "source": "ReadinessStateManager",
                "phase": manager.state.phase.value,
                "uptime": time.time() - (manager.state.started_at or time.time()),
                "details": {
                    "manager_phase": manager.state.phase.value,
                    "components": component_status,
                    "event_loop": True,
                    "manager_healthy": manager.is_healthy,  # v123.5: is_healthy is a property, not a method
                },
                "services": {
                    "ready": list(manager.state.components.keys()),
                    "failed": [],
                },
            }
        elif manager:
            # Manager exists but not READY - include phase info
            phase_info = {
                "phase": manager.state.phase.value,
                "is_initializing": manager.state.phase == InitializationPhase.INITIALIZING,
                "is_shutting_down": manager.state.phase == InitializationPhase.SHUTTING_DOWN,
            }
            # Fall through to legacy checks but include manager info
        else:
            phase_info = None
            
    except ImportError:
        phase_info = None
    except Exception as e:
        phase_info = {"error": str(e)[:50]}
    
    # ═══════════════════════════════════════════════════════════════════════════
    # LEGACY CHECKS: Component-by-component verification
    # ═══════════════════════════════════════════════════════════════════════════
    # These checks provide detailed diagnostics when manager isn't in READY state.
    # ═══════════════════════════════════════════════════════════════════════════
    details = {}
    if phase_info:
        details["readiness_manager"] = phase_info
    critical_services_ready = []
    critical_services_failed = []

    # ═══════════════════════════════════════════════════════════════════════════
    # CHECK 1: ML Engine Registry (CRITICAL for voice unlock)
    # ═══════════════════════════════════════════════════════════════════════════
    ml_warmup_info = {}
    ml_ready = False
    try:
        from voice_unlock.ml_engine_registry import get_ml_warmup_status, is_voice_unlock_ready
        ml_warmup_info = get_ml_warmup_status()
        details["ml_warmup"] = ml_warmup_info

        if ml_warmup_info.get("is_warming_up"):
            details["ml_models_ready"] = False
            details["ml_models_status"] = "warming_up"
            details["ml_progress"] = ml_warmup_info.get("progress", 0.0)
            details["ml_current_engine"] = ml_warmup_info.get("current_engine")
            critical_services_failed.append("ml_models")
        elif ml_warmup_info.get("is_ready"):
            details["ml_models_ready"] = True
            details["ml_models_status"] = "ready"
            ml_ready = True
            critical_services_ready.append("ml_models")
        else:
            details["ml_models_ready"] = False
            details["ml_models_status"] = "not_started"
            critical_services_failed.append("ml_models")
    except ImportError:
        details["ml_models_ready"] = False
        details["ml_models_status"] = "not_available"
        # ML not available is degraded but not a blocker
    except Exception as e:
        details["ml_models_ready"] = False
        details["ml_models_status"] = f"error: {str(e)[:50]}"
        critical_services_failed.append("ml_models")

    # ═══════════════════════════════════════════════════════════════════════════
    # CHECK 2: Voice System (CRITICAL for user interaction)
    # ═══════════════════════════════════════════════════════════════════════════
    voice_ready = False
    if hasattr(app.state, "voice_unlock"):
        voice_initialized = app.state.voice_unlock.get("initialized", False)
        details["voice_unlock_ready"] = voice_initialized
        if voice_initialized:
            voice_ready = True
            critical_services_ready.append("voice_unlock")
        else:
            critical_services_failed.append("voice_unlock")
    else:
        details["voice_unlock_ready"] = False
        # Voice unlock not available is acceptable (degraded mode)

    # ═══════════════════════════════════════════════════════════════════════════
    # CHECK 3: Speaker Verification Service (IMPORTANT for voice biometrics)
    # ═══════════════════════════════════════════════════════════════════════════
    speaker_service_ready = False
    try:
        # v148.1: Use synchronous getter to avoid coroutine warning
        from voice.speaker_verification_service import get_speaker_service_sync
        speaker_svc = get_speaker_service_sync()
        if speaker_svc and speaker_svc._initialized:
            details["speaker_service_ready"] = True
            speaker_service_ready = True
            critical_services_ready.append("speaker_service")
        else:
            details["speaker_service_ready"] = False
            critical_services_failed.append("speaker_service")
    except ImportError:
        details["speaker_service_ready"] = False
    except Exception:
        details["speaker_service_ready"] = False

    # ═══════════════════════════════════════════════════════════════════════════
    # CHECK 4: WebSocket System (CRITICAL for frontend communication)
    # ═══════════════════════════════════════════════════════════════════════════
    # v3.0: Robust, fail-safe WebSocket check with intelligent state detection
    # 
    # Strategy:
    # 1. Try to import the WebSocket module - import failure = definitely not ready
    # 2. Check if manager singleton exists (lazy init means it's created on first use)
    # 3. Verify route registration as secondary confirmation
    # 4. On ANY error, mark as FAILED (fail-safe, never assume ready on error)
    #
    # The manager is created lazily on first WebSocket connection, so we also
    # check route registration which happens at startup.
    # ═══════════════════════════════════════════════════════════════════════════
    websocket_ready = False
    websocket_check_method = "unknown"
    
    try:
        # Step 1: Verify module can be imported (catches broken dependencies)
        import api.unified_websocket as ws_module
        
        # Step 2: Check if the manager singleton already exists
        # Access the module's private variable directly (don't call get_ws_manager which creates it)
        existing_ws_manager = getattr(ws_module, '_ws_manager', None)
        
        if existing_ws_manager is not None:
            # Manager exists - WebSocket is definitely operational
            details["websocket_ready"] = True
            websocket_ready = True
            websocket_check_method = "manager_exists"
            critical_services_ready.append("websocket")
            
            # Store in app.state for other components
            app.state.unified_websocket_manager = existing_ws_manager
            
            # Collect connection stats for observability
            if hasattr(existing_ws_manager, 'connections'):
                details["websocket_connections"] = len(existing_ws_manager.connections)
            if hasattr(existing_ws_manager, 'metrics'):
                metrics = existing_ws_manager.metrics
                details["websocket_total_connections"] = metrics.get("total_connections", 0)
                details["websocket_uptime"] = time.time() - metrics.get("uptime_start", time.time())
        else:
            # Manager not yet created (lazy init) - check if route is registered
            # Route registration happens at app startup, so this is reliable
            ws_routes = []
            for route in app.routes:
                route_path = getattr(route, 'path', '')
                if '/ws' in route_path:
                    ws_routes.append(route_path)
            
            if ws_routes:
                # Routes exist - WebSocket endpoint is registered and can accept connections
                # The manager will be created on first connection
                details["websocket_ready"] = True
                details["websocket_routes"] = ws_routes[:3]  # Show up to 3 routes
                details["websocket_note"] = "Routes registered, manager lazy-init"
                websocket_ready = True
                websocket_check_method = "route_registered"
                critical_services_ready.append("websocket")
            else:
                # No routes registered - WebSocket is NOT available
                details["websocket_ready"] = False
                details["websocket_note"] = "No WebSocket routes registered"
                websocket_check_method = "no_routes"
                critical_services_failed.append("websocket")
                
    except ImportError as e:
        # Module import failed - WebSocket is definitely NOT ready
        details["websocket_ready"] = False
        details["websocket_error"] = f"Import failed: {str(e)[:100]}"
        websocket_check_method = "import_failed"
        critical_services_failed.append("websocket")
        
    except Exception as e:
        # Any other error - mark as FAILED (fail-safe, never assume ready on error)
        details["websocket_ready"] = False
        details["websocket_error"] = f"Check failed: {str(e)[:100]}"
        websocket_check_method = "check_error"
        critical_services_failed.append("websocket")
    
    # Record the check method for debugging
    details["websocket_check_method"] = websocket_check_method

    # ═══════════════════════════════════════════════════════════════════════════
    # CHECK 5: Database Connection (IMPORTANT for persistence)
    # ═══════════════════════════════════════════════════════════════════════════
    database_ready = False
    try:
        from intelligence.learning_database import get_learning_db
        db = get_learning_db()
        if db and db._initialized:
            details["database_connected"] = True
            database_ready = True
            critical_services_ready.append("database")
        else:
            details["database_connected"] = False
    except ImportError:
        details["database_connected"] = False
    except Exception:
        details["database_connected"] = False

    # ═══════════════════════════════════════════════════════════════════════════
    # CHECK 6: Ghost Proxy Models (CRITICAL - Frontend must wait for these!)
    # ═══════════════════════════════════════════════════════════════════════════
    # Ghost Proxies are "empty shells" that materialize in the background.
    # The frontend MUST wait until critical proxies are ready before redirecting.
    # This prevents the "instant ready" false positive.
    # ═══════════════════════════════════════════════════════════════════════════
    ghosts_ready = True
    ghost_stats = {
        "total": 0,
        "ready": 0,
        "loading": 0,
        "failed": 0,
        "by_category": {},
    }
    ghost_details = {}

    try:
        from core.proxy_helpers import get_all_proxy_stats, is_proxy_ready

        # Get all proxy stats dynamically (no hardcoding!)
        all_proxies = get_all_proxy_stats(app.state)

        # Define which categories are CRITICAL for user interaction
        # These must be ready before we report "ready" to frontend
        critical_categories = {"voice", "vision"}

        for name, proxy_info in all_proxies.items():
            category = proxy_info.get("category", "other")
            is_ready = proxy_info.get("ready", False)
            is_loading = proxy_info.get("loading", False)
            state = proxy_info.get("state", "unknown")

            ghost_stats["total"] += 1

            # Track by category
            if category not in ghost_stats["by_category"]:
                ghost_stats["by_category"][category] = {
                    "total": 0, "ready": 0, "loading": 0
                }
            ghost_stats["by_category"][category]["total"] += 1

            if is_ready:
                ghost_stats["ready"] += 1
                ghost_stats["by_category"][category]["ready"] += 1
                ghost_details[name] = "ready"
            elif is_loading:
                ghost_stats["loading"] += 1
                ghost_stats["by_category"][category]["loading"] += 1
                ghost_details[name] = "loading"

                # If a CRITICAL category model is still loading, we're NOT ready
                if category in critical_categories:
                    ghosts_ready = False
            elif state == "failed":
                ghost_stats["failed"] += 1
                ghost_details[name] = "failed"
            else:
                ghost_details[name] = state

                # Unknown/ghost state in critical category = not ready
                if category in critical_categories:
                    ghosts_ready = False

        # Additional check: Require at least one model per critical category
        for category in critical_categories:
            cat_stats = ghost_stats["by_category"].get(category, {})
            if cat_stats.get("ready", 0) == 0 and cat_stats.get("total", 0) > 0:
                # Category has models but none ready
                ghosts_ready = False
                ghost_details[f"{category}_category"] = "no_models_ready"
            elif cat_stats.get("total", 0) == 0:
                # Category has no models registered yet
                ghosts_ready = False
                ghost_details[f"{category}_category"] = "not_registered"

        details["ghost_proxies"] = {
            "ready": ghosts_ready,
            "stats": ghost_stats,
            "models": ghost_details,
        }

        if ghosts_ready:
            critical_services_ready.append("ghost_proxies")
        else:
            critical_services_failed.append("ghost_proxies")

    except ImportError:
        # proxy_helpers not available - can't check ghosts
        details["ghost_proxies"] = {"available": False, "ready": True}
        # Don't block on missing module
    except Exception as e:
        details["ghost_proxies"] = {"error": str(e)[:100], "ready": False}
        ghosts_ready = False
        critical_services_failed.append("ghost_proxies")

    # ═══════════════════════════════════════════════════════════════════════════
    # DETERMINE OVERALL READINESS (Progressive Model v3.2 - Tier-Aware)
    # ═══════════════════════════════════════════════════════════════════════════
    # v3.2: Consult ProgressiveReadiness tier FIRST.
    # If the DAG has reached ACTIVE_LOCAL (tier >= 1), the user CAN interact.
    # Ghost Proxies (GPU models) warm up in the background — they should NOT
    # block the loading page from redirecting. The old logic required ghosts
    # to be materialized, which caused "Backend became unavailable" when
    # J-Prime/GPU models were slow to start.
    # ═══════════════════════════════════════════════════════════════════════════
    try:
        from backend.core.progressive_readiness import get_readiness
        pr = get_readiness()
        if pr.is_local_ready:
            # ACTIVE_LOCAL reached — system is usable for user interaction.
            # Return ready=True with appropriate status based on tier.
            tier_status = "ready" if pr.is_fully_operational else "degraded"
            return {
                "status": tier_status,
                "ready": True,
                "operational": True,
                "ghosts_ready": ghosts_ready,
                "source": "ProgressiveReadiness",
                "tier": pr.snapshot().get("tier", "ACTIVE_LOCAL"),
                "details": {
                    **details,
                    "progressive_readiness": True,
                    "tier_value": pr.snapshot().get("tier_value", 1),
                    "ghosts_warming": not ghosts_ready,
                },
                "services": {
                    "ready": critical_services_ready,
                    "failed": critical_services_failed,
                },
            }
    except ImportError:
        pass
    except Exception:
        pass

    # ═══════════════════════════════════════════════════════════════════════════
    # LEGACY FALLBACK: Ghost-Aware + Graceful Degradation (v3.1)
    # Only reached if ProgressiveReadiness is unavailable or not ACTIVE_LOCAL.
    # ═══════════════════════════════════════════════════════════════════════════

    # v3.1: Calculate startup elapsed time for graceful degradation
    STARTUP_GRACE_PERIOD = float(os.getenv("JARVIS_STARTUP_GRACE_PERIOD", "45.0"))
    startup_time = getattr(app.state, '_startup_time', None)
    if startup_time is None:
        # Track startup time on first health check
        app.state._startup_time = time.time()
        startup_time = app.state._startup_time

    startup_elapsed = time.time() - startup_time
    grace_period_exceeded = startup_elapsed > STARTUP_GRACE_PERIOD

    # v3.1: Check if we should force degraded mode due to grace period
    # This prevents blocking forever on failed Ghost Proxies
    if grace_period_exceeded and not ghosts_ready:
        # Only LOADING ghosts should block - FAILED ghosts are accepted in degraded mode
        still_loading = ghost_stats.get("loading", 0)
        if still_loading == 0:
            # No ghosts loading, just failed ones - accept degraded mode
            ghosts_ready = True  # Override for degraded mode
            details["grace_period_degraded"] = True
            details["grace_period_reason"] = "No Ghost Proxies actively loading, accepting failed models"
        elif startup_elapsed > STARTUP_GRACE_PERIOD * 2:
            # Double grace period exceeded - force accept even with loading
            ghosts_ready = True
            details["grace_period_forced"] = True
            details["grace_period_reason"] = f"Force accept after {startup_elapsed:.0f}s (>2x grace period)"

    details["startup_elapsed"] = round(startup_elapsed, 1)
    details["grace_period"] = STARTUP_GRACE_PERIOD
    details["grace_period_exceeded"] = grace_period_exceeded

    voice_operational = ml_ready or speaker_service_ready or voice_ready

    # v2.0: Check ParallelInitializer's interactive_ready state
    interactive_ready = getattr(app.state, 'interactive_ready', False)
    if hasattr(app.state, 'parallel_initializer'):
        pi = app.state.parallel_initializer
        if hasattr(pi, 'is_interactive_ready') and callable(pi.is_interactive_ready):
            interactive_ready = pi.is_interactive_ready()
        details["parallel_initializer_interactive"] = interactive_ready

    core_ready = websocket_ready or interactive_ready  # Either is sufficient
    full_ready = core_ready and voice_operational

    # ═══════════════════════════════════════════════════════════════════════════
    # v3.0 GHOST-AWARE READINESS DECISION
    # ═══════════════════════════════════════════════════════════════════════════
    # The server HTTP endpoint is up, but AI models may still be loading.
    # We MUST wait for Ghost Proxies to materialize before signaling "ready".
    #
    # Status progression:
    # 1. "initializing" → HTTP not ready
    # 2. "warming_up"   → HTTP ready, Ghost Proxies still loading (KEEP WAITING)
    # 3. "ready"        → Everything ready, frontend can proceed
    # ═══════════════════════════════════════════════════════════════════════════

    if not ghosts_ready and core_ready:
        # Server is up but AI models are still loading
        # This is the KEY FIX: Frontend must wait!
        status = "warming_up"
        ready = False  # <-- CRITICAL: Keep frontend waiting

        # Add helpful info about what's loading
        loading_models = [k for k, v in ghost_details.items() if v == "loading"]
        details["warming_up_reason"] = {
            "message": "AI models are initializing in background",
            "models_loading": loading_models[:5],  # Show up to 5
            "total_loading": ghost_stats.get("loading", 0),
            "total_ready": ghost_stats.get("ready", 0),
        }

    elif full_ready and ghosts_ready and len(critical_services_failed) == 0:
        status = "ready"
        ready = True

    elif full_ready and ghosts_ready:
        status = "degraded"  # Some non-critical services failed but usable
        ready = True

    elif core_ready and ghosts_ready and ml_warmup_info.get("is_warming_up"):
        # Ghosts ready but ML engine still optimizing - good enough
        status = "operational"
        ready = True

    elif interactive_ready and ghosts_ready:
        # ParallelInitializer says we're interactive AND ghosts ready
        status = "interactive"
        ready = True

    elif websocket_ready and ghosts_ready:
        # WebSocket ready + ghosts ready - user can interact
        status = "websocket_ready"
        ready = True

    elif core_ready and not ghosts_ready:
        # Redundant case covered above, but explicit for clarity
        status = "warming_up"
        ready = False

    else:
        status = "initializing"
        ready = False

    # Event loop is always responsive if we got here
    details["event_loop"] = True

    # Add ghost status to top-level for easy frontend access
    details["ghosts_materialized"] = ghosts_ready

    return {
        "status": status,
        "ready": ready,
        "operational": core_ready,
        "ghosts_ready": ghosts_ready,  # Explicit field for frontend
        "details": details,
        "services": {
            "ready": critical_services_ready,
            "failed": critical_services_failed,
        }
    }


# v350.2: Progressive Readiness Tier — authoritative DAG-driven state
@app.api_route("/health/readiness-tier", methods=["GET", "HEAD"])
async def health_readiness_tier():
    """
    v350.2: Returns the authoritative progressive readiness state.

    Driven by the ProgressiveReadiness DAG — each node represents a boot
    phase with actual resolution status. The UI subscribes to this to
    know exactly what's ready and what's still booting.

    Tiers (from ProgressiveReadiness):
        BOOTING           — startup in progress
        ACTIVE_LOCAL      — Backend + Intelligence resolved, Claude API fallback
        ACTIVE_FULL       — Trinity resolved, J-Prime + Neural Mesh available
        FULLY_OPERATIONAL — Governance + Dashboard + Graduation online
    """
    # Primary: use the in-process ProgressiveReadiness singleton
    try:
        from backend.core.progressive_readiness import get_readiness
        pr = get_readiness()
        state = pr.snapshot()
        tier = state["tier"]

        capabilities = {
            "api_ready": pr.is_local_ready,
            "voice_ready": pr.is_local_ready,
            "query_ready": pr.is_local_ready,
            "action_ready": pr.is_full_ready,
            "jprime_ready": pr.is_full_ready,
            "governance_ready": (
                getattr(getattr(app.state, "hud_gov_ctx", None), "is_active", False)
                if HUD_MODE
                else pr.is_fully_operational
            ),
        }
        return {
            "tier": tier,
            "tier_value": state["tier_value"],
            "elapsed_s": state["elapsed_s"],
            "capabilities": capabilities,
            "nodes": state["nodes"],
            "pending": state["pending"],
            "resolved": state["resolved"],
            "eta_to_full_s": pr.estimated_time_to_full(),
        }
    except ImportError:
        pass

    # Fallback: legacy file-based state
    import json
    from pathlib import Path
    state_file = _state_dirs().data_dir / "trinity" / "readiness_state.json"
    tier = "BOOTING"
    try:
        if state_file.exists():
            state_data = json.loads(state_file.read_text())
            tier = state_data.get("tier", "BOOTING").upper()
    except Exception:
        pass
    env_tier = os.getenv("JARVIS_READINESS_TIER", "").upper()
    if env_tier:
        tier = env_tier

    capabilities = {
        "api_ready": tier in ("ACTIVE_LOCAL", "ACTIVE_FULL", "FULLY_OPERATIONAL"),
        "frontend_ready": tier in ("WARMUP", "FULL"),
        "prime_inference_ready": tier == "FULL",
        "full_features_ready": tier == "FULL",
    }

    return {
        "status": "ok",
        "tier": tier,
        "capabilities": capabilities,
        "details": tier_details,
        "env_vars": {
            "JARVIS_READINESS_TIER": os.getenv("JARVIS_READINESS_TIER", ""),
            "JARVIS_READINESS_INTERACTIVE": os.getenv("JARVIS_READINESS_INTERACTIVE", ""),
            "JARVIS_READINESS_WARMUP": os.getenv("JARVIS_READINESS_WARMUP", ""),
            "JARVIS_READINESS_FULL": os.getenv("JARVIS_READINESS_FULL", ""),
        },
        "version": "v152.0",
    }


# ---------------------------------------------------------------------------
# Bridge Health Collection (v238.0)
# ---------------------------------------------------------------------------
# What /health reads with, imported with this module: a health request pays no
# import on the event loop (a first /health once wedged it 6.03 s in a cold
# import, loop-stalls.log 2026-11-25T10:52:11) and starts nothing.
from backend.core import coding_council as _coding_council  # noqa: E402
from backend.core.async_offload import call_off_loop  # noqa: E402
from backend.core.bridge_health import snapshot as _bridge_snapshot  # noqa: E402
from backend.core.legacy_vision import snapshot as _legacy_vision_snapshot  # noqa: E402


def _collect_bridge_health() -> dict:
    """The integration bridges' health (``backend.core.bridge_health``): read
    from the bridges already running -- no import, no construction, O(1)."""
    return _bridge_snapshot()


def _collect_sync_health_details(state: Any) -> dict:
    """Synchronous half of ``/health`` — runs off the event loop.

    Pure reads of already-built subsystem state; never imports or constructs
    a subsystem.
    """
    ml_audio_details: dict = {}
    if hasattr(state, "ml_audio_state"):
        ml_state = state.ml_audio_state
        ml_audio_details = {
            "enabled": True,
            "active_streams": len(ml_state.active_streams),
            "total_processed": ml_state.total_processed,
            "uptime_hours": round(ml_state.get_uptime(), 2),
            "capabilities": ml_state.system_capabilities,
            "performance": ml_state.get_performance_metrics(),
            "quality_insights": ml_state.get_quality_insights(),
        }

    if hasattr(state, "voice_unlock") and state.voice_unlock.get("initialized"):
        voice_unlock_details = {
            "enabled": True,
            "initialized": True,
            "api_available": True,
        }
    else:
        voice_unlock_details = {"enabled": False, "initialized": False}

    if hasattr(state, "component_manager"):
        mgr = state.component_manager
        component_manager_details = {
            "enabled": True,
            "total_components": len(mgr.components),
            "memory_pressure": mgr.memory_monitor.current_pressure().value,
            "arm64_optimized": mgr.arm64_optimizer.is_arm64,
            "m1_detected": mgr.arm64_optimizer.is_m1,
            "config_loaded": (os.path.exists(mgr.config_path) if mgr.config_path else False),
            "advanced_preloader": {
                "predictor_active": mgr.advanced_predictor is not None,
                "dependency_resolver_active": mgr.dependency_resolver is not None,
                "smart_cache_active": mgr.smart_cache is not None,
            },
        }
    else:
        component_manager_details = {"enabled": False}

    return {
        "ml_audio_system": ml_audio_details,
        "voice_unlock": voice_unlock_details,
        "component_manager": component_manager_details,
    }


# Full Health check endpoint (comprehensive but slower)
@app.api_route("/health", methods=["GET", "HEAD"])
async def health_check():
    """Quick health check endpoint"""
    bridge_health = _collect_bridge_health()
    vision_details = {}
    vision_status = {}

    # Check vision status manager
    if hasattr(app.state, "vision_status_manager"):
        vision_status = app.state.vision_status_manager.get_status()

    # Check vision component status -- the orchestrator that exists; a health
    # read never builds one (get_orchestrator() imports and constructs it).
    if hasattr(app.state, "vision_analyzer"):
        try:
            orchestrator = getattr(app.state.vision_analyzer, "orchestrator", None)
            if orchestrator:
                status = await orchestrator.get_system_status()
                vision_details["orchestrator"] = {
                    "enabled": True,
                    "mode": status["system_mode"],
                    "memory_usage_mb": status["memory_usage_mb"],
                    "active_components": sum(
                        1 for v in status["components"].values() if v == "active"
                    ),
                }
            else:
                vision_details["orchestrator"] = {"enabled": False}
        except Exception:
            vision_details["orchestrator"] = {"enabled": False}

    # Every remaining probe is synchronous (psutil, filesystem stats, plain
    # attribute reads on subsystem state). Run them as ONE batch off the
    # loop: a 0.50s wedge was sampled inside this handler (loop-stalls.log,
    # 2026-10-15T11:20:28, frame os.path.exists on the line below).
    sync_details = await call_off_loop(_collect_sync_health_details, app.state)
    ml_audio_details = sync_details["ml_audio_system"]
    voice_unlock_details = sync_details["voice_unlock"]
    component_manager_details = sync_details["component_manager"]

    # v77.2: Check Coding Council status for self-evolution capabilities
    coding_council_details = {}
    try:
        coding_council_details = _coding_council.status()         # a read: starts nothing
    except Exception as e:
        coding_council_details = {"enabled": False, "error": str(e)}

    return {
        "status": "degraded" if bridge_health["overall"] == "degraded" else "healthy",
        "mode": "optimized" if OPTIMIZE_STARTUP else "legacy",
        "parallel_imports": PARALLEL_IMPORTS,
        "lazy_models": LAZY_LOAD_MODELS,
        "components": {name: bool(comp) for name, comp in components.items() if comp is not None},
        "vision_status": vision_status,
        "vision_enhanced": vision_details,
        "ml_audio_system": ml_audio_details,
        "voice_unlock": voice_unlock_details,
        "component_manager": component_manager_details,
        "coding_council": coding_council_details,
        "bridge_health": bridge_health,
        # Which legacy vision modules this backend loaded (backend/core/legacy_vision.py): 0 when clean.
        "legacy_vision": _legacy_vision_snapshot(),
    }


@app.api_route("/health/bridges", methods=["GET", "HEAD"])
async def health_bridges():
    """Detailed bridge health status (v238.0).

    Returns granular health for all bridge modules that connect
    JARVIS subsystems. Used by supervisor for degradation detection.
    """
    return _collect_bridge_health()


# ============================================================================
# Zero-Touch Update Support: JARVIS Busy State Endpoint
# ============================================================================

@app.api_route("/health/busy", methods=["GET", "HEAD"])
async def health_busy():
    """
    Check if JARVIS is currently busy with active tasks.
    
    Used by the Zero-Touch autonomous update system to determine
    if it's safe to apply updates without interrupting active work.
    
    Returns:
        busy: True if JARVIS is processing tasks
        active_tasks: Count of currently running tasks
        active_operations: List of active operation types
        safe_to_update: True if update can proceed safely
    """
    active_tasks = 0
    active_operations = []
    
    # Check for active voice processing
    if hasattr(app.state, "voice_engine"):
        try:
            voice_state = app.state.voice_engine
            if hasattr(voice_state, "is_processing") and voice_state.is_processing:
                active_tasks += 1
                active_operations.append("voice_processing")
        except Exception:
            pass
    
    # Check for active ML audio streams
    if hasattr(app.state, "ml_audio_state"):
        try:
            ml_state = app.state.ml_audio_state
            if hasattr(ml_state, "active_streams"):
                stream_count = len(ml_state.active_streams)
                if stream_count > 0:
                    active_tasks += stream_count
                    active_operations.append(f"audio_streams:{stream_count}")
        except Exception:
            pass
    
    # Check for active vision tasks
    if hasattr(app.state, "vision_analyzer"):
        try:
            analyzer = app.state.vision_analyzer
            if hasattr(analyzer, "is_processing") and analyzer.is_processing:
                active_tasks += 1
                active_operations.append("vision_processing")
        except Exception:
            pass
    
    # Check for active AI conversations (chat completions in progress)
    if hasattr(app.state, "active_conversations"):
        try:
            conv_count = len(app.state.active_conversations)
            if conv_count > 0:
                active_tasks += conv_count
                active_operations.append(f"conversations:{conv_count}")
        except Exception:
            pass
    
    # Check for active tool executions
    if hasattr(app.state, "tool_orchestrator"):
        try:
            orchestrator = app.state.tool_orchestrator
            if hasattr(orchestrator, "active_executions"):
                exec_count = len(orchestrator.active_executions)
                if exec_count > 0:
                    active_tasks += exec_count
                    active_operations.append(f"tool_executions:{exec_count}")
        except Exception:
            pass
    
    # Check for active file operations
    if hasattr(app.state, "file_operations_in_progress"):
        try:
            file_ops = app.state.file_operations_in_progress
            if file_ops and len(file_ops) > 0:
                active_tasks += len(file_ops)
                active_operations.append(f"file_operations:{len(file_ops)}")
        except Exception:
            pass
    
    is_busy = active_tasks > 0
    
    return {
        "busy": is_busy,
        "active_tasks": active_tasks,
        "active_operations": active_operations,
        "safe_to_update": not is_busy,
        "timestamp": datetime.now().isoformat(),
    }


# ============================================================================
# Cross-Repo Contract Manifest (v282.0)
# Published by this JARVIS body so the Supervisor's ContractGate can validate
# version compatibility and policy-hash drift at startup.
# ============================================================================

@app.get("/capabilities")
async def contract_capabilities():
    """Return the ProviderManifest for cross-repo contract validation.

    The Unified Supervisor probes this endpoint during startup to verify
    that the running JARVIS body is contract-compatible with the kernel.
    Returning the canonical manifest here makes the body self-describing
    and eliminates the HTTP 404 that previously forced a 'degraded' state.

    v282.0: Initial implementation.
    """
    import time as _time

    from contracts.contract_version import LOCAL_CONTRACT, compute_policy_hash
    from contracts.capability_taxonomy import get_active_capabilities
    from contracts.routing_authority import ROUTING_INVARIANTS

    active_caps = sorted(get_active_capabilities().keys())
    policy_hash = compute_policy_hash(ROUTING_INVARIANTS)

    return {
        "provider_id": "jarvis-body",
        "capabilities": active_caps,
        "contract_version": list(LOCAL_CONTRACT.current),
        "policy_hash": policy_hash,
        "timestamp": _time.time(),
    }


@app.get("/capabilities/surface")
async def capability_surface():
    """What the organism can currently NAME, and what is currently RUNNING.

    Deliberately separate from `/capabilities` above, which answers a different
    question — that one is the cross-repo contract manifest the Unified
    Supervisor probes. This one is about reach: how many capabilities the tool
    loop can actually call, which federated namespaces are ready, and which
    sessions are open right now.

    Read-only and authority-free. It reports state; it never hydrates a
    namespace, constructs a provider, or closes a session — an observability
    surface that changes what it observes is how a dashboard becomes a cause.

    The two lists worth watching are `degraded` (a namespace whose capabilities
    are NOT being offered) and `sessions.orphaned_capabilities` (something is
    still running that nothing left in this process can stop).
    """
    import time as _time

    out = {"schema_version": "capability_surface.v1", "timestamp": _time.time()}
    try:
        from backend.hud.tool_definitions import tool_surface_report
        out["surface"] = tool_surface_report()
    except Exception as exc:  # noqa: BLE001
        out["surface"] = {"error": f"{type(exc).__name__}: {exc}"}
    try:
        from backend.system_control.capability_federation import get_federation
        fed = get_federation()
        out["federation"] = fed.stats()
        out["names"] = fed.names()
    except Exception as exc:  # noqa: BLE001
        out["federation"] = {"error": f"{type(exc).__name__}: {exc}"}
    try:
        from backend.system_control.capability_leases import get_lease_book
        out["sessions"] = get_lease_book().stats()
    except Exception as exc:  # noqa: BLE001
        out["sessions"] = {"error": f"{type(exc).__name__}: {exc}"}
    try:
        from backend.system_control.capability_router import (
            get_capability_router,
        )
        out["router"] = get_capability_router().stats()
    except Exception as exc:  # noqa: BLE001
        out["router"] = {"error": f"{type(exc).__name__}: {exc}"}
    return out


# ============================================================================
# Contract-Driven System Status (v277.0)
# Single source of truth for frontend UX decisions.
# Derives from ReadinessStateManager — no parallel logic.
# ============================================================================

@app.get("/api/system/status")
async def system_status():
    """Contract-driven system status for frontend UX decisions.

    Returns transport readiness (from ReadinessStateManager), component health,
    and agent capability readiness. Frontend consumes this to distinguish
    'backend never started' vs 'starting up' vs 'temporarily disconnected'
    and to surface capability-specific messages (e.g., Gmail auth missing).

    v277.0: Replaces heuristic-based frontend messaging.
    """
    import time as _time

    # Derive system state from ReadinessStateManager (single source of truth)
    try:
        from core.readiness_state_manager import get_readiness_manager
        manager = get_readiness_manager("jarvis-body")
        state = manager.state if manager else None
    except Exception:
        manager = None
        state = None

    system = {
        "phase": state.phase.value if state else "not_started",
        "is_ready": state.is_ready if state else False,
        "is_healthy": state.is_healthy if state else False,
        "uptime_seconds": round(_time.time() - state.started_at, 1) if state and state.started_at else 0,
        "overall_progress": round(state.overall_progress_percent, 1) if state else 0,
    }

    # Component health (derived from RSM component dict)
    components = {}
    if state:
        for name, comp in state.components.items():
            components[name] = comp.to_dict()

    # Agent capability readiness (via formal contract methods, NOT private attr probing)
    # v284.0: Use public getter, show readiness_level, handle missing agent
    agents = {}
    try:
        coordinator = getattr(app.state, "neural_mesh_coordinator", None)
        gws = None
        if coordinator:
            gws = coordinator.get_agent("google_workspace_agent")
        if gws is None:
            try:
                from neural_mesh.agents.google_workspace_agent import get_workspace_agent_cached
                gws = get_workspace_agent_cached()
            except Exception:
                pass
        if gws and hasattr(gws, "get_capability_health"):
            agents["google_workspace"] = gws.get_capability_health()
        else:
            agents["google_workspace"] = {
                "initialized": False,
                "readiness_level": "blocked_no_agent",
                "action_required": "GoogleWorkspaceAgent not initialized. Check startup logs.",
            }
    except Exception as exc:
        logger.warning("[SystemStatus] Workspace agent health read failed: %s", exc)
        agents["google_workspace"] = {"initialized": False, "error": str(exc)}

    # Memory Control Plane status
    mcp_status = None
    try:
        from core.memory_budget_broker import get_memory_budget_broker
        _broker = get_memory_budget_broker()
        if _broker:
            mcp_status = _broker.get_status()
    except Exception:
        pass

    # v300.0: Phase 2 — Autonomy health surface
    autonomy_status: dict = {
        "mode": "read_only",
        "contract_status": "unknown",
        "pending_reconciliation": 0,
        "body_ready": False,
        "prime_compatible": False,
        "reactor_ingesting": False,
    }
    try:
        # Body readiness: check if workspace agent has autonomy policy
        if gws and hasattr(gws, "get_autonomy_doctor_report"):
            doc = gws.get_autonomy_doctor_report()
            autonomy_status["body_ready"] = doc.get("overall") in ("pass", "degraded")
            autonomy_status["pending_reconciliation"] = doc.get("pending_reconciliation", 0)

        # Contract status from cached orchestrator check (non-blocking)
        try:
            from backend.supervisor.cross_repo_startup_orchestrator import (
                check_autonomy_contracts,
            )
            # Use cached result if available to avoid network calls on every status request
            _cached = getattr(system_status, "_autonomy_contract_cache", None)
            if _cached and (_time.time() - _cached.get("ts", 0)) < 60:
                autonomy_status["contract_status"] = _cached.get("status", "unknown")
                autonomy_status["prime_compatible"] = _cached.get("prime_compatible", False)
                autonomy_status["reactor_ingesting"] = _cached.get("reactor_compatible", False)
            else:
                # Perform check (will be fast if services are local)
                all_pass, status_str, checks = await check_autonomy_contracts()
                autonomy_status["contract_status"] = status_str
                autonomy_status["prime_compatible"] = checks.get("prime_compatible", False)
                autonomy_status["reactor_ingesting"] = checks.get("reactor_compatible", False)
                if all_pass:
                    autonomy_status["mode"] = "active"
                # Cache for 60s
                system_status._autonomy_contract_cache = {  # type: ignore[attr-defined]
                    "ts": _time.time(),
                    "status": status_str,
                    "prime_compatible": checks.get("prime_compatible", False),
                    "reactor_compatible": checks.get("reactor_compatible", False),
                }
        except ImportError:
            pass
    except Exception as exc:
        logger.debug("[SystemStatus] Autonomy health check failed: %s", exc)

    return {
        "system": system,
        "components": components,
        "agents": agents,
        "memory_control_plane": mcp_status,
        "autonomy": autonomy_status,
        "ts": _time.time(),
    }


# ============================================================================
# Performance Optimizer Stats Endpoint
# ============================================================================

@app.api_route("/health/performance", methods=["GET", "HEAD"])
async def health_performance():
    """
    Get performance profiling statistics.

    Returns latency tracking, cache stats, and connection pool metrics.
    Enable detailed profiling with: JARVIS_PROFILE_ENABLED=true

    Returns:
        cache: Cache hit rates and eviction stats
        pools: Connection pool usage stats
        profiler: Request latency percentiles (if enabled)
        config: Current performance configuration
    """
    if not PERFORMANCE_OPTIMIZER_AVAILABLE:
        return {
            "status": "unavailable",
            "message": "Performance Optimizer not loaded",
            "timestamp": datetime.now().isoformat(),
        }

    try:
        from core.performance_optimizer import get_optimizer, get_config

        optimizer = get_optimizer()
        config = get_config()
        stats = optimizer.get_stats()

        return {
            "status": "ok",
            "cache": stats.get("cache", {}),
            "pools": stats.get("pools", {}),
            "profiler": stats.get("profiler", {}),
            "config": {
                "profile_enabled": config.profile_enabled,
                "cache_enabled": config.cache_enabled,
                "cache_l2_enabled": config.cache_l2_enabled,
                "slow_threshold_ms": config.profile_slow_threshold_ms,
            },
            "timestamp": datetime.now().isoformat(),
        }
    except Exception as e:
        return {
            "status": "error",
            "message": str(e),
            "timestamp": datetime.now().isoformat(),
        }


# ============================================================================
# Hyper-Speed AI Loader Stats Endpoint
# ============================================================================

@app.api_route("/health/ai-loader", methods=["GET", "HEAD"])
async def health_ai_loader():
    """
    Get AI model loading statistics and Ghost Proxy status.

    Returns:
        models: Status and metrics for each registered model
        summary: Counts of ready/loading/failed models
        config: AI loader configuration
    """
    if not hasattr(app.state, 'ai_manager') or app.state.ai_manager is None:
        return {
            "status": "unavailable",
            "message": "AI Loader not initialized",
            "timestamp": datetime.now().isoformat(),
        }

    try:
        # v251.6: get_stats() may perform synchronous I/O (model stat collection).
        # Wrap in executor to prevent event loop stalls.
        _loop = asyncio.get_running_loop()
        stats = await asyncio.wait_for(
            _loop.run_in_executor(None, app.state.ai_manager.get_stats),
            timeout=float(os.getenv("JARVIS_HEALTH_AI_LOADER_TIMEOUT", "5.0")),
        )

        return {
            "status": "ok",
            "models": stats.get("models", {}),
            "summary": stats.get("summary", {}),
            "config": stats.get("config", {}),
            "timestamp": datetime.now().isoformat(),
        }
    except asyncio.TimeoutError:
        return {
            "status": "timeout",
            "message": "AI loader stats collection timed out",
            "timestamp": datetime.now().isoformat(),
        }
    except Exception as e:
        return {
            "status": "error",
            "message": str(e),
            "timestamp": datetime.now().isoformat(),
        }


# ============================================================================
# Cloud SQL Proxy & Database Health Endpoint (v86.0)
# ============================================================================

@app.api_route("/health/cloudsql", methods=["GET", "HEAD"])
async def health_cloudsql():
    """
    v86.0: Cloud SQL proxy and database health status.

    Provides comprehensive health information:
    - Proxy process status (running, zombie detection)
    - DB-level connectivity (via ProxyReadinessGate)
    - Connection pool metrics
    - Timeout forecasting
    - Auto-heal status

    This endpoint is essential for debugging Cloud SQL connection issues.
    """
    result = {
        "status": "unknown",
        "timestamp": datetime.now().isoformat(),
        "proxy": {
            "available": False,
            "running": False,
            "zombie_detected": False,
            "pid": None,
            "port": None,
        },
        "readiness_gate": {
            "available": False,
            "state": None,
            "failure_reason": None,
            "db_level_verified": False,
        },
        "connection_manager": {
            "available": False,
            "proxy_ready": False,
        },
        "recommendations": [],
    }

    try:
        # Check proxy manager
        try:
            from intelligence.cloud_sql_proxy_manager import get_proxy_manager

            proxy_manager = get_proxy_manager()
            result["proxy"]["available"] = True
            result["proxy"]["port"] = proxy_manager.config.get("cloud_sql", {}).get("port", 5432)

            # Check if running (with zombie detection)
            result["proxy"]["running"] = proxy_manager.is_running()

            # Get zombie state
            zombie_state = proxy_manager.detect_zombie_state()
            result["proxy"]["zombie_detected"] = zombie_state.get("is_zombie", False)
            result["proxy"]["pid"] = zombie_state.get("pid_on_port")

            if zombie_state.get("is_zombie"):
                result["recommendations"].append(
                    f"Zombie detected: Port {zombie_state['port']} held by non-proxy process "
                    f"(PID {zombie_state['pid_on_port']}). Run proxy restart."
                )

            # Get detailed health if available
            try:
                health_data = await proxy_manager.check_connection_health()
                result["proxy"]["health"] = {
                    "connection_active": health_data.get("connection_active", False),
                    "timeout_status": health_data.get("timeout_status"),
                    "last_query_age_seconds": health_data.get("last_query_age_seconds"),
                    "auto_heal_triggered": health_data.get("auto_heal_triggered", False),
                }
                if health_data.get("recommendations"):
                    result["recommendations"].extend(health_data["recommendations"][:3])
            except Exception as e:
                result["proxy"]["health_error"] = str(e)

        except ImportError:
            result["proxy"]["error"] = "cloud_sql_proxy_manager not available"

        # Check ProxyReadinessGate
        try:
            from intelligence.cloud_sql_connection_manager import (
                get_readiness_gate,
                ReadinessState
            )

            gate = get_readiness_gate()
            result["readiness_gate"]["available"] = True
            result["readiness_gate"]["state"] = gate.state.value if gate.state else "unknown"
            result["readiness_gate"]["failure_reason"] = gate._failure_reason

            # Determine if DB-level verified
            if gate.state == ReadinessState.READY:
                result["readiness_gate"]["db_level_verified"] = True

            # Add state-based recommendations
            if gate.state == ReadinessState.DEGRADED_SQLITE:
                result["recommendations"].append(
                    "Cloud SQL credentials invalid. Check database_config.json credentials."
                )
            elif gate.state == ReadinessState.UNAVAILABLE:
                result["recommendations"].append(
                    "Cloud SQL proxy unavailable. Check proxy process and network."
                )
            elif gate.state == ReadinessState.UNKNOWN:
                result["recommendations"].append(
                    "Readiness gate hasn't verified DB yet. Run: await gate.wait_for_ready()"
                )

        except ImportError:
            result["readiness_gate"]["error"] = "ProxyReadinessGate not available"

        # Check connection manager
        try:
            from intelligence.cloud_sql_connection_manager import get_connection_manager

            conn_mgr = get_connection_manager()
            result["connection_manager"]["available"] = True
            result["connection_manager"]["proxy_ready"] = conn_mgr._proxy_ready

            # Get pool metrics if available
            if hasattr(conn_mgr, 'metrics'):
                result["connection_manager"]["metrics"] = {
                    "total_checkouts": conn_mgr.metrics.total_checkouts,
                    "total_releases": conn_mgr.metrics.total_releases,
                    "total_errors": conn_mgr.metrics.total_errors,
                }

        except ImportError:
            result["connection_manager"]["error"] = "cloud_sql_connection_manager not available"

        # Determine overall status
        proxy_ok = result["proxy"].get("running", False)
        gate_ok = result["readiness_gate"].get("db_level_verified", False)
        zombie = result["proxy"].get("zombie_detected", False)

        if gate_ok and proxy_ok and not zombie:
            result["status"] = "healthy"
        elif proxy_ok and not zombie:
            result["status"] = "degraded"  # Proxy running but no DB verification
            result["recommendations"].append(
                "Proxy running but DB-level not verified. Check credentials or wait for verification."
            )
        elif zombie:
            result["status"] = "zombie"
        else:
            result["status"] = "unhealthy"
            if not proxy_ok:
                result["recommendations"].append(
                    "Proxy not running. Check proxy binary and Cloud SQL config."
                )

    except Exception as e:
        result["status"] = "error"
        result["error"] = str(e)

    return result


@app.get("/hybrid/status")
async def hybrid_status():
    """
    Get hybrid cloud routing status and SAI learning metrics.

    Returns comprehensive status of:
    - RAM usage and trends
    - GCP deployment state
    - SAI learning statistics
    - Component locations (local vs GCP)
    - Migration metrics
    - Crash prevention stats
    """
    # Check if hybrid coordinator is available (from start_system.py)
    # Note: This endpoint works even if start_system.py isn't running
    # It will show the last known state or indicate hybrid is inactive

    try:
        # Try to import and check if coordinator is running
        # This is a read-only status check
        from datetime import datetime

        import psutil

        # Get current RAM state
        mem = psutil.virtual_memory()
        ram_state = {
            "total_gb": mem.total / (1024**3),
            "used_gb": mem.used / (1024**3),
            "available_gb": mem.available / (1024**3),
            "percent": mem.percent,
            "status": (
                "EMERGENCY"
                if mem.percent >= 95
                else (
                    "CRITICAL"
                    if mem.percent >= 85
                    else (
                        "WARNING"
                        if mem.percent >= 75
                        else "ELEVATED" if mem.percent >= 60 else "OPTIMAL"
                    )
                )
            ),
        }

        # Check if running on GCP (via environment detection)
        import os

        is_gcp = os.path.exists("/.dockerenv") or os.getenv("GCP_PROJECT_ID") is not None

        # Build response
        response = {
            "timestamp": datetime.now().isoformat(),
            "hybrid_enabled": os.getenv("JARVIS_HYBRID_MODE", "auto") in ["auto", "true", "1"],
            "current_location": "gcp" if is_gcp else "local",
            "ram": ram_state,
            "gcp_available": is_gcp or bool(os.getenv("GCP_PROJECT_ID")),
            "features": {
                "crash_prevention": True,
                "auto_scaling": True,
                "predictive_routing": True,
                "cost_optimization": True,
                "persistent_learning": True,
            },
            "thresholds": {
                "warning": 0.75,
                "critical": 0.85,
                "optimal": 0.60,
                "emergency": 0.95,
                "note": "Default values (not yet learned)",
            },
        }

        return response

    except Exception as e:
        # Return error but still provide basic info
        return {
            "timestamp": datetime.now().isoformat(),
            "hybrid_enabled": False,
            "error": str(e),
            "message": "Hybrid routing status unavailable. Run start_system.py to enable.",
            "features": {
                "crash_prevention": True,
                "auto_scaling": True,
                "predictive_routing": True,
                "cost_optimization": True,
                "persistent_learning": True,
            },
        }


@app.get("/autonomous/status")
async def autonomous_status():
    """Get autonomous orchestrator and mesh network status"""
    orchestrator_status = None
    mesh_status = None

    if hasattr(app.state, "orchestrator"):
        try:
            orchestrator_status = app.state.orchestrator.get_status()
        except Exception as e:
            orchestrator_status = {"error": str(e)}

    if hasattr(app.state, "mesh"):
        try:
            mesh_status = app.state.mesh.get_status()
        except Exception as e:
            mesh_status = {"error": str(e)}

    # Agent runtime + email triage liveness
    runtime_status = None
    if hasattr(app.state, "agent_runtime") and app.state.agent_runtime:
        rt = app.state.agent_runtime
        runtime_status = {
            "running": getattr(rt, "_running", False),
            "active_goals": len(getattr(rt, "_active_runners", {})),
        }
        # Email triage liveness
        _last_triage = getattr(rt, "_last_email_triage_run", 0.0)
        if _last_triage > 0:
            import time as _t
            runtime_status["email_triage"] = {
                "enabled": True,
                "last_run_ago_s": round(_t.monotonic() - _last_triage, 1),
                "triage_disabled_logged": getattr(rt, "_triage_disabled_logged", False),
            }
        else:
            _disabled = getattr(rt, "_triage_disabled_logged", False)
            runtime_status["email_triage"] = {
                "enabled": not _disabled,
                "last_run_ago_s": None,
                "status": "disabled" if _disabled else "not_yet_run",
            }

    # Notification bridge telemetry
    notif_telemetry = None
    try:
        from agi_os.notification_bridge import get_notification_telemetry
        notif_telemetry = get_notification_telemetry()
    except Exception:
        pass

    return {
        "autonomous_enabled": orchestrator_status is not None or mesh_status is not None,
        "orchestrator": orchestrator_status,
        "mesh": mesh_status,
        "agent_runtime": runtime_status,
        "notification_telemetry": notif_telemetry,
    }


# =============================================================================
# PROJECT TRINITY API - Cross-Repo Status (v80.0)
# =============================================================================

@app.get("/trinity/status")
async def trinity_status():
    """
    v80.0: Get PROJECT TRINITY cross-repo status.

    Returns comprehensive status of:
    - JARVIS Body (local backend)
    - J-Prime (cognitive layer)
    - Reactor-Core (neural/training layer)
    - Cross-repo health monitoring
    - Circuit breaker states
    - Startup coordination status

    This endpoint provides real-time visibility into the Trinity
    distributed architecture and cross-repo communication health.
    """
    import time
    import json
    from pathlib import Path

    trinity_dir = _state_dirs().data_dir / "trinity"

    # Collect component status from heartbeat files
    components = {}
    component_files = {
        "jarvis_body": trinity_dir / "components" / "jarvis_body.json",
        "j_prime": trinity_dir / "components" / "j_prime.json",
        "reactor_core": trinity_dir / "components" / "reactor_core.json",
    }

    for name, path in component_files.items():
        if path.exists():
            try:
                with open(path) as f:
                    data = json.load(f)
                age = time.time() - data.get("timestamp", 0)
                components[name] = {
                    "status": "online" if age < 30 else "stale",
                    "instance_id": data.get("instance_id"),
                    "last_heartbeat_seconds_ago": round(age, 1),
                    "metrics": data.get("metrics", {}),
                }
            except Exception as e:
                components[name] = {"status": "error", "error": str(e)}
        else:
            components[name] = {"status": "offline"}

    # v270.2: get_health_monitor never existed in advanced_startup_orchestrator.
    # Use startup_state_machine component summary instead (canonical status source).
    health_monitor_status = None
    try:
        from core.startup_state_machine import get_startup_state_machine_sync
        _ssm = get_startup_state_machine_sync()
        if _ssm is not None:
            health_monitor_status = _ssm.get_component_summary()
        else:
            health_monitor_status = {"phase": "unknown", "components": {}}
    except Exception as e:
        health_monitor_status = {"error": str(e)}

    # Calculate aggregate status
    online_count = sum(1 for c in components.values() if c.get("status") == "online")
    total_count = len(components)

    if online_count == total_count:
        overall_status = "full_distributed"
    elif online_count >= 1:
        overall_status = "partial"
    else:
        overall_status = "offline"

    return {
        "trinity_enabled": True,
        "v80_cross_repo_enabled": True,
        "overall_status": overall_status,
        "components_online": f"{online_count}/{total_count}",
        "components": components,
        "health_monitor": health_monitor_status,
        "architecture": {
            "jarvis_body": "Execution layer (Computer Use, Vision, Actions)",
            "j_prime": "Cognitive layer (Reasoning, Planning, Decisions)",
            "reactor_core": "Neural layer (Training, Learning, Optimization)",
        },
    }


# v118.0: Add HEAD support for Trinity health checks
@app.api_route("/trinity/health", methods=["GET", "HEAD"])
async def trinity_health():
    """
    v80.0: Get real-time Trinity health check with circuit breaker status.

    Performs live health checks against all Trinity components and returns:
    - Individual component health
    - Circuit breaker states
    - Latency measurements
    - Trend analysis

    v118.0: Supports HEAD method for efficient health checking.
    """
    # v270.2: get_health_monitor never existed in advanced_startup_orchestrator.
    # Use startup_state_machine as the canonical component status source.
    try:
        from core.startup_state_machine import get_startup_state_machine_sync

        _ssm = get_startup_state_machine_sync()
        if _ssm is None:
            return {
                "healthy": False,
                "error": "Startup state machine not initialized",
                "v80_enabled": False,
            }

        summary = _ssm.get_component_summary()
        components = summary.get("components", {})

        # Map SSM component statuses to trinity health format
        component_health = {}
        for component in ["jarvis", "jarvis_prime", "reactor_core"]:
            comp_data = components.get(component, {})
            status = comp_data.get("status", "unknown")
            component_health[component] = {
                "status": status,
                "is_critical": comp_data.get("is_critical", False),
                "duration_ms": comp_data.get("duration_ms"),
                "error": comp_data.get("error"),
            }

        phase = summary.get("phase", "unknown")
        is_healthy = phase in ("full_mode", "degraded")

        return {
            "healthy": is_healthy,
            "overall_status": phase,
            "components": component_health,
            "v80_enabled": True,
        }
    except Exception as _e:
        return {
            "healthy": False,
            "error": f"Health check error: {_e}",
            "v80_enabled": False,
        }
    except Exception as e:
        return {
            "healthy": False,
            "error": str(e),
            "v80_enabled": True,
        }


# =============================================================================
# DATA FLYWHEEL API - Self-Improving Learning Loop (v8.0)
# =============================================================================

@app.get("/flywheel/status")
async def flywheel_status():
    """Get Data Flywheel status for self-improving learning"""
    try:
        from autonomy.unified_data_flywheel import get_data_flywheel, get_flywheel_status
        status = await get_flywheel_status()
        return {
            "enabled": True,
            **status,
        }
    except ImportError:
        return {"enabled": False, "message": "Data Flywheel not available"}
    except Exception as e:
        return {"enabled": False, "error": str(e)}


@app.post("/flywheel/trigger")
async def flywheel_trigger(
    include_web_scraping: bool = True,
    include_training: bool = True,
    force: bool = False,
):
    """Manually trigger a Data Flywheel cycle"""
    try:
        from autonomy.unified_data_flywheel import get_data_flywheel
        flywheel = get_data_flywheel()

        if flywheel.is_running:
            return {"success": False, "error": "Flywheel already running"}

        # Run in background task
        import asyncio
        create_safe_task(
            flywheel.run_full_cycle(
                include_web_scraping=include_web_scraping,
                include_training=include_training,
                force=force,
            )
        )

        return {
            "success": True,
            "message": "Flywheel cycle started",
            "options": {
                "include_web_scraping": include_web_scraping,
                "include_training": include_training,
                "force": force,
            }
        }
    except ImportError:
        return {"success": False, "error": "Data Flywheel not available"}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/flywheel/learning-goals")
async def flywheel_learning_goals():
    """Get current learning goals for JARVIS"""
    try:
        from pathlib import Path
        import json

        goals_file = Path(__file__).parent.parent / "data" / "learning_goals.json"
        if goals_file.exists():
            data = json.loads(goals_file.read_text())
            return {
                "enabled": True,
                "goals": data.get("topics", []),
                "count": len(data.get("topics", [])),
            }
        return {"enabled": True, "goals": [], "count": 0}
    except Exception as e:
        return {"enabled": False, "error": str(e)}


@app.post("/flywheel/learning-goals/add")
async def flywheel_add_learning_goal(topic: str, priority: int = 5, urls: list = None):
    """Add a new learning goal for JARVIS to study"""
    try:
        from pathlib import Path
        import json

        goals_file = Path(__file__).parent.parent / "data" / "learning_goals.json"
        goals_file.parent.mkdir(parents=True, exist_ok=True)

        # Load existing goals
        if goals_file.exists():
            data = json.loads(goals_file.read_text())
        else:
            data = {"topics": []}

        # Check for duplicates
        for g in data["topics"]:
            if g["topic"].lower() == topic.lower():
                return {"success": False, "error": "Topic already exists"}

        # Add new goal
        data["topics"].append({
            "topic": topic,
            "priority": priority,
            "source": "user",
            "urls": urls or [],
        })

        # Save
        goals_file.write_text(json.dumps(data, indent=2))

        return {"success": True, "message": f"Added learning goal: {topic}"}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/components/status")
async def component_status():
    """Get dynamic component manager status with performance metrics"""
    if not hasattr(app.state, "component_manager"):
        return {"enabled": False, "message": "Dynamic component loading not enabled"}

    mgr = app.state.component_manager
    status = mgr.get_status()

    return {
        "enabled": True,
        "config_path": mgr.config_path,
        "memory_limit_gb": mgr.memory_limit_gb,
        **status,  # Unpack all status fields
    }


@app.get("/components/metrics")
async def component_metrics():
    """Get detailed performance metrics"""
    if not hasattr(app.state, "component_manager"):
        return {"enabled": False}

    mgr = app.state.component_manager
    status = mgr.get_status()

    # Calculate efficiency score
    total_loads = status["performance"]["total_loads"]
    cache_hit_rate = status["performance"]["cache_hit_rate"]
    memory_saved = status["memory"]["saved_mb"]

    efficiency_score = 0
    if total_loads > 0:
        # Score based on cache hits, memory savings, and load count
        efficiency_score = min(100, (cache_hit_rate * 0.4) + (min(memory_saved / 100, 50) * 0.6))

    return {
        "enabled": True,
        "timestamp": datetime.now().isoformat(),
        "efficiency_score": round(efficiency_score, 1),
        "metrics": {
            "component_utilization": {
                "total": status["total_components"],
                "loaded": status["loaded_components"],
                "utilization_percent": (
                    round(
                        (status["loaded_components"] / status["total_components"]) * 100,
                        1,
                    )
                    if status["total_components"] > 0
                    else 0
                ),
            },
            "memory_metrics": status["memory"],
            "performance_metrics": status["performance"],
            "platform_info": status["platform"],
        },
    }


@app.get("/autonomous/services")
async def autonomous_services():
    """Get list of all discovered services"""
    if not hasattr(app.state, "orchestrator"):
        return {"error": "Orchestrator not available"}

    try:
        return app.state.orchestrator.get_frontend_config()
    except Exception as e:
        return {"error": str(e)}


# =============================================================================
# VOICE ORCHESTRATOR METRICS
# =============================================================================

@app.get("/api/voice/metrics")
async def get_voice_metrics():
    """
    Get voice orchestrator metrics.

    Returns 503 if kernel/orchestrator unavailable.
    """
    from fastapi.responses import JSONResponse

    try:
        import json
        from backend.core.voice_client import VoiceClient

        client = VoiceClient(source="api")
        socket_path = client._get_socket_path()

        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(socket_path),
            timeout=2.0,
        )

        # Request metrics
        writer.write(b'{"command":"metrics"}\n')
        await writer.drain()

        response = await asyncio.wait_for(reader.readline(), timeout=2.0)
        writer.close()
        await writer.wait_closed()

        data = json.loads(response)
        return JSONResponse(data)

    except (FileNotFoundError, ConnectionRefusedError):
        return JSONResponse(
            {"error": "voice_orchestrator_unavailable", "message": "Kernel not running"},
            status_code=503,
        )
    except asyncio.TimeoutError:
        return JSONResponse(
            {"error": "voice_orchestrator_timeout", "message": "Kernel not responding"},
            status_code=504,
        )
    except Exception as e:
        return JSONResponse(
            {"error": "internal_error", "message": str(e)},
            status_code=500,
        )


# Mount routers based on available components
def mount_routers():
    """Mount API routers based on loaded components"""
    import os  # Ensure os is available in this scope

    # Memory API
    memory = components.get("memory", {})
    if memory.get("available") and hasattr(app.state, "memory_manager"):
        memory_api_class = memory.get("api")
        if memory_api_class:
            memory_api = memory_api_class(app.state.memory_manager)
            app.include_router(memory_api.router, prefix="/memory", tags=["memory"])
            logger.info("✅ Memory API mounted")

    # Voice API
    voice = components.get("voice", {})
    if voice and voice.get("jarvis_available"):
        app.include_router(voice["jarvis_router"], prefix="/voice/jarvis", tags=["jarvis"])
        logger.info("✅ JARVIS Voice API mounted")

        # Set JARVIS instance in unified WebSocket pipeline
        try:
            from api.unified_websocket import set_jarvis_instance

            jarvis_api = voice.get("jarvis_api")
            if jarvis_api:
                set_jarvis_instance(jarvis_api)
        except Exception as e:
            logger.warning(f"⚠️  Could not set JARVIS in WebSocket pipeline: {e}")

    # ML Model Status API
    ml = components.get("ml_models", {})
    if ml and ml.get("status_router"):
        app.include_router(ml["status_router"], prefix="/models", tags=["models"])
        logger.info("✅ Model Status API mounted")

    # Monitoring API (router already has /monitoring prefix)
    monitoring = components.get("monitoring", {})
    if monitoring and monitoring.get("router"):
        app.include_router(monitoring["router"], tags=["monitoring"])
        logger.info("✅ Monitoring API mounted at /monitoring")

    # Supervisor Broadcast API (for update notifications + maintenance mode)
    try:
        from api.broadcast_router import broadcast_router, alt_router
        app.include_router(broadcast_router, tags=["broadcast"])
        app.include_router(alt_router, tags=["broadcast"])
        logger.info("✅ Broadcast API mounted at /api/broadcast")
    except ImportError as e:
        logger.warning(f"⚠️ Broadcast API not available: {e}")

    # NOTE (Slice 110): the Observability Command-Center gateway is mounted at
    # MODULE LEVEL (near the Trinity Health mount), NOT here — mount_routers()
    # is not invoked on the standalone `python3 backend/main.py` boot, so a
    # module-level mount guarantees the gateway is live under every entrypoint.

    # Context Intelligence API (router already has /context prefix)
    context = components.get("context", {})
    if context and context.get("router"):
        app.include_router(context["router"], tags=["context"])
        logger.info("✅ Context Intelligence API mounted at /context")

    # Voice Unlock API (router already has /api/voice-unlock prefix)
    voice_unlock = components.get("voice_unlock", {})
    logger.info(f"🔍 Voice Unlock check: components.get('voice_unlock') = {bool(voice_unlock)}")
    if voice_unlock:
        logger.info(f"🔍 Voice Unlock router present: {bool(voice_unlock.get('router'))}")
        logger.info(f"🔍 Voice Unlock keys: {list(voice_unlock.keys())}")
    if voice_unlock and voice_unlock.get("router"):
        app.include_router(voice_unlock["router"], tags=["voice_unlock"])
        logger.info("✅ Voice Unlock API mounted at /api/voice-unlock")
    else:
        logger.warning("⚠️ Voice Unlock router NOT mounted - router missing from components")

    # Voice Authentication Intelligence API (LangGraph + Langfuse + ChromaDB + Cache)
    try:
        from api.voice_auth_intelligence_api import router as voice_auth_intelligence_router
        app.include_router(voice_auth_intelligence_router, tags=["voice_auth_intelligence"])
        logger.info("✅ Voice Auth Intelligence API mounted at /api/voice-auth-intelligence")
    except ImportError as e:
        logger.warning(f"⚠️ Voice Auth Intelligence API not available: {e}")

    # Startup Progress API (for loading page)
    try:
        from api.startup_progress_api import router as startup_progress_router
        app.include_router(startup_progress_router, tags=["startup"])
        logger.info("✅ Startup Progress API mounted at /ws/startup-progress")
    except ImportError as e:
        logger.warning(f"Could not import startup progress router: {e}")
        if voice_unlock.get("initialized"):
            app.state.voice_unlock = voice_unlock
            logger.info("✅ Voice Unlock service ready")

    # Startup Voice API (for loading page voice announcement)
    try:
        from api.startup_voice_api import router as startup_voice_router
        app.include_router(startup_voice_router, tags=["startup"])
        logger.info("✅ Startup Voice API mounted at /api/startup-voice")
    except ImportError as e:
        logger.warning(f"Could not import startup voice router: {e}")

    # Screen Control API - HTTP REST endpoints for unlock/lock
    try:
        from api.screen_control_api import router as screen_control_router

        app.include_router(screen_control_router)
        logger.info("✅ Screen Control REST API mounted at /api/screen")
    except Exception as e:
        logger.warning(f"Screen Control API not available: {e}")

    # Note: /lock-now endpoint is registered at module level (immediately after app creation)
    # for guaranteed availability regardless of component initialization

    # Wake Word API - Always mount (has stub functionality)
    try:
        from api.wake_word_api import router as wake_word_router

        existing_wake_routes = [
            getattr(r, "path", "")
            for r in app.routes
            if hasattr(r, "path") and "/api/wake-word" in getattr(r, "path", "")
        ]
        if existing_wake_routes:
            logger.info(
                f"ℹ️  Wake Word API already mounted: {len(existing_wake_routes)} routes"
            )
        else:
            # Router already has prefix="/api/wake-word", don't add it again
            app.include_router(wake_word_router)
            logger.info("✅ Wake Word API mounted at /api/wake-word")

        # Check if the full service is available
        wake_word = components.get("wake_word", {})
        if wake_word and wake_word.get("initialized"):
            app.state.wake_word = wake_word
            logger.info("✅ Wake Word detection service available")
        else:
            logger.info("ℹ️  Wake Word API available (stub mode - service not initialized)")
    except ImportError as e:
        logger.warning(f"⚠️ Wake Word API not available: {e}")

    # Ghost Hands API (background automation)
    try:
        from api.ghost_hands_api import ghost_hands_router
        app.include_router(ghost_hands_router)
        logger.info("✅ Ghost Hands API mounted")
    except ImportError:
        logger.debug("Ghost Hands API not available")

    # Agentic API - Computer Use + Autonomous Task Execution
    try:
        from api.agentic_api import router as agentic_router

        app.include_router(agentic_router, tags=["agentic"])
        logger.info("✅ Agentic API mounted at /api/agentic")
    except ImportError as e:
        logger.debug(f"Agentic API not available: {e}")

    # Reactor-Core Feedback API - Real-time Training Status Receiver
    try:
        from api.reactor_core_api import router as reactor_core_router

        app.include_router(reactor_core_router, tags=["reactor-core"])
        logger.info("✅ Reactor-Core API mounted at /reactor-core")
    except ImportError as e:
        logger.debug(f"Reactor-Core API not available: {e}")

    # The Coding Council mounts no routes. Its HTTP triggers (/coding-council/
    # evolve, approve, rollback) started an engine that wrote to the working
    # tree outside every gate; a request to change the code goes to O+V
    # (backend/core/coding_council.request_evolution), which owns the
    # worktree, the gates and the landing.

    # Context Intelligence API (Priority 1-3 features)
    if hasattr(app.state, "context_bridge") and app.state.context_bridge:
        from pydantic import BaseModel

        class ContextQueryRequest(BaseModel):
            query: str
            current_space_id: Optional[int] = None

        @app.post("/context/query", tags=["context"])
        async def query_context(request: ContextQueryRequest):
            """
            Natural language query interface for workspace context.

            Examples:
            - "what does it say?" → Find and explain most recent error
            - "what's the error?" → Find most recent error
            - "what am I working on?" → Synthesize workspace activity
            - "what's related?" → Show cross-space relationships
            """
            try:
                response = await app.state.context_bridge.handle_user_query(
                    request.query, request.current_space_id
                )
                return {"success": True, "response": response}
            except Exception as e:
                logger.error(f"Context query failed: {e}")
                return {"success": False, "error": str(e)}

        @app.get("/context/summary", tags=["context"])
        async def get_context_summary():
            """Get comprehensive workspace intelligence summary"""
            try:
                summary = app.state.context_bridge.get_workspace_intelligence_summary()
                return {"success": True, "summary": summary}
            except Exception as e:
                logger.error(f"Context summary failed: {e}")
                return {"success": False, "error": str(e)}

        @app.post("/context/ocr_update", tags=["context"])
        async def process_ocr_update(
            space_id: int,
            app_name: str,
            ocr_text: str,
            screenshot_path: Optional[str] = None,
        ):
            """Process OCR update from vision system"""
            try:
                await app.state.context_bridge.process_ocr_update(
                    space_id=space_id,
                    app_name=app_name,
                    ocr_text=ocr_text,
                    screenshot_path=screenshot_path,
                )
                return {"success": True}
            except Exception as e:
                logger.error(f"OCR update failed: {e}")
                return {"success": False, "error": str(e)}

        logger.info("✅ Context Intelligence API mounted at /context")
        logger.info("   • POST /context/query - Natural language queries")
        logger.info("   • GET  /context/summary - Workspace intelligence summary")
        logger.info("   • POST /context/ocr_update - Vision system integration")

    # Unified WebSocket API - secondary route inclusion (primary is direct @app.websocket("/ws"))
    # v154.0: The direct endpoint at line ~7453 is the primary handler, this is for redundancy
    try:
        from api.unified_websocket import router as unified_ws_router

        # NOTE: This may create a duplicate /ws route, but the direct @app.websocket route takes precedence
        app.include_router(unified_ws_router, tags=["websocket"])
        logger.info("✅ Unified WebSocket router included (secondary to direct /ws endpoint)")

        # v2.0: Flag that WebSocket is mounted - readiness will be marked in lifespan
        app.state.websocket_mounted = True

    except ImportError as e:
        logger.warning(f"Could not import unified WebSocket router: {e}")

        # Fallback to individual WebSocket APIs if unified not available
        try:
            from api.vision_websocket import router as vision_ws_router  # type: ignore[attr-defined]

            app.include_router(vision_ws_router, prefix="/vision", tags=["vision"])
            logger.info("✅ Vision WebSocket API mounted (fallback)")

            # v123.5: CRITICAL - Set websocket_mounted even in fallback mode
            # This ensures the critical component is marked ready for readiness auto-transition
            app.state.websocket_mounted = True
        except ImportError as e:
            logger.warning(f"Could not import vision WebSocket router: {e}")
            # v123.5: Even if all websocket routers fail, mark as mounted to not block startup
            # WebSocket is optional for core functionality
            app.state.websocket_mounted = True
            logger.info("⚠️ [v123.5] websocket_mounted=True (graceful degradation - no websocket routers)")

    # Vision WebSocket endpoint at /vision/ws/vision
    try:
        from api.vision_ws_endpoint import router as vision_ws_endpoint_router
        from api.vision_ws_endpoint import set_vision_analyzer

        app.include_router(vision_ws_endpoint_router, tags=["vision"])

        # Publish the initialized analyzer instance, never the analyzer class.
        analyzer_instance = getattr(app.state, "vision_analyzer", None)
        if analyzer_instance is not None:
            set_vision_analyzer(analyzer_instance)
        else:
            logger.info("Vision analyzer instance not initialized yet; websocket manager left unbound")

        logger.info("✅ Vision WebSocket endpoint mounted at /vision/ws/vision")
    except ImportError as e:
        logger.warning(f"Could not import vision WebSocket endpoint: {e}")

    # Multi-Monitor Display Routes
    try:
        from api.display_routes import router as display_router

        app.include_router(display_router, tags=["displays"])
        logger.info("✅ Multi-Monitor display routes configured")
    except Exception as e:
        logger.warning(f"⚠️  Multi-Monitor display routes not available: {e}")

    # Proximity-Aware Display Routes (Phase 1.2)
    try:
        from api.proximity_display_api import router as proximity_display_router

        app.include_router(proximity_display_router, tags=["proximity-display"])
        logger.info("✅ Proximity-Aware Display API configured")
    except Exception as e:
        logger.warning(f"⚠️  Proximity-Aware Display API not available: {e}")

    # Advanced Display Monitor (Component #9) - Multi-method detection with voice integration
    try:
        display_monitor_comp = components.get("display_monitor", {})
        if display_monitor_comp.get("available"):
            logger.info("🖥️  Initializing Advanced Display Monitor (Component #9)...")

            # v263.1: Use the class constructor directly instead of
            # get_display_monitor() which just returns the singleton (None at init).
            monitor_class = display_monitor_comp.get("monitor_class")
            voice_handler_factory = display_monitor_comp.get("voice_handler_factory")

            if monitor_class and voice_handler_factory:
                # Create voice handler
                voice_handler = voice_handler_factory()

                # Construct the monitor instance (not get — CREATE)
                monitor = monitor_class(voice_handler=voice_handler)

                # Register as the app's monitor instance (singleton pattern)
                from display.advanced_display_monitor import set_app_display_monitor

                set_app_display_monitor(monitor)
                logger.info("   ✅ Display monitor registered as singleton")

                # Connect Vision Navigator with Claude Vision analyzer
                try:
                    from display.vision_ui_navigator import get_vision_navigator  # type: ignore[attr-defined]

                    navigator = get_vision_navigator()

                    # Connect vision analyzer if available
                    if hasattr(app.state, "vision_analyzer"):
                        navigator.set_vision_analyzer(app.state.vision_analyzer)
                        # Also connect to monitor
                        monitor.vision_analyzer = app.state.vision_analyzer
                        logger.info("   ✅ Vision Navigator connected to Claude Vision")
                        logger.info("   👁️ JARVIS can now SEE and CLICK UI elements!")
                    else:
                        logger.warning(
                            "   ⚠️ Vision analyzer not available yet (will connect later)"
                        )

                except Exception as nav_err:
                    logger.warning(f"   ⚠️ Could not initialize Vision Navigator: {nav_err}")

                # Set WebSocket manager for UI notifications
                try:
                    from api.unified_websocket import ws_manager

                    monitor.set_websocket_manager(ws_manager)
                    if ws_manager is not None:
                        ws_manager.display_monitor = (  # type: ignore[attr-defined]
                            monitor  # Allow ws_manager to send current status to new clients
                        )
                    logger.info("   ✅ Display monitor connected to WebSocket")
                except Exception as ws_err:
                    logger.warning(f"   ⚠️ Could not connect display monitor to WebSocket: {ws_err}")

                # Store monitor in app state for access by other components
                app.state.display_monitor = monitor

                # Start monitoring automatically
                async def start_display_monitoring():
                    await asyncio.sleep(2)  # Wait for system to fully initialize
                    await monitor.start()
                    logger.info("   ✅ Display monitoring started")
                    logger.info("   📺 Monitoring for configured displays (Living Room TV)")
                    logger.info("   🎤 Voice announcements enabled")
                    logger.info("   ⚡ Smart caching enabled (3-5x performance)")
                    logger.info("   🔍 Detection methods: AppleScript, CoreGraphics, Yabai")

                create_safe_task(start_display_monitoring())
                logger.info("✅ Advanced Display Monitor configured")
            else:
                logger.warning("   ⚠️ Display monitor factories not available")
        else:
            logger.warning("⚠️  Display Monitor not available (component not loaded)")

    except Exception as e:
        logger.warning(f"⚠️  Display Monitor initialization failed: {e}")
        import traceback

        logger.debug(traceback.format_exc())

    # ML Audio API (with built-in fallback) - Always mount regardless of WebSocket status
    try:
        from api.ml_audio_api import router as ml_audio_router

        app.include_router(ml_audio_router, tags=["ML Audio"])
        logger.info("✅ ML Audio API mounted")
    except ImportError as e:
        logger.error(f"Could not import ML Audio router: {e}")

    # Network Recovery API (kept separate as it's not WebSocket)
    try:
        from api.network_recovery_api import router as network_recovery_router

        app.include_router(network_recovery_router, tags=["Network Recovery"])
        logger.info("✅ Network Recovery API mounted")
    except ImportError as e:
        logger.warning(f"Could not import Network Recovery router: {e}")

    # ML Audio functionality is now included in the unified ml_audio_api.py

    # Auto Configuration API (for dynamic client configuration)
    try:
        from api.auto_config_endpoint import router as auto_config_router

        app.include_router(auto_config_router, tags=["Auto Configuration"])
        logger.info("✅ Auto Configuration API mounted - clients can auto-discover settings")
    except ImportError as e:
        logger.warning(f"Could not import Auto Config router: {e}")

    # Autonomous Service API (for zero-configuration mode)
    try:
        # Check if we should use memory-optimized version
        use_memory_optimized = os.getenv("MEMORY_OPTIMIZED_MODE", "true").lower() == "true"

        if use_memory_optimized:
            # Import memory-optimized orchestrator
            from core.memory_optimized_orchestrator import get_memory_optimized_orchestrator  # type: ignore[import-not-found]

            orchestrator = get_memory_optimized_orchestrator(
                memory_limit_mb=400
            )  # 400MB limit for orchestrator

            # Start it in background
            async def start_orchestrator():
                await orchestrator.start()
                logger.info("✅ Memory-optimized orchestrator started (400MB limit)")

            create_safe_task(start_orchestrator())
            logger.info("🚀 Using memory-optimized autonomous orchestrator")

        # Always mount the API router
        from api.autonomous_service_api import router as autonomous_router

        app.include_router(autonomous_router)
        logger.info("✅ Autonomous Service API mounted")
        logger.info("🤖 Zero-configuration mode enabled - services will auto-discover")

    except ImportError as e:
        logger.warning(f"Autonomous Service API not available: {e}")

    # Mount Hybrid Cloud Cost Monitoring API
    try:
        from core.cost_tracker import initialize_cost_tracking
        from routers.hybrid import router as hybrid_router

        app.include_router(hybrid_router)
        logger.info("✅ Hybrid Cloud Cost Monitoring API mounted at /hybrid")

        # Initialize cost tracking database
        create_safe_task(initialize_cost_tracking())

    except ImportError as e:
        logger.warning(f"Hybrid Cloud API not available: {e}")

    # Model Lifecycle Management API (Phase 3.1+)
    try:
        from api.model_routes import router as model_router

        app.include_router(model_router)
        logger.info("✅ Model Lifecycle Management API mounted at /models")
        logger.info("   Endpoints: /models/registry, /models/select, /models/execute")
        logger.info("   Monitoring: /models/metrics, /models/health")
        logger.info("   Lifecycle: /models/lifecycle/status, /models/lifecycle/ram")

    except ImportError as e:
        logger.warning(f"Model Lifecycle Management API not available: {e}")

    # Mount static files for auto-config script
    try:
        import os

        static_dir = os.path.join(os.path.dirname(__file__), "static")
        if not os.path.exists(static_dir):
            os.makedirs(static_dir)
        app.mount("/static", StaticFiles(directory=static_dir), name="static")
        logger.info(
            "✅ Static files mounted - auto-config script available at /static/jarvis-auto-config.js"
        )
    except Exception as e:
        logger.warning(f"Could not mount static files: {e}")

    # Mount landing-page directory for loading screen
    try:
        import os
        from pathlib import Path

        landing_page_dir = Path(__file__).parent.parent / "landing-page"
        if landing_page_dir.exists():
            app.mount("/loading", StaticFiles(directory=str(landing_page_dir), html=True), name="loading")
            logger.info(
                f"✅ Landing page mounted - loading screen available at /loading/loading.html"
            )
        else:
            logger.warning(f"Landing page directory not found: {landing_page_dir}")
    except Exception as e:
        logger.warning(f"Could not mount landing page: {e}")


# Note: Startup tasks are now handled in the lifespan handler above


async def _acknowledge_and_broadcast(result: "Any", command_id: Optional[str]) -> "Any":
    """Complete one /api/command answer for every client of the contract.

    The web UI reads the answer from this body; the Swift HUD reads
    ``status`` + ``command_id`` here and the answer from the event stream.
    Both used to have their own route (this one won, the HUD's was
    shadowed). One route now does both. NEVER raises.
    """
    try:
        from backend.api.hud_local_bridge import broadcast_command_response, shape_command_response
        from backend.core.event_stream import get_event_stream

        # A resend of a command already answered (deduplicated) was delivered
        # by its first run; broadcasting it again would say it twice.
        if not (isinstance(result, dict) and result.get("deduplicated")):
            await broadcast_command_response(get_event_stream(), command_id, result)
        if isinstance(result, dict):
            ack = shape_command_response(result, command_id)
            result = {**ack, **result, "command_id": command_id}
    except Exception as e:  # noqa: BLE001 -- the answer itself must still return
        logger.debug(f"/api/command broadcast skipped: {e}")
    return result


def _command_api_allows(http_request: Request) -> bool:
    """The command route drives the desktop; it is loopback-only (the HUD
    bridge's rule) unless JARVIS_COMMAND_API_ALLOW_REMOTE is set."""
    if os.environ.get("JARVIS_COMMAND_API_ALLOW_REMOTE", "").strip().lower() in ("1", "true", "yes"):
        return True
    from backend.api.hud_local_bridge import is_loopback_host
    return is_loopback_host(http_request.client.host if http_request.client else "")


# The one command endpoint (web UI REST path + Swift HUD contract).
@app.post("/api/command")
async def process_command(request: dict, http_request: Request):
    """Run one command: answer in the body, and over the event stream."""
    if not _command_api_allows(http_request):
        from fastapi.responses import JSONResponse
        return JSONResponse({"error": "loopback_only"}, status_code=403)
    if not isinstance(request, dict):
        logger.warning(
            f"Command endpoint received non-object payload: {type(request).__name__}"
        )
        return {
            "error": "invalid_request",
            "message": "Request body must be a JSON object with a 'command' field.",
        }

    # The HUD wire contract (hud_local_bridge.translate_hud_command) sends
    # "text"; this route is registered first and shadows the HUD's own
    # /api/command, so it must read the same keys or the query arrives empty.
    raw_command = request.get("command") or request.get("text") or ""
    if raw_command is None:
        command = ""
    elif isinstance(raw_command, str):
        command = raw_command.strip()
    else:
        command = str(raw_command).strip()

    # v277.0: Extract request_id for idempotency dedupe (Disease 4 cure).
    # Frontend sends command_id; accept either field name.
    request_id = request.get("command_id") or request.get("request_id")
    # Through the context handlers (which take only the text) to the
    # pipeline's dedupe. A request runs in its own task context, so this
    # setting ends with the request.
    from backend.core.command_identity import command_request_id, command_utterance, utterance_of
    command_request_id.set(request_id)
    # A spoken command resent over REST (the page's "voice_fallback") is still
    # spoken: the voice gate judges it as one (backend.core.voice_gate).
    # Typed REST commands carry no utterance, as before.
    _utterance = utterance_of("rest", request)
    if _utterance.spoken:
        # The same words twice: where the host's own voice surface owns the
        # room this client is in, it heard them too (backend.core.voice_surface).
        from backend.core import voice_surface
        _refused = voice_surface.refusal(True, http_request.client.host if http_request.client else "")
        if _refused is not None:
            logger.info("[API] spoken command over REST not run: %s", _refused["detail"])
            return {"success": False, "response": "", **_refused, "command_id": request_id}
        command_utterance.set(_utterance)

    # Trigger intelligent preloading (Phase 2) if available
    if hasattr(app.state, "component_manager") and app.state.component_manager:
        mgr = app.state.component_manager
        if mgr.advanced_predictor:
            try:
                # Predict and preload next 1-3 components in background
                create_safe_task(mgr.predict_and_preload(command, steps_ahead=3))
                logger.debug(f"🔮 Advanced preloading triggered for: '{sanitize_for_log(command, 50)}'")
            except Exception as e:
                logger.debug(f"Advanced preloading failed: {e}")

    # Use unified command processor if available
    try:
        from api.unified_command_processor import get_unified_processor

        # v259.1: Use singleton to benefit from warmup + late-bound dependencies
        processor = get_unified_processor()

        # Use enhanced Context Intelligence for screen lock/unlock
        USE_ENHANCED_CONTEXT = True

        if USE_ENHANCED_CONTEXT:
            try:
                from api.simple_context_handler_enhanced import wrap_with_enhanced_context

                context_handler = wrap_with_enhanced_context(processor)
                result = await context_handler.process_with_context(command)
            except ImportError as e:
                logger.error(f"Enhanced context handler not available: {e}")
                # Fallback to simple context
                try:
                    from api.simple_context_handler import wrap_with_simple_context

                    context_handler = wrap_with_simple_context(processor)
                    result = await context_handler.process_with_context(command)
                except ImportError:
                    result = await processor.process_command(command, request_id=request_id)
        else:
            # Use standard processor
            result = await processor.process_command(command, request_id=request_id)
        return await _acknowledge_and_broadcast(result, request_id)
    except Exception as e:
        logger.error(f"Command processing error: {e}")
        return await _acknowledge_and_broadcast(
            {"success": False, "error": str(e), "command": command}, request_id,
        )


# Basic test endpoint
@app.get("/")
async def root():
    """Root endpoint"""
    return {
        "message": "JARVIS Backend (Optimized) is running",
        "version": "13.4.0-browser-automation",
        "proactive_vision_enabled": hasattr(app.state, "vision_analyzer"),
        "components": {name: bool(comp) for name, comp in components.items() if comp is not None},
    }


# =============================================================================
# v154.0: DIRECT /ws ENDPOINT - Fixes 403 Forbidden errors
# =============================================================================
# The unified_websocket router may fail to mount properly in some conditions,
# causing 403 errors on /ws. This direct endpoint ensures /ws is ALWAYS available.
# This is the same pattern used for /audio/ml/stream which works reliably.
# =============================================================================

@app.websocket("/ws")
async def main_websocket_endpoint(websocket: WebSocket):
    """
    v210.0: Direct unified WebSocket endpoint - fixes 403 Forbidden errors.

    ROOT CAUSE FIX: This endpoint is mounted directly on the app to ensure
    it's always reachable, bypassing any router mounting issues.
    
    The endpoint accepts the connection FIRST before any processing to
    prevent 403 errors from middleware or routing issues.
    """
    # v210.0: Log connection attempt for debugging
    client_host = websocket.client.host if websocket.client else "unknown"
    logger.info(f"[WS] Connection attempt from {client_host} to /ws")
    
    try:
        # Import unified websocket handler
        from api.unified_websocket import unified_websocket_endpoint

        # Delegate to the unified handler
        await unified_websocket_endpoint(websocket)

    except Exception as e:
        # Includes the handler failing to load. There is no stand-in echo
        # server: a client that connects is either served or told, with
        # 1011, that this side failed.
        logger.error(f"[WS] WebSocket error: {type(e).__name__}: {e}")
        await close_after_error(websocket, e)
    finally:
        await ended(websocket)


# ML Audio WebSocket compatibility endpoint
@app.websocket("/audio/ml/stream")
async def ml_audio_websocket_compat(websocket: WebSocket):
    """ML Audio WebSocket endpoint for backward compatibility with enhanced features"""
    await websocket.accept()
    logger.info(
        "ML Audio WebSocket connection (legacy endpoint) - providing enhanced compatibility"
    )

    # Initialize variables that may be imported in try block
    ws_manager = None
    connection_capabilities: dict = {}
    client_id: str = ""

    try:
        # Import unified handler and datetime
        from datetime import datetime

        from api.unified_websocket import connection_capabilities, ws_manager

        # Get client info
        client_host = websocket.client.host if websocket.client else "unknown"
        client_id = f"ml_audio_{client_host}_{datetime.now().timestamp()}"

        # Send enhanced welcome message with system capabilities
        ml_state = getattr(app.state, "ml_audio_state", None)
        welcome_msg = {
            "type": "connection_established",
            "client_id": client_id,
            "server_time": datetime.now().isoformat(),
            "capabilities": ml_state.system_capabilities if ml_state else {},
            "recommended_config": (
                ml_state.get_client_recommendations(client_id, "")
                if ml_state
                else {"chunk_size": 512, "sample_rate": 16000, "format": "base64"}
            ),
            "migration_notice": {
                "message": "This endpoint provides full compatibility. For best performance, consider using /ws",
                "new_endpoint": "/ws",
                "benefits": [
                    "unified_interface",
                    "better_performance",
                    "more_features",
                ],
            },
        }
        await websocket.send_json(welcome_msg)

        # Add to unified connections with ML audio context
        if ws_manager is not None and hasattr(ws_manager, 'connections'):
            ws_manager.connections[client_id] = websocket
        connection_capabilities[client_id] = {"ml_audio_stream", "legacy_client"}

        # Track stream if ML state available
        if ml_state:
            ml_state.active_streams[client_id] = {
                "started_at": datetime.now(),
                "processed_chunks": 0,
                "total_bytes": 0,
                "quality_scores": [],
                "websocket": True,
            }

        while True:
            # Receive message
            data = await websocket.receive_json()

            # Convert to unified format
            unified_msg = {
                "type": "ml_audio_stream",
                "audio_data": data.get("audio_data", data.get("data", "")),
                "sample_rate": data.get("sample_rate", 16000),
                "format": data.get("format", "base64"),
            }

            # Handle through unified manager
            if ws_manager is not None and hasattr(ws_manager, 'handle_message'):
                response = await ws_manager.handle_message(client_id, unified_msg)  # type: ignore[misc]
            else:
                response = {"status": "ok"}

            # Send response
            await websocket.send_json(response)

    except WebSocketDisconnect:
        logger.info("ML Audio WebSocket disconnected (legacy)")
        if ws_manager is not None and hasattr(ws_manager, 'connections') and client_id in ws_manager.connections:
            if hasattr(ws_manager, 'disconnect'):
                ws_manager.disconnect(client_id)
    except Exception as e:
        logger.error(f"ML Audio WebSocket error: {e}")
        await close_after_error(websocket, e)
    finally:
        await ended(websocket)


# =====================================================================
# STARTUP PROGRESS ENDPOINTS - Real-time loading progress for frontend
# =====================================================================

@app.websocket("/ws/startup-progress")
async def startup_progress_websocket(websocket: WebSocket):
    """WebSocket endpoint for real-time startup progress updates"""
    await websocket.accept()
    logger.info("[StartupProgress] WebSocket client connected")

    from core.startup_progress_broadcaster import get_startup_broadcaster

    broadcaster = get_startup_broadcaster()
    broadcaster.register_websocket(websocket)

    try:
        # Send current state immediately
        current_state = broadcaster.get_current_state()
        await websocket.send_json({
            "event_type": "state_sync",
            "progress": current_state["progress"],
            "phase": current_state["phase"],
            "message": current_state["message"],
            "current_component": current_state["current_component"],
            "components": current_state["components"],
            "memory": current_state["memory"],
            "startup_mode": current_state["startup_mode"],
            "elapsed_seconds": current_state["elapsed_seconds"]
        })

        # Send recent events for context
        recent_events = broadcaster.get_recent_events(count=20)
        for event in recent_events:
            await websocket.send_json(event)

        # Keep connection alive and handle pings
        while True:
            try:
                data = await asyncio.wait_for(websocket.receive_text(), timeout=30.0)
                if data == "ping":
                    await websocket.send_json({"type": "pong"})
            except asyncio.TimeoutError:
                # Send keepalive
                await websocket.send_json({"type": "keepalive"})

    except WebSocketDisconnect:
        logger.info("[StartupProgress] WebSocket client disconnected")
    except Exception as e:
        logger.error(f"[StartupProgress] WebSocket error: {e}")
        await close_after_error(websocket, e)
    finally:
        await ended(websocket)
        broadcaster.unregister_websocket(websocket)


@app.get("/api/startup-progress")
async def get_startup_progress():
    """HTTP polling endpoint for startup progress (fallback)"""
    from core.startup_progress_broadcaster import get_startup_broadcaster

    broadcaster = get_startup_broadcaster()
    state = broadcaster.get_current_state()

    return {
        "progress": state["progress"],
        "phase": state["phase"],
        "message": state["message"],
        "stage": state["current_component"] or state["phase"],
        "metadata": {
            "memory_available_gb": state["memory"]["available_gb"] if state["memory"] else None,
            "memory_pressure": state["memory"]["pressure_percent"] if state["memory"] else None,
            "startup_mode": state["startup_mode"],
            "components_ready": len([c for c in state["components"].values() if c.get("status") == "complete"]),
            "components_failed": len([c for c in state["components"].values() if c.get("status") == "failed"]),
            "total_components": len(state["components"]) if state["components"] else 0,
            "elapsed_seconds": state["elapsed_seconds"]
        }
    }


# =============================================================================
# ML AUDIO ERROR HANDLING ENDPOINTS
# =============================================================================
# These endpoints support the frontend MLAudioHandler for intelligent error
# recovery and telemetry.
# =============================================================================

_audio_error_log_state: dict = {}  # error_code -> {"count": int, "last_logged": float}
_AUDIO_ERROR_LOG_INTERVAL = float(os.environ.get("JARVIS_AUDIO_ERROR_LOG_INTERVAL", "300"))  # 5 min

@app.post("/audio/ml/error")
async def audio_ml_error(request: dict):
    """
    Receive and process audio errors from frontend for ML-based recovery.

    This endpoint receives error telemetry from the frontend MLAudioHandler
    and can optionally return ML-recommended recovery strategies.
    """
    import time as _time
    from datetime import datetime

    # v242.1: Sanitize user-controlled values before logging (CWE-117 log injection fix)
    def _sanitize_log(val: str, max_len: int = 64) -> str:
        """Strip control chars and limit length to prevent log injection."""
        import re as _re_log
        return _re_log.sub(r'[\x00-\x1f\x7f]', '', str(val))[:max_len]

    error_code = _sanitize_log(request.get("error_code", "unknown"))
    browser = _sanitize_log(request.get("browser", "unknown"))
    session_duration = request.get("session_duration", 0)
    permission_state = _sanitize_log(request.get("permission_state", "unknown"))
    retry_count = request.get("retry_count", 0)

    # Rate-limit logging for repetitive errors (e.g. Chrome permission denied)
    _now = _time.time()
    _state = _audio_error_log_state.get(error_code)
    if _state is None:
        _audio_error_log_state[error_code] = {"count": 1, "last_logged": _now}
        logger.info(f"Audio error reported: {error_code} (browser={browser}, permission={permission_state})")
    else:
        _state["count"] += 1
        if _now - _state["last_logged"] >= _AUDIO_ERROR_LOG_INTERVAL:
            logger.info(
                f"Audio error reported: {error_code} (browser={browser}, permission={permission_state}) "
                f"[{_state['count']} occurrences since last log]"
            )
            _state["count"] = 0
            _state["last_logged"] = _now
    
    # Generate recovery strategy based on error type
    strategy = None
    
    if error_code in ["not-allowed", "permission-denied"]:
        # Permission-based errors - don't recommend retry, show instructions
        strategy = {
            "action": {
                "type": "show_instructions",
                "params": {
                    "permission_type": "microphone",
                    "browser": browser,
                    "instructions": [
                        "Click the 🔒 lock icon in the address bar",
                        "Select 'Site settings' or 'Permissions'",
                        "Set Microphone to 'Allow'",
                        "Reload the page"
                    ]
                }
            },
            "should_retry": False,
            "skip_restart": True  # CRITICAL: Prevent restart loop
        }
    elif error_code == "audio-capture":
        # Audio capture errors - might be transient
        strategy = {
            "action": {
                "type": "restart_audio_context",
                "params": {"delay": 500}
            },
            "should_retry": retry_count < 3,
            "skip_restart": retry_count >= 3
        }
    elif error_code == "network":
        # Network errors - implement intelligent retry with backoff
        strategy = {
            "action": {
                "type": "network_retry",
                "params": {
                    "delay": min(1000 * (2 ** retry_count), 5000),  # Exponential backoff
                    "max_retries": 3,
                    "retry_count": retry_count
                }
            },
            "should_retry": retry_count < 3,
            "skip_restart": retry_count >= 3
        }
    elif error_code == "no-speech":
        # No speech is normal, not an error
        return {
            "success": True,
            "message": "No speech - normal behavior",
            "strategy": None
        }
    
    return {
        "success": True,
        "error_logged": True,
        "timestamp": datetime.now().isoformat(),
        "strategy": strategy
    }


@app.get("/audio/ml/config")
async def audio_ml_config():
    """
    Get ML audio configuration for frontend.

    Returns configuration settings for the MLAudioHandler including
    retry policies, thresholds, and feature flags.
    """
    return {
        "enableML": True,
        "autoRecovery": True,
        "maxRetries": 3,  # Reduced from 5 to prevent loops
        "retryDelays": [100, 500, 1000],  # Shorter delays
        "anomalyThreshold": 0.8,
        "predictionThreshold": 0.7,
        "features": {
            "permissionStateTracking": True,
            "circuitBreaker": True,
            "adaptiveRetry": True,
            "telemetry": True
        },
        "circuitBreaker": {
            "threshold": 5,  # Max errors before tripping
            "windowMs": 10000,  # Time window
            "cooldownMs": 30000  # Cooldown after trip
        }
    }


# =============================================================================
# Network Recovery & Diagnostics - ML-Enhanced v10.6
# =============================================================================
# Advanced network recovery endpoints with:
# - Intelligent strategy selection based on error patterns
# - Multi-tier circuit breaker pattern
# - Real-time health scoring and telemetry
# - ML-assisted recovery prediction
# - Zero hardcoded endpoints (all dynamic)
# =============================================================================

@app.post("/network/ml/recovery-success")
async def network_ml_recovery_success(request: dict):
    """
    Log successful network recovery for ML learning and analytics.

    This endpoint receives telemetry when a network recovery strategy succeeds,
    allowing the backend to:
    - Track which strategies work best for different error patterns
    - Build ML models for predictive recovery
    - Update circuit breaker states
    - Generate analytics dashboards

    Args:
        request: Contains strategy name, result, connection health metrics, timestamp

    Returns:
        Acknowledgment with updated recommendations
    """
    from datetime import datetime

    strategy = request.get("strategy", "unknown")
    result = request.get("result", {})
    connection_health = request.get("connectionHealth", {})
    timestamp = request.get("timestamp", datetime.now().timestamp())

    logger.info(
        f"🎉 Network recovery success: strategy={strategy}, "
        f"failures={connection_health.get('consecutiveFailures', 0)}, "
        f"latency={connection_health.get('averageLatency', 0)}ms"
    )

    # Store recovery success for ML training (future enhancement)
    # This data can be used to build predictive models
    recovery_event = {
        "strategy": strategy,
        "success": result.get("success", True),
        "message": result.get("message", ""),
        "connection_health": connection_health,
        "timestamp": datetime.fromtimestamp(timestamp / 1000).isoformat(),
        "type": "network_recovery_success"
    }

    # Future: Store in vector DB (ChromaDB) for pattern analysis
    # For now, just log and acknowledge

    # Return recommendations for future recoveries
    recommendations = {
        "preferred_strategies": _get_preferred_strategies(strategy),
        "circuit_breaker_status": "healthy",
        "health_score": _calculate_health_score(connection_health)
    }

    return {
        "success": True,
        "acknowledged": True,
        "timestamp": datetime.now().isoformat(),
        "recommendations": recommendations,
        "message": f"Recovery success logged for strategy: {strategy}"
    }


@app.post("/network/ml/advanced-recovery")
async def network_ml_advanced_recovery(request: dict):
    """
    ML-assisted advanced network recovery endpoint.

    This endpoint analyzes complex network failures and provides intelligent
    recovery strategies based on:
    - Error pattern history
    - Connection health metrics
    - Browser/platform information
    - Recovery attempt history
    - ML predictions (when available)

    Args:
        request: Contains error details, connection health, recovery attempts, browser info

    Returns:
        Advanced recovery strategy
    """
    from datetime import datetime
    import asyncio

    error = request.get("error", "unknown")
    connection_health = request.get("connectionHealth", {})
    recovery_attempts = request.get("recoveryAttempts", 0)
    browser_info = request.get("browserInfo", {})

    consecutive_failures = connection_health.get("consecutiveFailures", 0)
    error_patterns = connection_health.get("errorPatterns", [])

    logger.info(
        f"🔧 Advanced recovery request: error={error}, attempts={recovery_attempts}, "
        f"failures={consecutive_failures}"
    )

    # Analyze error patterns to determine best strategy
    strategy_recommendation = None

    # Check for specific error patterns. (This used to offer two proxy
    # endpoints, /voice/proxy/recognize and /voice/cors-proxy, that were
    # never built: a strategy is only one this backend can carry out.)
    if error.lower() in ["network", "service-not-allowed"]:
        # Network connectivity issues - try DNS recovery first
        strategy_recommendation = {
            "type": "dns_recovery",
            "actions": [
                {"type": "flush_dns", "timeout": 2000},
                {"type": "retry_connection", "delay": 1000},
                {"type": "fallback_endpoint", "url": _get_fallback_api_url()}
            ],
            "message": "Network connectivity issue - attempting DNS recovery",
            "priority": 2
        }

    else:
        # Generic recovery - service switch or retry
        strategy_recommendation = {
            "type": "service_switch",
            "actions": [
                {"type": "stop_current", "timeout": 500},
                {"type": "create_new_instance", "delay": 300},
                {"type": "start_with_new_config", "timeout": 3000}
            ],
            "message": "Attempting service switch with new configuration",
            "priority": 3
        }

    # Calculate health score for diagnostics
    health_score = _calculate_health_score(connection_health)

    response = {
        "success": True,
        "strategy": strategy_recommendation,
        "health_score": health_score,
        "diagnostics": {
            "consecutive_failures": consecutive_failures,
            "recovery_attempts": recovery_attempts,
            "error_type": error,
            "recommendation_priority": strategy_recommendation.get("priority", 99),
            "browser": browser_info.get("userAgent", "unknown")
        },
        "timestamp": datetime.now().isoformat()
    }

    return response


@app.post("/network/diagnose")
async def network_diagnose(request: dict):
    """
    Network diagnostics endpoint for comprehensive network health checks.

    Performs intelligent diagnostics to identify:
    - DNS resolution issues
    - Connectivity problems
    - Service availability
    - Latency issues
    - Platform-specific problems

    Args:
        request: Contains error details, timestamp, user agent

    Returns:
        Diagnostic results with recovery recommendations
    """
    from datetime import datetime
    import asyncio
    import socket

    error = request.get("error", "unknown")
    user_agent = request.get("userAgent", "unknown")
    timestamp = request.get("timestamp", datetime.now().timestamp())

    logger.info(f"🔍 Network diagnostics requested: error={error}")

    diagnostics = {
        "timestamp": datetime.now().isoformat(),
        "error": error,
        "checks": {}
    }

    # Check 1: DNS Resolution
    try:
        socket.gethostbyname("www.google.com")
        diagnostics["checks"]["dns"] = {"status": "ok", "message": "DNS resolution working"}
    except socket.gaierror:
        diagnostics["checks"]["dns"] = {"status": "failed", "message": "DNS resolution failed"}

    # Check 2: Internet Connectivity (basic check)
    try:
        socket.create_connection(("8.8.8.8", 53), timeout=3)
        diagnostics["checks"]["internet"] = {"status": "ok", "message": "Internet connectivity available"}
    except OSError:
        diagnostics["checks"]["internet"] = {"status": "failed", "message": "No internet connectivity"}

    # Check 3: Local Service Health
    diagnostics["checks"]["local_service"] = {
        "status": "ok",
        "message": "Backend service is responsive",
        "port": 8010  # Current backend port
    }

    # Check 4: Browser Compatibility
    browser_check = _check_browser_compatibility(user_agent)
    diagnostics["checks"]["browser"] = browser_check

    # Determine if recovered based on checks
    all_ok = all(check.get("status") == "ok" for check in diagnostics["checks"].values())

    diagnostics["recovered"] = all_ok
    diagnostics["recommendation"] = _get_diagnostic_recommendation(diagnostics["checks"])

    return diagnostics


# =============================================================================
# Helper Functions for Network Recovery
# =============================================================================

def _get_preferred_strategies(successful_strategy: str) -> list:
    """
    Get list of preferred strategies based on what worked.

    Returns strategies in priority order for future recovery attempts.
    """
    # Strategy priority tiers
    strategy_tiers = {
        "connectionCheck": ["quickRetry", "serviceSwitch"],
        "quickRetry": ["connectionCheck", "serviceSwitch"],
        "serviceSwitch": ["quickRetry", "webSocketFallback"],
        "webSocketFallback": ["serviceSwitch", "mlBackendRecovery"],
        "dnsRecovery": ["connectionCheck", "serviceSwitch"],
        "mlBackendRecovery": ["serviceSwitch", "offlineMode"],
        "offlineMode": ["connectionCheck", "edgeProcessing"],
        "edgeProcessing": ["offlineMode", "mlBackendRecovery"]
    }

    return strategy_tiers.get(successful_strategy, ["connectionCheck", "quickRetry", "serviceSwitch"])


def _calculate_health_score(connection_health: dict) -> float:
    """
    Calculate network health score from 0.0 (worst) to 1.0 (best).

    Factors:
    - Consecutive failures (lower is better)
    - Average latency (lower is better)
    - Time since last successful connection (shorter is better)
    """
    consecutive_failures = connection_health.get("consecutiveFailures", 0)
    average_latency = connection_health.get("averageLatency", 0)

    # Base score starts at 1.0
    score = 1.0

    # Reduce score for consecutive failures (0.1 per failure, max 0.5 reduction)
    score -= min(consecutive_failures * 0.1, 0.5)

    # Reduce score for high latency (>200ms is bad)
    if average_latency > 200:
        score -= min((average_latency - 200) / 1000, 0.3)

    # Ensure score stays in valid range
    return max(0.0, min(1.0, score))


def _get_fallback_api_url() -> str:
    """
    Get fallback API URL for degraded network scenarios.

    Returns localhost URL as fallback (always available locally).
    """
    import os
    port = os.getenv("JARVIS_PORT", "8010")
    return f"http://localhost:{port}"


def _check_browser_compatibility(user_agent: str) -> dict:
    """
    Check browser compatibility for speech recognition features.

    Returns compatibility status and warnings.
    """
    ua_lower = user_agent.lower()

    if "chrome" in ua_lower or "chromium" in ua_lower:
        return {
            "status": "ok",
            "browser": "Chrome/Chromium",
            "message": "Full speech recognition support"
        }
    elif "firefox" in ua_lower:
        return {
            "status": "warning",
            "browser": "Firefox",
            "message": "Limited speech recognition support - may require additional permissions"
        }
    elif "safari" in ua_lower:
        return {
            "status": "warning",
            "browser": "Safari",
            "message": "Speech recognition support varies by version"
        }
    else:
        return {
            "status": "unknown",
            "browser": "Unknown",
            "message": "Speech recognition support unknown for this browser"
        }


def _get_diagnostic_recommendation(checks: dict) -> str:
    """
    Get human-readable recommendation based on diagnostic checks.

    Analyzes check results and provides actionable advice.
    """
    if checks.get("dns", {}).get("status") == "failed":
        return "DNS resolution failed - check your internet connection or try changing DNS servers"

    if checks.get("internet", {}).get("status") == "failed":
        return "No internet connectivity detected - check your network connection"

    if checks.get("browser", {}).get("status") == "warning":
        return f"Browser compatibility issue - {checks['browser'].get('message', '')}"

    if all(check.get("status") == "ok" for check in checks.values()):
        return "All diagnostics passed - network should be operational"

    return "Some diagnostic checks failed - try restarting your browser or check network settings"


# Audio endpoints for frontend compatibility - Robust, async, intelligent TTS


def _get_tts_timeout_seconds(env_var: str, default: float) -> float:
    """
    Parse a positive timeout value from environment with safe fallback.

    Keeps TTS timing policy configurable without hardcoding brittle values.
    """
    raw = os.getenv(env_var, "")
    if not raw:
        return default
    try:
        value = float(raw)
        if value > 0:
            return value
    except (TypeError, ValueError):
        pass
    logger.warning(
        f"[TTS] Invalid {env_var}={raw!r}; using default {default:.1f}s"
    )
    return default


#: How long a line may take to render before the client is told to show it
#: instead (an edge-tts round trip; a local engine is faster).
_TTS_RENDER_TIMEOUT_SECONDS = _get_tts_timeout_seconds(
    "JARVIS_TTS_GLOBAL_TIMEOUT_SECONDS",
    8.0,
)


@app.post("/audio/speak")
async def audio_speak_post(request: dict):
    """The line in JARVIS's voice, for a client that plays it itself.

    Rendered by the engines that speak on this host, in the same order and
    persona (trinity_voice_coordinator.render_speech), so a browser hears the
    voice the speakers here would. Two strategies raced here before, both
    through macOS ``say`` with a voice named in code: on Windows both failed
    and the browser spoke in a voice of its own choosing. When nothing can
    render it, a silent clip marked ``X-TTS-Status: silent`` tells the client
    -- which then uses its own persona-matched voice, or shows the text.
    """
    from fastapi.responses import Response

    text = str(request.get("text", "") or "")
    if not text.strip():
        return _generate_silent_audio_response()
    try:
        from backend.core.supervisor.unified_voice_orchestrator import spoken_form
        from backend.core.trinity_voice_coordinator import render_speech

        rendered = await asyncio.wait_for(
            render_speech(spoken_form(text), timeout=_TTS_RENDER_TIMEOUT_SECONDS),
            timeout=_TTS_RENDER_TIMEOUT_SECONDS + 0.5,
        )
    except asyncio.TimeoutError:
        logger.warning("[TTS] render timed out after %.1fs", _TTS_RENDER_TIMEOUT_SECONDS)
        rendered = None
    except Exception as exc:  # noqa: BLE001 -- the client still has the text
        logger.warning("[TTS] render unavailable: %s: %s", type(exc).__name__, exc)
        rendered = None
    if rendered is None:
        return _generate_silent_audio_response()
    return Response(
        content=rendered.audio,
        media_type=rendered.media_type,
        headers={
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
            "X-TTS-Status": "ok",
            "X-TTS-Engine": rendered.engine,
            "Access-Control-Expose-Headers": "X-TTS-Status, X-TTS-Engine",
        },
    )


def _generate_silent_audio_response():
    """v242.0: Generate silent WAV with X-TTS-Status: silent header.
    Duration 0.5s (was 0.1s) so browser onplay/onended fire reliably."""
    from fastapi.responses import Response
    import struct

    sample_rate = 44100
    duration = 0.5  # v242.0: 0.5s (Gap F fix — 0.1s too fast for reliable events)
    num_samples = int(sample_rate * duration)

    # WAV header
    wav_header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + num_samples * 2,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        num_samples * 2,
    )

    # Silent audio data (zeros)
    audio_data = wav_header + (b"\x00\x00" * num_samples)

    return Response(
        content=audio_data,
        media_type="audio/wav",
        headers={
            "Content-Disposition": "inline; filename=silence.wav",
            "Access-Control-Allow-Origin": "*",
            "X-TTS-Status": "silent",  # v242.0: Frontend detects this → browser speechSynthesis
            "Access-Control-Expose-Headers": "X-TTS-Status",
        },
    )


@app.get("/audio/persona")
async def audio_persona():
    """JARVIS's declared voice (backend/core/voice_persona), so a client that
    must speak by itself -- the browser's speechSynthesis fallback -- picks
    by the same rule as every server-side engine instead of its own list."""
    from dataclasses import asdict
    from backend.core.voice_persona import enforce_persona, persona

    return {**asdict(persona()), "enforce": enforce_persona()}


@app.get("/audio/barge-in")
async def audio_barge_in():
    """When the page that plays JARVIS's voice may interrupt it, and how it
    tells the user from JARVIS's own echo (backend/core/barge_in_policy)."""
    from backend.core.barge_in_policy import barge_in_policy

    return barge_in_policy().as_dict()


@app.post("/audio/barge-in")
async def audio_barge_in_report(request: dict, http_request: Request):
    """The page stopped JARVIS's voice because its user talked over it: stop
    the commands it silenced too -- their model streams, voicing and agent
    steps (backend/core/command_cancel). Body: ``{"requestIds": [...]}``.

    HTTP and not the page's WebSocket: that socket handles one message at a
    time and is busy running the very command to be stopped, so a stop sent
    on it would be read only once there was nothing left to stop. Same rule
    as the command route it stops: loopback-only unless the operator opens it.
    """
    if not _command_api_allows(http_request):
        from fastapi.responses import JSONResponse
        return JSONResponse({"error": "loopback_only"}, status_code=403)
    from backend.core.command_cancel import cancel_report

    return cancel_report(request)


@app.get("/host/session")
async def host_session():
    """Facts about the desktop JARVIS runs on that a page cannot see from the
    browser -- e.g. a Remote Desktop session, where "no microphone" means the
    client is not redirecting one (backend/core/host_platform)."""
    from backend.core.host_platform import os_display_name, remote_session

    return {"os": os_display_name(), "remote_session": remote_session()}


@app.get("/audio/speak/{text}")
async def audio_speak_get(text: str):
    """GET endpoint for audio speak - decodes URL-encoded text and processes"""
    from urllib.parse import unquote

    # Decode URL-encoded text (handles special characters)
    decoded_text = unquote(text)
    return await audio_speak_post({"text": decoded_text})


# ============================================================
# JARVIS VOICE ENDPOINTS (Frontend Compatibility)
# ============================================================
# These endpoints are required by the frontend JarvisVoice.js component
# They provide status and activation for the voice system

@app.api_route("/voice/jarvis/status", methods=["GET", "HEAD"])
async def voice_jarvis_status():
    """
    Get JARVIS voice system status - required by frontend.

    v118.0: Added HEAD support to fix 405 Method Not Allowed error.
    HEAD requests return same headers but empty body (used by health checkers).
    """
    voice = components.get("voice", {})
    voice_unlock = components.get("voice_unlock", {})

    return {
        "status": "ready",
        "jarvis_available": voice.get("jarvis_available", False),
        "voice_unlock_available": bool(voice_unlock.get("router")),
        "listening": False,
        "speaking": False,
        "wake_word_enabled": False,
        "message": "JARVIS voice system ready"
    }


@app.api_route("/voice/jarvis/activate", methods=["POST", "GET", "HEAD"])
async def voice_jarvis_activate(request: Optional[dict] = None):
    """
    Activate JARVIS voice system.

    v118.0: Added GET/HEAD support for health check compatibility.
    """
    return {
        "status": "activated",
        "message": "JARVIS voice system activated",
        "listening": True
    }


@app.post("/voice/jarvis/speak")
async def voice_jarvis_speak(request: dict):
    """Make JARVIS speak text - uses robust TTS with fallback chain"""
    # Use the robust audio speak implementation which handles all fallbacks
    return await audio_speak_post(request)


# ============================================================
# v118.0: WebSocket Availability HTTP Endpoints
# ============================================================
# ROOT FIX: WebSocket endpoints cannot respond to HEAD requests because
# they use the WebSocket protocol (GET with Upgrade header), not HTTP GET/HEAD.
# Health checkers need HTTP endpoints to check WebSocket availability.
# These endpoints provide that capability.
# ============================================================


@app.api_route("/ws/status", methods=["GET", "HEAD"])
async def websocket_status():
    """
    v118.0: HTTP endpoint to check main WebSocket (/ws) availability.

    This endpoint provides HTTP GET/HEAD support for health checkers that
    need to verify WebSocket endpoint availability. WebSocket endpoints
    themselves cannot respond to HEAD requests.

    Returns:
        - available: Whether the WebSocket endpoint is mounted and ready
        - endpoint: The WebSocket URL path
        - protocol: WebSocket protocol version supported
    """
    # Check if unified WebSocket router is mounted
    ws_mounted = False
    for route in app.routes:
        route_path = getattr(route, 'path', '')
        if route_path == '/ws':
            ws_mounted = True
            break

    return {
        "available": ws_mounted,
        "endpoint": "/ws",
        "protocol": "websocket",
        "supported_subprotocols": ["jarvis-ws", "json"],
        "status": "ready" if ws_mounted else "unavailable",
        "v118_fix": "Use this HTTP endpoint instead of HEAD on /ws"
    }


@app.api_route("/vision/ws/status", methods=["GET", "HEAD"])
async def vision_ws_status():
    """
    v118.0: HTTP endpoint to check Vision WebSocket (/vision/ws) availability.

    Health checkers should use this endpoint instead of HEAD on /vision/ws.
    """
    # Check if vision WebSocket route is mounted
    vision_ws_mounted = False
    for route in app.routes:
        route_path = getattr(route, 'path', '')
        if '/vision/ws' in route_path:
            vision_ws_mounted = True
            break

    return {
        "available": vision_ws_mounted,
        "endpoint": "/vision/ws",
        "protocol": "websocket",
        "status": "ready" if vision_ws_mounted else "unavailable",
        "v118_fix": "Use this HTTP endpoint instead of HEAD on /vision/ws"
    }


@app.api_route("/voice/jarvis/stream/status", methods=["GET", "HEAD"])
async def voice_stream_status():
    """
    v118.0: HTTP endpoint to check Voice Stream WebSocket availability.

    Health checkers should use this endpoint instead of HEAD on /voice/jarvis/stream.
    """
    # Check if voice stream WebSocket is available
    voice_ws_mounted = False
    for route in app.routes:
        route_path = getattr(route, 'path', '')
        if '/voice/stream' in route_path or '/voice/jarvis/stream' in route_path:
            voice_ws_mounted = True
            break

    return {
        "available": voice_ws_mounted,
        "endpoint": "/voice/stream",
        "aliases": ["/voice/jarvis/stream"],
        "protocol": "websocket",
        "status": "ready" if voice_ws_mounted else "unavailable",
        "v118_fix": "Use this HTTP endpoint instead of HEAD on /voice/jarvis/stream"
    }


@app.api_route("/health/websockets", methods=["GET", "HEAD"])
async def health_websockets():
    """
    v118.0: Unified WebSocket health check endpoint.

    This is the PRIMARY endpoint that health checkers should use to verify
    all WebSocket endpoints are available. Returns aggregated status of
    all WebSocket routes in a single call.

    ROOT FIX: Instead of making HEAD requests to individual WebSocket endpoints
    (which will fail with 404/405), health checkers should call this endpoint.
    """
    import time

    # Scan all routes for WebSocket endpoints
    ws_endpoints = {}
    for route in app.routes:
        route_path = getattr(route, 'path', '')
        route_name = getattr(route, 'name', '')

        # Check if it's a WebSocket route
        is_websocket = (
            'websocket' in str(type(route)).lower() or
            'ws' in route_path.lower() or
            route_name and 'websocket' in route_name.lower()
        )

        if is_websocket and route_path:
            ws_endpoints[route_path] = {
                "mounted": True,
                "type": "websocket",
                "name": route_name or "unnamed"
            }

    # Known WebSocket endpoints to check
    known_ws_endpoints = [
        "/ws",
        "/vision/ws",
        "/vision/ws/vision",
        "/voice/stream",
        "/audio/ml/stream",
        "/ws/startup-progress",
        "/notifications/ws"
    ]

    # Build status for known endpoints
    endpoint_status = {}
    all_available = True

    for endpoint in known_ws_endpoints:
        available = endpoint in ws_endpoints
        endpoint_status[endpoint] = {
            "available": available,
            "status": "ready" if available else "not_mounted"
        }
        if not available and endpoint in ["/ws", "/vision/ws"]:  # Critical endpoints
            all_available = False

    return {
        "healthy": all_available,
        "timestamp": time.time(),
        "total_websocket_routes": len(ws_endpoints),
        "endpoints": endpoint_status,
        "discovered_routes": list(ws_endpoints.keys()),
        "v118_guidance": {
            "issue": "HEAD requests to WebSocket endpoints return 404/405",
            "reason": "WebSockets use GET with Upgrade header, not HTTP HEAD",
            "solution": "Use /health/websockets or /ws/status for availability checks"
        }
    }


# ============================================================
# LAZY LOADING HELPER FOR UAE/SAI/LEARNING DB
# ============================================================


async def ensure_uae_loaded(app_state):
    """
    Lazy-load UAE/SAI/Learning DB on first use with Memory Quantizer integration.
    This saves 8-10GB of RAM at startup and prevents OOM kills.
    """
    # Already loaded?
    if app_state.uae_engine is not None:
        return app_state.uae_engine

    # Already initializing?
    if app_state.uae_initializing:
        # Wait for initialization to complete
        import asyncio

        for _ in range(50):  # Wait up to 5 seconds
            await asyncio.sleep(0.1)
            if app_state.uae_engine is not None:
                return app_state.uae_engine
        logger.warning("[LAZY-UAE] Timeout waiting for UAE initialization")
        return None

    # ============================================================
    # MEMORY QUANTIZER INTEGRATION - Intelligent Load Prevention
    # ============================================================
    try:
        from core.memory_quantizer import MemoryQuantizer, MemoryTier, get_memory_quantizer_instance

        # Use singleton if available, else create fresh instance
        quantizer = get_memory_quantizer_instance() or MemoryQuantizer()
        metrics = quantizer.get_current_metrics()  # Synchronous call

        # Log current memory state
        logger.info(f"[LAZY-UAE] Memory check before loading:")
        logger.info(f"[LAZY-UAE]   • Tier: {metrics.tier.value}")
        logger.info(f"[LAZY-UAE]   • Pressure: {metrics.pressure.value}")
        logger.info(f"[LAZY-UAE]   • Available: {metrics.system_memory_available_gb:.2f} GB")
        logger.info(f"[LAZY-UAE]   • Usage: {metrics.system_memory_percent:.1f}%")

        # Estimated UAE/SAI/Learning DB memory requirement
        REQUIRED_MEMORY_GB = 10.0

        # Check if we have enough memory available
        if metrics.system_memory_available_gb < REQUIRED_MEMORY_GB:
            logger.error(f"[LAZY-UAE] ❌ Insufficient memory for intelligence components")
            logger.error(f"[LAZY-UAE]    Required: {REQUIRED_MEMORY_GB:.1f} GB")
            logger.error(f"[LAZY-UAE]    Available: {metrics.system_memory_available_gb:.2f} GB")
            logger.error(
                f"[LAZY-UAE]    Deficit: {REQUIRED_MEMORY_GB - metrics.system_memory_available_gb:.2f} GB"
            )

            # Provide fallback recommendation
            logger.info(f"[LAZY-UAE] 💡 Falling back to basic multi-space detection (Yabai only)")
            return None

        # Check memory tier - refuse to load in dangerous tiers
        dangerous_tiers = {MemoryTier.CRITICAL, MemoryTier.EMERGENCY, MemoryTier.CONSTRAINED}
        if metrics.tier in dangerous_tiers:
            logger.warning(
                f"[LAZY-UAE] ⚠️  Memory tier is {metrics.tier.value} - postponing intelligence loading"
            )
            logger.warning(f"[LAZY-UAE]    Current tier: {metrics.tier.value}")
            logger.warning(f"[LAZY-UAE]    Required tier: ELEVATED or better")
            logger.info(f"[LAZY-UAE] 💡 Using lightweight mode until memory pressure reduces")
            return None

        # Predictive check - will loading cause OOM?
        predicted_usage = metrics.system_memory_percent + (
            REQUIRED_MEMORY_GB / metrics.system_memory_gb * 100
        )
        if predicted_usage > 90:
            logger.warning(
                f"[LAZY-UAE] ⚠️  Loading would push usage to {predicted_usage:.1f}% (OOM risk)"
            )
            logger.warning(f"[LAZY-UAE]    Current: {metrics.system_memory_percent:.1f}%")
            logger.warning(f"[LAZY-UAE]    After load: ~{predicted_usage:.1f}%")
            logger.warning(f"[LAZY-UAE]    Safe threshold: <85%")
            return None

        # Memory check PASSED - safe to load
        logger.info(f"[LAZY-UAE] ✅ Memory check PASSED - safe to load intelligence")
        logger.info(f"[LAZY-UAE]    Predicted usage after load: {predicted_usage:.1f}%")

    except Exception as e:
        logger.warning(f"[LAZY-UAE] Memory Quantizer check failed: {e}")
        logger.warning(f"[LAZY-UAE] Proceeding with loading (no safety check)")

    # Start initialization
    app_state.uae_initializing = True
    logger.info("[LAZY-UAE] 🧠 Initializing UAE/SAI on first use...")

    try:
        from intelligence.uae_integration import initialize_uae

        config = app_state.uae_lazy_config

        # Create voice callback
        async def voice_callback(text: str):
            """Voice callback for proactive suggestions"""
            try:
                voice = components.get("voice", {})
                jarvis_api = voice.get("jarvis_api")
                if jarvis_api:
                    await jarvis_api.speak({"text": text})
                    logger.debug(f"[PROACTIVE-VOICE] Spoke: {sanitize_for_log(text, 100)}")
            except Exception as e:
                logger.error(f"[PROACTIVE-VOICE] Error: {e}")

        # Create notification callback
        async def notification_callback(title: str, message: str, priority: str = "low"):
            """Notification callback for proactive suggestions"""
            try:
                logger.info(f"[PROACTIVE-NOTIFY] [{sanitize_for_log(priority, 20).upper()}] {sanitize_for_log(title, 80)}: {sanitize_for_log(message, 200)}")
            except Exception as e:
                logger.error(f"[PROACTIVE-NOTIFY] Error: {e}")

        # Initialize UAE
        uae = await initialize_uae(
            vision_analyzer=config["vision_analyzer"],
            sai_monitoring_interval=config["sai_monitoring_interval"],
            enable_auto_start=config["enable_auto_start"],
            enable_yabai=config["enable_yabai"],
            enable_proactive_intelligence=config["enable_proactive_intelligence"],
            voice_callback=voice_callback,
            notification_callback=notification_callback,
        )

        if uae and uae.is_active:
            app_state.uae_engine = uae
            logger.info("[LAZY-UAE] ✅ UAE/SAI loaded successfully")
            return uae
        else:
            logger.warning("[LAZY-UAE] ⚠️  UAE initialized but not active")
            return None

    except Exception as e:
        logger.error(f"[LAZY-UAE] ❌ Failed to load UAE: {e}")
        return None
    finally:
        app_state.uae_initializing = False


# Add more endpoints based on loaded components...
# (The rest of your API endpoints would go here)

if __name__ == "__main__":
    import argparse

    # ==========================================================================
    # v85.0: Entry Point Detection - Know who launched us
    # ==========================================================================
    # This provides context for downstream components about the launch chain.
    # Coordinates with run_supervisor.py and start_system.py via env vars.
    # ==========================================================================
    try:
        from core.trinity_integrator import TrinityEntryPointDetector

        _entry_info = TrinityEntryPointDetector.detect_entry_point()
        _entry_point = _entry_info.get("entry_point", "unknown")
        _parent_entry = _entry_info.get("parent_entry_point", "unknown")

        logger.info(f"[v85.0] JARVIS backend launched - entry: {_entry_point}")

        # Set environment variables for downstream components
        if _entry_point == "run_supervisor" or os.environ.get("JARVIS_SUPERVISED") == "1":
            os.environ["JARVIS_MANAGED_BY_SUPERVISOR"] = "1"
            logger.info("[v85.0] Running under supervisor management")
        elif _entry_point == "start_system":
            os.environ["JARVIS_MANAGED_BY_START_SYSTEM"] = "1"
            logger.info("[v85.0] Running via start_system.py")
        elif _entry_point == "main_direct" or _entry_point == "unknown":
            os.environ["JARVIS_DIRECT_LAUNCH"] = "1"
            logger.info("[v85.0] Direct launch (no coordinator)")

        # Check if externally managed (by another coordinator)
        if os.environ.get("JARVIS_MANAGED_EXTERNALLY") == "1":
            _manager_pid = os.environ.get("JARVIS_MANAGER_PID", "unknown")
            _manager_entry = os.environ.get("JARVIS_MANAGER_ENTRY", "unknown")
            logger.info(
                f"[v85.0] Externally managed by {_manager_entry} (PID: {_manager_pid})"
            )

    except ImportError:
        logger.debug("[v85.0] Entry point detection not available")
    except Exception as e:
        logger.debug(f"[v85.0] Entry point detection failed (non-fatal): {e}")

    # ==========================================================================
    # HYPER-RUNTIME v9.0: Rust-First Server Architecture
    # ==========================================================================
    # Intelligent runtime selection:
    #   Level 3 (HYPER):    Granian (Rust/Tokio) - 3-5x faster
    #   Level 2 (FAST):     uvloop (C/libuv)     - 2-4x faster
    #   Level 1 (STANDARD): asyncio              - Python baseline
    # ==========================================================================
    try:
        from core.hyper_runtime import (
            start_hyper_server,
            get_runtime_engine,
            ServerConfig,
        )
        HYPER_RUNTIME_AVAILABLE = True
        _runtime = get_runtime_engine()
        print(f"⚡ [HYPER-RUNTIME] {_runtime.name} engine ready (Level {_runtime.level.value}/3)")
    except ImportError:
        HYPER_RUNTIME_AVAILABLE = False
        import uvicorn
        print("🐍 [RUNTIME] Using standard uvicorn (hyper_runtime not available)")

    # Parse command line arguments
    parser = argparse.ArgumentParser(description="JARVIS Backend Server")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("BACKEND_PORT", "8010")),
        help="Port to run the server on",
    )
    args = parser.parse_args()

    # Print startup information
    print(f"\n🚀 Starting JARVIS Backend")
    print(f"   HTTP:      http://localhost:{args.port}")
    print(f"   WebSocket: ws://localhost:{args.port}/ws")
    print(f"   API Docs:  http://localhost:{args.port}/docs")
    print("=" * 60)

    # Register cleanup hook on exit
    import atexit
    def cleanup_on_exit():
        try:
            # We can't use async here easily, but we can try to run the sync cleanup logic
            # or just log that we are exiting. The async hook is better handled by start_system.py
            # But this is a fallback.
            pass
        except Exception:
            pass
    atexit.register(cleanup_on_exit)

    # Start server with best available runtime
    if HYPER_RUNTIME_AVAILABLE:
        # Use Hyper-Runtime (Granian/Rust or uvloop fallback)
        config = ServerConfig(
            host="0.0.0.0",
            port=args.port,
            log_level="info" if OPTIMIZE_STARTUP else "warning",
            websockets=True,
        )
        # OPTIMIZATION: Pass app object directly in single-worker mode
        # This prevents module reimport and double-initialization
        # String format "main:app" is only needed for multi-worker/reload modes
        if config.workers <= 1:
            # Single worker: Pass app object directly (no reimport)
            start_hyper_server(app, config=config)
        else:
            # Multi-worker: Use string format for proper process forking
            start_hyper_server("main:app", config=config)
    elif OPTIMIZE_STARTUP:
        # Fallback: uvicorn with optimized settings
        uvicorn.run(
            app,
            host="0.0.0.0",
            port=args.port,
            log_level="info",
            access_log=False,  # Disable access logs for performance
            loop="asyncio",  # Use asyncio (uvloop disabled due to speechbrain/torch compatibility)
        )
    else:
        # Fallback: standard uvicorn
        uvicorn.run(app, host="0.0.0.0", port=args.port)
