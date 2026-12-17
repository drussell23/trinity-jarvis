"""
Prime Client v1.0
=================

Advanced client for communicating with JARVIS-Prime (the Mind component).
This is THE critical integration point that connects JARVIS to its local AI brain.

FEATURES:
    - Connection pooling via aiohttp for high performance
    - Circuit breaker integration for fault tolerance
    - Streaming support for real-time responses
    - Automatic fallback to Cloud Claude when Prime unavailable
    - Health monitoring and reconnection logic
    - Request queuing during temporary outages
    - Timeout protection at every level

USAGE:
    from backend.core.prime_client import get_prime_client, PrimeRequest

    client = await get_prime_client()

    # Simple request
    response = await client.generate(
        prompt="What is the capital of France?",
        system_prompt="You are a helpful assistant."
    )

    # Streaming request
    async for chunk in client.generate_stream(prompt="Tell me a story"):
        print(chunk, end="", flush=True)

    # With fallback handling
    result = await client.generate_with_fallback(
        prompt="Complex question here",
        fallback_to_cloud=True
    )
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import socket
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import (
    Any,
    AsyncGenerator,
    Callable,
    Dict,
    List,
    Optional,
    Set,
    TypeVar,
)
from contextlib import asynccontextmanager

from backend.core.async_safety import TimeoutConfig, LazyAsyncEvent, get_shutdown_event

# v276.0: Causal traceability — HTTP trace header propagation
try:
    from backend.core.trace_http import (
        merge_trace_headers as _merge_trace_headers,
        extract_trace_from_response as _extract_trace_from_response,
    )
    _TRACE_HTTP_AVAILABLE = True
except ImportError:
    _TRACE_HTTP_AVAILABLE = False
    _merge_trace_headers = None
    _extract_trace_from_response = None

logger = logging.getLogger(__name__)

T = TypeVar("T")


# =============================================================================
# CONFIGURATION
# =============================================================================

@asynccontextmanager
async def closing_stream(stream: Any) -> AsyncGenerator[Any, None]:
    """Use *stream* (an async generator) and close it on the way out, however
    the way out is taken -- the consumer stopping early, a cancellation, an
    error. (``contextlib.aclosing`` is Python 3.10+.)

    A generator that relays another one must close it itself: ``async for``
    does not, so when a consumer stopped reading (a user talking over the
    reply) every layer below was left suspended, and the innermost one -- the
    HTTP response -- held its connection until the garbage collector found
    it."""
    try:
        yield stream
    finally:
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            await aclose()


def _get_env_float(key: str, default: float) -> float:
    """Get float from environment with fallback."""
    try:
        return float(os.getenv(key, str(default)))
    except ValueError:
        return default


def resolve_aiohttp_timeout_kwargs(config: "PrimeClientConfig") -> dict:
    """TTFT Armor: resolve the aiohttp.ClientTimeout kwargs for the J-Prime tier.

    Decouples a SHORT ``connect`` (fail fast on an unreachable node) from a
    MASSIVE ``sock_read`` (absorb the cold CPU time-to-first-token). A
    ``total_timeout`` of 0 (or negative) -> ``total=None`` (NO hard cap), so a
    long crunch is bounded by read-inactivity, never severed by a total ceiling.
    An explicit positive total is honored (operators may re-impose a cap)."""
    total = config.total_timeout
    return {
        "total": (total if total and total > 0 else None),
        "connect": config.connect_timeout,
        "sock_read": config.read_timeout,
    }


def _get_env_int(key: str, default: int) -> int:
    """Get int from environment with fallback."""
    try:
        return int(os.getenv(key, str(default)))
    except ValueError:
        return default


def _get_env_bool(key: str, default: bool) -> bool:
    """Get bool from environment with fallback."""
    val = os.getenv(key, str(default)).lower()
    return val in ("true", "1", "yes", "on")


# =============================================================================
# Request-side prefix KV-cache reuse — self-hosted J-Prime analogue of DW
# prompt caching (a PREFILL-LATENCY win, not a token-billing one).
#
# J-Prime is self-hosted (heavy GCE tier = llama-cpp-python; light local tier
# = Ollama), billed by VM-time not tokens — so DW's ``cache_control`` (90%-off
# CACHED tokens) does NOT apply. The win here is KV-cache PREFIX REUSE: when
# consecutive requests share a stable prompt prefix AND the model stays
# resident, the engine skips re-running *prefill* on that prefix (the
# compute-expensive part). The mechanism (measured, not guessed):
#
#   1. Stable-prefix structuring is the guaranteed, FLAG-FREE win. The STABLE
#      system message (Iron-Gate rules / output schema — byte-identical across
#      ops; see providers.py::_CODEGEN_SYSTEM_PROMPT) is emitted FIRST; the
#      VOLATILE per-op content (goal, target files, git-momentum digest) rides
#      in the trailing USER message. A resident engine reuses the KV cache for
#      the unchanged prefix. ``_build_payload`` already emits system→context→
#      user, so the ordering is already correct; the split is preserved here.
#   2. ``cache_prompt: true`` is llama.cpp-server's EXPLICIT prefix-reuse lever
#      (env ``JARVIS_JPRIME_PREFIX_CACHE_ENABLED``, default on). Harmless to a
#      stack that ignores unknown OpenAI fields; a stack that REJECTS it is
#      caught by the fail-soft retry in ``_do_execute_request``.
#   3. ``keep_alive`` is Ollama's model-residency lever (the light local tier
#      already sets it). Forwarded for Ollama-served J-Prime deployments so the
#      model stays resident between O+V ops → the KV cache survives → prefix
#      reuse works. llama-cpp-python ignores the unknown field.
#
# All gated behind ``JARVIS_JPRIME_PROMPT_CACHE_ENABLED`` (default OFF) → a
# byte-identical legacy request body when off. NO hardcoding: every value is
# env-resolved. These fields are metadata-only — they never alter prompt
# SEMANTICS (same text, only prefix stability + residency).
# =============================================================================

_JPRIME_CACHE_FIELD_KEYS = ("keep_alive", "cache_prompt")


def _jprime_prompt_cache_enabled() -> bool:
    """Master gate for request-side J-Prime prefix KV-cache reuse (default OFF)."""
    return _get_env_bool("JARVIS_JPRIME_PROMPT_CACHE_ENABLED", False)


def _jprime_keep_alive_value() -> Any:
    """Resolve the ``keep_alive`` value for the J-Prime request body.

    Ollama accepts either a duration STRING ("1h", "30m", "-1") or an INTEGER
    number of seconds. We pass the raw env string through, but coerce a
    purely-numeric value to ``int`` so strict int-typed servers accept it.
    Env: ``JARVIS_JPRIME_KEEP_ALIVE`` (default "1h"). NO hardcoding.
    """
    raw = (os.getenv("JARVIS_JPRIME_KEEP_ALIVE", "1h") or "1h").strip()
    try:
        return int(raw)
    except (TypeError, ValueError):
        return raw


def _jprime_prefix_cache_flag_enabled() -> bool:
    """Explicit llama.cpp ``cache_prompt`` lever (default ON when master ON)."""
    return _get_env_bool("JARVIS_JPRIME_PREFIX_CACHE_ENABLED", True)


def _jprime_cache_fields() -> Dict[str, Any]:
    """Compute the opt-in cache/keep-alive fields for the request body.

    Returns an empty dict when the master gate is OFF (→ byte-identical legacy
    body). NEVER raises — a bad env value fails soft to no fields.
    """
    if not _jprime_prompt_cache_enabled():
        return {}
    fields: Dict[str, Any] = {}
    try:
        fields["keep_alive"] = _jprime_keep_alive_value()
    except Exception:  # noqa: BLE001 -- opt-in caching must never break generation
        pass
    try:
        if _jprime_prefix_cache_flag_enabled():
            fields["cache_prompt"] = True
    except Exception:  # noqa: BLE001
        pass
    return fields


# Where J-Prime is: one answer for every client (backend/core/prime_endpoint).
# These two lived here, and mind_client / unified_model_serving each had their
# own, different, resolution -- so the three disagreed about one address.
from backend.core.prime_endpoint import (  # noqa: E402
    prime_host as _resolve_prime_host,
    prime_port as _resolve_prime_port,
)


@dataclass
class PrimeClientConfig:
    """
    Configuration for Prime client.

    v233.2: Uses intelligent env var resolution that respects the supervisor's
    GCP VM propagation (JARVIS_PRIME_URL, JARVIS_INVINCIBLE_NODE_IP/PORT)
    in addition to the explicit JARVIS_PRIME_HOST/PORT overrides.
    """
    # Connection settings — resolved dynamically from multiple env var sources
    prime_host: str = field(default_factory=_resolve_prime_host)
    prime_port: int = field(default_factory=_resolve_prime_port)
    prime_api_version: str = field(default_factory=lambda: os.getenv("JARVIS_PRIME_API_VERSION", "v1"))

    # Connection pool settings
    pool_size: int = field(default_factory=lambda: _get_env_int("PRIME_POOL_SIZE", 10))
    pool_timeout: float = field(default_factory=lambda: _get_env_float("PRIME_POOL_TIMEOUT", 30.0))

    # Timeout settings -- TTFT Armor: a SHORT connect (fail fast if the node is
    # unreachable) DECOUPLED from a MASSIVE read (absorb the cold 7B-on-CPU
    # time-to-first-token, observed >90s). total_timeout=0 == NO hard cap, so a
    # long crunch is never severed mid-flight by a total ceiling (the read-
    # inactivity timeout is the real bound). All env-overridable, no hardcoding.
    connect_timeout: float = field(default_factory=lambda: _get_env_float("PRIME_CONNECT_TIMEOUT", 5.0))
    read_timeout: float = field(default_factory=lambda: _get_env_float("PRIME_READ_TIMEOUT", 300.0))
    total_timeout: float = field(default_factory=lambda: _get_env_float("PRIME_TOTAL_TIMEOUT", 0.0))

    # Retry settings
    max_retries: int = field(default_factory=lambda: _get_env_int("PRIME_MAX_RETRIES", 3))
    retry_base_delay: float = field(default_factory=lambda: _get_env_float("PRIME_RETRY_BASE_DELAY", 0.5))
    retry_max_delay: float = field(default_factory=lambda: _get_env_float("PRIME_RETRY_MAX_DELAY", 10.0))

    # Circuit breaker settings
    circuit_failure_threshold: int = field(default_factory=lambda: _get_env_int("PRIME_CIRCUIT_FAILURE_THRESHOLD", 5))
    circuit_reset_timeout: float = field(default_factory=lambda: _get_env_float("PRIME_CIRCUIT_RESET_TIMEOUT", 30.0))
    circuit_half_open_requests: int = field(default_factory=lambda: _get_env_int("PRIME_CIRCUIT_HALF_OPEN_REQUESTS", 3))

    # Health check settings
    health_check_interval: float = field(default_factory=lambda: _get_env_float("PRIME_HEALTH_CHECK_INTERVAL", 10.0))
    health_check_timeout: float = field(default_factory=lambda: _get_env_float("PRIME_HEALTH_CHECK_TIMEOUT", 15.0))

    # Fallback settings
    enable_cloud_fallback: bool = field(default_factory=lambda: _get_env_bool("PRIME_ENABLE_CLOUD_FALLBACK", True))
    prefer_local: bool = field(default_factory=lambda: _get_env_bool("PRIME_PREFER_LOCAL", True))

    # v236.0: Vision server (LLaVA on dedicated port)
    prime_vision_port: int = field(
        default_factory=lambda: _get_env_int("JARVIS_PRIME_VISION_PORT", 8001)
    )

    def __post_init__(self):
        """Log resolved configuration for debugging."""
        is_gcp = self.prime_host != "localhost" and self.prime_host != "127.0.0.1"
        if is_gcp:
            logger.info(
                f"[PrimeClientConfig] Resolved to GCP VM: {self.prime_host}:{self.prime_port} "
                f"(source: {self._identify_source()})"
            )

    def _identify_source(self) -> str:
        """Identify which env var was used to resolve the endpoint."""
        from backend.core.prime_endpoint import prime_source

        source = prime_source()
        return "default (localhost)" if source == "default" else source

    @property
    def base_url(self) -> str:
        """Get the base URL for Prime API (OpenAI-compatible format without /api prefix)."""
        return f"http://{self.prime_host}:{self.prime_port}/{self.prime_api_version}"

    @property
    def health_url(self) -> str:
        """Get the health check URL.

        Uses /v1/models (OpenAI-compatible) as the health probe since
        llama-cpp-python doesn't serve /health. Falls back to env override.
        """
        override = os.environ.get("JARVIS_PRIME_HEALTH_ENDPOINT")
        if override:
            return f"http://{self.prime_host}:{self.prime_port}{override}"
        return f"http://{self.prime_host}:{self.prime_port}/v1/models"

    @property
    def vision_base_url(self) -> str:
        """v236.0: Get the base URL for Vision server (LLaVA on port 8001)."""
        return f"http://{self.prime_host}:{self.prime_vision_port}/v1"

    @property
    def vision_health_url(self) -> str:
        """v236.0: Get the vision server health check URL."""
        return f"http://{self.prime_host}:{self.prime_vision_port}/health"


# =============================================================================
# DATA STRUCTURES
# =============================================================================

class CircuitState(Enum):
    """Circuit breaker states."""
    CLOSED = "closed"      # Normal operation
    OPEN = "open"          # Failing, reject requests
    HALF_OPEN = "half_open"  # Testing recovery


class PrimeStatus(Enum):
    """Prime availability status."""
    AVAILABLE = "available"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


@dataclass
class TaskProfile:
    """Routing metadata forwarded to J-Prime for dynamic model dispatch (Task 3).

    Populated by PrimeProvider from RoutingIntentTelemetry and serialised into
    the HTTP payload so J-Prime's model-routing layer (Task 6) can dispatch the
    right GGUF without hardcoding model names in the client.
    """

    intent: str      # CAI intent: "code_generation", "segfault_analysis", …
    complexity: str  # TaskComplexity value: "trivial"|"light"|"heavy_code"|"complex"
    brain_id: str    # e.g. "qwen_coder", "deepseek_r1", "phi3_lightweight"
    model: str       # exact model alias: "qwen-2.5-coder-7b", "deepseek-r1-qwen-7b", …

    def as_dict(self) -> Dict[str, Any]:
        return {
            "intent": self.intent,
            "complexity": self.complexity,
            "brain_id": self.brain_id,
            "model": self.model,
        }


@dataclass
class PrimeRequest:
    """Request to Prime."""
    prompt: str
    system_prompt: Optional[str] = None
    context: Optional[List[Dict[str, str]]] = None
    max_tokens: int = 4096
    temperature: float = 0.7
    stream: bool = False
    stop: Optional[List[str]] = None  # v237.0: Stop sequences for generation
    metadata: Dict[str, Any] = field(default_factory=dict)
    request_id: Optional[str] = None
    # Phase 4: Brain routing — set by GovernedLoopService from BrainSelectionResult
    model_name: Optional[str] = None
    # Task 3: Rich routing metadata for J-Prime model dispatch
    task_profile: Optional[TaskProfile] = None
    # OpenAI content parts sent with the prompt (an operation's attachments as
    # image_url parts; the serializer in providers.py builds them).
    media_parts: Optional[List[Dict[str, Any]]] = None
    # Who the pictures in media_parts leave as (image_egress.callers): checked,
    # recorded and counted at each send; unnamed, no picture leaves.
    image_caller: str = ""

    def __post_init__(self):
        if self.request_id is None:
            import uuid
            self.request_id = str(uuid.uuid4())[:8]


@dataclass
class PrimeVisionRequest:
    """Request to Prime Vision Server (LLaVA on port 8001). v236.0."""
    image_base64: str
    prompt: str
    max_tokens: int = 512
    temperature: float = 0.1
    request_id: Optional[str] = None

    def __post_init__(self):
        if self.request_id is None:
            import uuid
            self.request_id = str(uuid.uuid4())[:8]


@dataclass
class PrimeResponse:
    """Response from Prime."""
    content: str
    request_id: str
    model: str = "jarvis-prime"
    source: str = "local_prime"  # local_prime, cloud_claude, cached
    latency_ms: float = 0.0
    tokens_used: int = 0
    fallback_used: bool = False
    fallback_reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CircuitBreakerState:
    """Internal circuit breaker state."""
    state: CircuitState = CircuitState.CLOSED
    failures: int = 0
    successes_in_half_open: int = 0
    last_failure_time: float = 0.0
    last_state_change: float = field(default_factory=time.time)


# =============================================================================
# CIRCUIT BREAKER
# =============================================================================

class PrimeCircuitBreaker:
    """
    Circuit breaker for Prime client.

    Prevents cascading failures by tracking errors and temporarily
    blocking requests when Prime is unhealthy.
    """

    def __init__(self, config: PrimeClientConfig):
        self._config = config
        self._state = CircuitBreakerState()
        self._lock = asyncio.Lock()
        self._half_open_semaphore: Optional[asyncio.Semaphore] = None

    async def can_execute(self) -> bool:
        """Check if request can proceed."""
        async with self._lock:
            now = time.time()

            if self._state.state == CircuitState.CLOSED:
                return True

            if self._state.state == CircuitState.OPEN:
                # Check if we should transition to half-open
                if now - self._state.last_failure_time >= self._config.circuit_reset_timeout:
                    self._state.state = CircuitState.HALF_OPEN
                    self._state.successes_in_half_open = 0
                    self._state.last_state_change = now
                    self._half_open_semaphore = asyncio.Semaphore(
                        self._config.circuit_half_open_requests
                    )
                    logger.info("[PrimeCircuit] Transitioning to HALF_OPEN")
                    return True
                return False

            if self._state.state == CircuitState.HALF_OPEN:
                # Allow limited requests in half-open
                if self._half_open_semaphore:
                    try:
                        return self._half_open_semaphore.locked() is False
                    except Exception:
                        return True
                return True

            return False

    async def record_success(self) -> None:
        """Record successful request."""
        async with self._lock:
            if self._state.state == CircuitState.HALF_OPEN:
                self._state.successes_in_half_open += 1
                if self._state.successes_in_half_open >= self._config.circuit_half_open_requests:
                    self._state.state = CircuitState.CLOSED
                    self._state.failures = 0
                    self._state.last_state_change = time.time()
                    logger.info("[PrimeCircuit] Circuit CLOSED - Prime recovered")
            else:
                # Reset failure count on success in closed state
                self._state.failures = 0

    async def record_failure(self) -> None:
        """Record failed request."""
        async with self._lock:
            now = time.time()
            self._state.failures += 1
            self._state.last_failure_time = now

            if self._state.state == CircuitState.HALF_OPEN:
                # Immediately open on failure in half-open
                self._state.state = CircuitState.OPEN
                self._state.last_state_change = now
                logger.warning("[PrimeCircuit] Circuit OPEN - failure in half-open state")
            elif self._state.state == CircuitState.CLOSED:
                if self._state.failures >= self._config.circuit_failure_threshold:
                    self._state.state = CircuitState.OPEN
                    self._state.last_state_change = now
                    logger.warning(
                        f"[PrimeCircuit] Circuit OPEN - {self._state.failures} consecutive failures"
                    )

    def get_state(self) -> Dict[str, Any]:
        """Get current circuit state."""
        return {
            "state": self._state.state.value,
            "failures": self._state.failures,
            "last_failure_time": self._state.last_failure_time,
            "last_state_change": self._state.last_state_change,
        }


# =============================================================================
# CONNECTION POOL
# =============================================================================

class PrimeConnectionPool:
    """
    Connection pool for Prime client using aiohttp.

    Manages persistent connections for better performance.
    """

    def __init__(self, config: PrimeClientConfig):
        self._config = config
        self._session: Optional[Any] = None  # aiohttp.ClientSession
        self._lock = asyncio.Lock()
        self._initialized = False

    async def initialize(self) -> None:
        """Initialize the connection pool."""
        if self._initialized:
            return

        async with self._lock:
            if self._initialized:
                return

            try:
                import aiohttp

                # Create connection pool with limits
                connector = aiohttp.TCPConnector(
                    limit=self._config.pool_size,
                    limit_per_host=self._config.pool_size,
                    keepalive_timeout=30,
                    enable_cleanup_closed=True,
                )

                # Create timeout configuration (TTFT Armor: total=None drops the
                # hard cap so a cold crunch is never severed; read bounds inactivity).
                timeout = aiohttp.ClientTimeout(**resolve_aiohttp_timeout_kwargs(self._config))

                self._session = aiohttp.ClientSession(
                    connector=connector,
                    timeout=timeout,
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "JARVIS-AI-Agent/1.0",
                    },
                )

                self._initialized = True
                logger.info(
                    f"[PrimePool] Initialized with pool_size={self._config.pool_size}"
                )

            except ImportError:
                logger.warning("[PrimePool] aiohttp not available, using fallback")
                self._initialized = True

    async def close(self) -> None:
        """Close the connection pool."""
        async with self._lock:
            if self._session:
                await self._session.close()
                self._session = None
            self._initialized = False

    @asynccontextmanager
    async def get_session(self):
        """Get a session from the pool."""
        if not self._initialized:
            await self.initialize()

        if self._session:
            yield self._session
        else:
            # Fallback to httpx if aiohttp not available
            try:
                import httpx
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(
                        connect=self._config.connect_timeout,
                        read=self._config.read_timeout,
                        write=30.0,
                        pool=self._config.pool_timeout,
                    )
                ) as client:
                    yield client
            except ImportError:
                raise RuntimeError("Neither aiohttp nor httpx available")


# =============================================================================
# EXCEPTIONS
# =============================================================================

class CapabilityFetchError(RuntimeError):
    """Raised when /v1/capability fetch fails or returns non-200."""


# =============================================================================
# PRIME CLIENT
# =============================================================================

def _user_content(request: PrimeRequest) -> Any:
    """The user message's content: the prompt, or the prompt as a text part
    followed by the request's media parts."""
    if not request.media_parts:
        return request.prompt
    return [{"type": "text", "text": request.prompt}, *request.media_parts]


def _checked(payload: Dict[str, Any], image_caller: str) -> Any:
    """One send to J-Prime through the exits' check (``image_egress.sending``):
    its pictures, if any, leave as *image_caller* or not at all."""
    from backend.core import image_egress
    send = image_egress.Send(image_caller, image_egress.LOCAL, "jprime", str(payload.get("model") or ""))
    return image_egress.sending(payload, send)


class PrimeClient:
    """
    Advanced client for JARVIS-Prime communication.

    This is the main integration point between JARVIS and its local AI brain.
    """

    def __init__(self, config: Optional[PrimeClientConfig] = None):
        self._config = config or PrimeClientConfig()
        self._pool = PrimeConnectionPool(self._config)
        self._circuit = PrimeCircuitBreaker(self._config)
        self._status = PrimeStatus.UNKNOWN
        self._last_health_check = 0.0
        self._health_check_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self._initialized = False
        self._cloud_client: Optional[Any] = None  # Claude client for fallback
        # v232.0: GCP VM endpoint hot-swap state
        self._endpoint_source: str = "local"  # "local" or "gcp_vm"
        self._fallback_host: Optional[str] = None
        self._fallback_port: Optional[int] = None
        self._consecutive_gcp_failures: int = 0
        # v242.1: Model ID from last streaming response (extracted from X-Model-Id header)
        self._last_stream_model_id: str = "jarvis-prime"
        # v298.0: VMLifecycleManager wiring (injected post-construction)
        self._lifecycle: Optional[object] = None
        # v258.0: Health check backoff state
        self._health_consecutive_failures: int = 0
        self._health_backoff_interval: float = self._config.health_check_interval
        self._health_max_backoff: float = _get_env_float("PRIME_HEALTH_MAX_BACKOFF", 300.0)
        self._health_backoff_factor: float = _get_env_float("PRIME_HEALTH_BACKOFF_FACTOR", 2.0)
        self._health_failure_logged: bool = False
        # v236.0: F8 — Dedicated vision session (separate from text server pool, different port)
        self._vision_session: Optional[Any] = None  # aiohttp.ClientSession
        self._vision_healthy: bool = False
        self._vision_last_check: float = 0.0

    async def initialize(self) -> None:
        """Initialize the client and start health monitoring."""
        if self._initialized:
            return

        async with self._lock:
            if self._initialized:
                return

            # Memory-aware residency of a local model (local_model_residency).
            from backend.core import local_model_residency as _residency

            _residency.ensure_registered()

            # v310.0: Skip health monitor entirely when GCP is disabled.
            # Without this guard, PrimeClient spams connection timeouts to
            # localhost:8000 every boot when no J-Prime server is running.
            _gcp_disabled = os.environ.get(
                "JARVIS_GCP_ENABLED", "true"
            ).lower() in ("false", "0", "no")
            # "Is a Mind declared?" is the endpoint authority's question.
            from backend.core.prime_endpoint import prime_configured

            _has_remote_target = prime_configured()

            if _gcp_disabled and not _has_remote_target:
                self._status = PrimeStatus.UNAVAILABLE
                self._initialized = True
                logger.info(
                    "[PrimeClient] GCP disabled, no remote target — "
                    "skipping health monitor (status=unavailable)"
                )
                return

            await self._pool.initialize()

            # Pillar 2 (Progressive Awakening): Do NOT block boot on health check.
            # Start as UNKNOWN and let the background monitor promote to AVAILABLE
            # once J-Prime actually responds. Starting as DEGRADED caused the router
            # to immediately route to GCP_PRIME before any health check ran, leading
            # to TimeoutError spam when no J-Prime is running.
            self._status = PrimeStatus.UNKNOWN

            # Start background health monitor — will promote to AVAILABLE on first success
            self._health_check_task = asyncio.create_task(
                self._health_monitor_loop(),
                name="prime_health_monitor"
            )

            self._initialized = True
            logger.info(f"[PrimeClient] Initialized, status={self._status.value}")

    # -----------------------------------------------------------------
    # v236.0: Vision server support (LLaVA on port 8001)
    # -----------------------------------------------------------------

    async def _get_vision_session(self):
        """Get or create dedicated session for vision server (port 8001).

        F8: Separate from text server's connection pool to avoid port mismatch.
        """
        if self._vision_session is None or self._vision_session.closed:
            import aiohttp
            self._vision_session = aiohttp.ClientSession()
        return self._vision_session

    async def get_vision_health(self) -> bool:
        """Is there something to ask about an image? The one vision client's
        answer (``backend.vision.local_vision_client``): a declared Mind, or
        a model named in the Body. Whether it CAN see is known when it is
        asked -- a Mind without a vision model refuses and says what to set."""
        return await self._check_vision_health()

    async def _check_vision_health(self) -> bool:
        from backend.vision.local_vision_client import get_local_vision_client
        return bool(get_local_vision_client().enabled)

    async def send_vision_request(
        self, image_base64: str, prompt: str,
        max_tokens: int = 512, temperature: float = 0.1, timeout: float = 120.0,
        role: Optional[str] = None,
    ) -> 'PrimeResponse':
        """Ask about an image (*image_base64*; "" asks the prompt alone).

        Through the one vision client, which asks the Mind's chat endpoint.
        This used to dial a second server -- "the LLaVA server on port 8001"
        -- with its own health probe and model name; nothing serves there, so
        every caller fell through to its own fallback (2026-11-11: an
        on-demand GCP VM, then a paid API with no credit, then "No vision
        model available"). Raises RuntimeError with the reason when nothing
        answers. ``metadata["coordinate_grid"]`` is the grid positions in the
        answer are on (see ``local_vision_client.to_pixels``)."""
        import uuid

        from backend.vision.local_vision_client import get_local_vision_client

        client = get_local_vision_client()
        if not client.enabled:
            raise RuntimeError("Vision unavailable: no Mind is declared and no vision model is named")
        content: List[Dict[str, Any]] = []
        if image_base64:
            content.append({"type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}})
        content.append({"type": "text", "text": prompt})
        try:
            answer = await asyncio.wait_for(
                client.chat([{"role": "user", "content": content if image_base64 else prompt}],
                            max_tokens=max_tokens, temperature=temperature, priority="foreground",
                            role=role if image_base64 else None),
                timeout=timeout)
        except asyncio.TimeoutError:
            raise RuntimeError(f"Vision request failed: no answer within {timeout:.0f}s")
        if not answer.ok:
            raise RuntimeError(f"Vision request failed: {answer.error}")
        return PrimeResponse(
            content=answer.text, request_id=str(uuid.uuid4())[:8],
            model=answer.model, source="mind_vision", latency_ms=answer.latency_ms,
            metadata={"coordinate_grid": answer.grid, "vision_role": answer.role, "usage": answer.usage},
        )

    async def _reset_vision_session(self) -> None:
        """v236.0: Reset vision session when host changes (Issue D fix).

        Called by update_endpoint() and demote_to_fallback() so the vision
        session reconnects to the new IP instead of using a stale connection.
        """
        if self._vision_session and not self._vision_session.closed:
            try:
                await self._vision_session.close()
            except Exception:
                pass
        self._vision_session = None
        self._vision_healthy = False
        self._vision_last_check = 0.0

    async def close(self) -> None:
        """Close the client and cleanup resources."""
        if self._health_check_task:
            self._health_check_task.cancel()
            try:
                await self._health_check_task
            except asyncio.CancelledError:
                pass

        # v236.0: Close dedicated vision session
        if self._vision_session and not self._vision_session.closed:
            await self._vision_session.close()
            self._vision_session = None

        await self._pool.close()
        self._initialized = False
        logger.info("[PrimeClient] Closed")

    # -----------------------------------------------------------------
    # v232.0: GCP VM endpoint hot-swap
    # -----------------------------------------------------------------

    @staticmethod
    async def _same_host(a: str, b: str) -> bool:
        """True when two host names reach the same address."""
        if a == b:
            return True
        loop = asyncio.get_running_loop()
        try:
            infos = await asyncio.gather(
                loop.getaddrinfo(a, None, type=socket.SOCK_STREAM),
                loop.getaddrinfo(b, None, type=socket.SOCK_STREAM),
            )
        except (OSError, UnicodeError):
            return False
        addrs_a, addrs_b = ({info[4][0] for info in i} for i in infos)
        if addrs_a & addrs_b:
            return True
        # localhost may resolve to ::1 alone while 127.0.0.1 is v4:
        # both are this host's loopback.
        def _loopback(addrs: Set[str]) -> bool:
            try:
                return bool(addrs) and all(ipaddress.ip_address(x.split("%")[0]).is_loopback
                                           for x in addrs)
            except ValueError:
                return False
        return _loopback(addrs_a) and _loopback(addrs_b)

    async def _contract_body(self, endpoint: str) -> Dict[str, Any]:
        """The JSON body of the endpoint a startup contract describes.

        ``endpoint`` is a HEALTH_SCHEMAS key ("prime:/health"). The liveness
        probe (``health_url``, /v1/models by default) answers a different
        question, and validating its body against the /health schema is what
        blocked every swap with "missing required field 'ready_for_inference'".
        """
        path = endpoint.split(":", 1)[-1]
        url = f"http://{self._config.prime_host}:{self._config.prime_port}{path}"
        if url == self._config.health_url:
            return dict(getattr(self, "_last_health_data", {}) or {})
        try:
            async with self._pool.get_session() as session:
                if hasattr(session, "get") and not hasattr(session, "build_request"):
                    import aiohttp
                    async with session.get(
                        url, timeout=aiohttp.ClientTimeout(total=self._config.health_check_timeout),
                    ) as resp:
                        if resp.status != 200:
                            return {}
                        body = await resp.json()
                else:
                    resp = await session.get(url, timeout=self._config.health_check_timeout)
                    if resp.status_code != 200:
                        return {}
                    body = resp.json()
        except Exception as exc:  # noqa: BLE001 -- unreachable/not JSON: no contract body
            logger.debug("[PrimeClient] %s unreadable at %s: %s", endpoint, url, exc)
            return {}
        return body if isinstance(body, dict) else {}

    async def update_endpoint(self, host: str, port: int) -> bool:
        """
        v232.0: Hot-swap the Prime endpoint to a new host:port.

        Used when GCP VM becomes ready and should replace the local endpoint.
        Validates the new endpoint before switching.  Keeps old config for fallback.

        Returns True if endpoint was updated and is healthy.
        """
        async with self._lock:
            old_host = self._config.prime_host
            old_port = self._config.prime_port

            # Skip if already pointing there -- by address, not by spelling:
            # "localhost" -> "127.0.0.1" is the endpoint this client already
            # serves from, and treating it as a promotion re-ran the swap.
            if old_port == port and await self._same_host(old_host, host):
                logger.debug(f"[PrimeClient] Endpoint already at {host}:{port}, skipping")
                # A client that has not probed yet (status unknown) answers
                # by probing, not by reporting the unknown as a failure.
                status = self._status
                if status not in (PrimeStatus.AVAILABLE, PrimeStatus.DEGRADED):
                    status = await self._check_health()
                return status in (PrimeStatus.AVAILABLE, PrimeStatus.DEGRADED)

            logger.info(
                f"[PrimeClient] v232.0: Endpoint promotion: {old_host}:{old_port} -> {host}:{port}"
            )

            # Store old config for fallback
            self._fallback_host = old_host
            self._fallback_port = old_port

            # Update config — health_url property auto-recomputes
            self._config.prime_host = host
            self._config.prime_port = port

            # Reinitialize connection pool for the new endpoint
            try:
                await self._pool.close()
            except Exception:
                pass
            self._pool = PrimeConnectionPool(self._config)
            await self._pool.initialize()

            # v236.0: Reset vision session so it reconnects to new host (Issue D fix)
            await self._reset_vision_session()

            # Reset circuit breaker for fresh start
            self._circuit = PrimeCircuitBreaker(self._config)

            # Run health check against new endpoint
            new_status = await self._check_health()

            if new_status in (PrimeStatus.AVAILABLE, PrimeStatus.DEGRADED):
                # v276.0 Phase 12: Validate health response schema + version
                # before completing hot-swap. Fail-open: allows on error.
                try:
                    from backend.core.protocol_version_gate import validate_health_before_swap
                    # v303.0: Normalize known boolean fields before schema
                    # validation.  The GCP progress file can contain null for
                    # ready_for_inference/model_loaded when update_apars() is
                    # called without explicit args.  Coerce None → False so
                    # the schema check passes instead of rejecting NoneType.
                    _health = await self._contract_body("prime:/health")
                    for _bf in ("ready_for_inference", "model_loaded"):
                        if _bf in _health and not isinstance(_health[_bf], bool):
                            _health[_bf] = bool(_health[_bf]) if _health[_bf] is not None else False
                    _vok, _vreason = validate_health_before_swap(
                        "prime:/health",
                        _health,
                    )
                    if not _vok:
                        logger.warning(
                            "[PrimeClient] v276.0: Hot-swap blocked by version gate: %s",
                            _vreason,
                        )
                        # Revert — same as unhealthy path
                        self._config.prime_host = old_host
                        self._config.prime_port = old_port
                        try:
                            await self._pool.close()
                        except Exception:
                            pass
                        self._pool = PrimeConnectionPool(self._config)
                        await self._pool.initialize()
                        self._circuit = PrimeCircuitBreaker(self._config)
                        await self._check_health()
                        self._endpoint_source = "local"
                        self._fallback_host = None
                        self._fallback_port = None
                        return False
                except ImportError:
                    pass
                logger.info(
                    f"[PrimeClient] v232.0: GCP endpoint healthy ({new_status.value}), "
                    f"promotion complete: {host}:{port}"
                )
                self._endpoint_source = "gcp_vm"
                self._consecutive_gcp_failures = 0
                return True
            else:
                # Revert to old endpoint
                logger.warning(
                    f"[PrimeClient] v232.0: GCP endpoint unhealthy ({new_status.value}), "
                    f"reverting to {old_host}:{old_port}"
                )
                self._config.prime_host = old_host
                self._config.prime_port = old_port
                try:
                    await self._pool.close()
                except Exception:
                    pass
                self._pool = PrimeConnectionPool(self._config)
                await self._pool.initialize()
                self._circuit = PrimeCircuitBreaker(self._config)
                await self._check_health()
                self._endpoint_source = "local"
                self._fallback_host = None
                self._fallback_port = None
                return False

    async def demote_to_fallback(self) -> bool:
        """
        v232.0: Demote back to the fallback (local) endpoint.

        Called when the current GCP endpoint becomes unhealthy after
        consecutive failures exceed the demotion threshold.

        Returns True if successfully reverted, False if no fallback available.
        """
        if self._fallback_host is None:
            return False

        async with self._lock:
            logger.info(
                f"[PrimeClient] v232.0: Demoting from GCP "
                f"({self._config.prime_host}:{self._config.prime_port}) "
                f"back to local ({self._fallback_host}:{self._fallback_port})"
            )
            self._config.prime_host = self._fallback_host
            self._config.prime_port = self._fallback_port

            try:
                await self._pool.close()
            except Exception:
                pass
            self._pool = PrimeConnectionPool(self._config)
            await self._pool.initialize()
            self._circuit = PrimeCircuitBreaker(self._config)
            await self._check_health()

            # v236.0: Reset vision session — local Prime has no vision server (Issue D fix)
            await self._reset_vision_session()

            self._endpoint_source = "local"
            self._fallback_host = None
            self._fallback_port = None
            self._consecutive_gcp_failures = 0
            return True

    async def _health_monitor_loop(self) -> None:
        """Background health monitoring loop with timeout protection.

        Pillar 2: First check runs immediately (no sleep-first) so J-Prime
        becomes available ASAP after boot. Subsequent checks use backoff.
        """
        shutdown_event = get_shutdown_event()
        max_iterations = int(os.getenv("PRIME_HEALTH_MAX_ITERATIONS", "0")) or None
        iteration = 0
        first_check = True

        while True:
            # Check for shutdown
            if shutdown_event.is_set():
                logger.info("[PrimeClient] Health monitor stopped via shutdown event")
                break

            # Check max iterations (for testing/safety)
            if max_iterations and iteration >= max_iterations:
                logger.info(f"[PrimeClient] Health monitor reached max iterations ({max_iterations})")
                break

            iteration += 1

            try:
                # First check runs immediately, subsequent checks use backoff
                if first_check:
                    first_check = False
                    await asyncio.sleep(1.0)  # Brief yield to let event loop breathe
                else:
                    await asyncio.sleep(self._health_backoff_interval)
                # Add timeout protection for health check
                await asyncio.wait_for(
                    self._check_health(),
                    timeout=self._config.health_check_timeout
                )

                # v258.0: Reset backoff on successful health check
                if self._health_consecutive_failures > 0:
                    logger.info(
                        "[PrimeClient] Health recovered after %d failures, "
                        "interval %.0fs -> %.0fs",
                        self._health_consecutive_failures,
                        self._health_backoff_interval,
                        self._config.health_check_interval,
                    )
                    self._health_consecutive_failures = 0
                    self._health_backoff_interval = self._config.health_check_interval
                    self._health_failure_logged = False

                # v232.0: Auto-demote GCP endpoint after consecutive failures
                if (
                    self._endpoint_source == "gcp_vm"
                    and self._status == PrimeStatus.UNAVAILABLE
                    and self._fallback_host is not None
                ):
                    self._consecutive_gcp_failures += 1
                    _demote_threshold = int(os.getenv("PRIME_GCP_DEMOTE_THRESHOLD", "3"))
                    if self._consecutive_gcp_failures >= _demote_threshold:
                        logger.warning(
                            f"[PrimeClient] v232.0: GCP endpoint failed "
                            f"{self._consecutive_gcp_failures} times, demoting to local"
                        )
                        await self.demote_to_fallback()
                elif self._endpoint_source == "gcp_vm" and self._status in (
                    PrimeStatus.AVAILABLE, PrimeStatus.DEGRADED
                ):
                    self._consecutive_gcp_failures = 0

                # v232.0: Belt-and-suspenders env-var polling for GCP promotion
                _hollow_active = os.environ.get(
                    "JARVIS_HOLLOW_CLIENT_ACTIVE", ""
                ).lower() == "true"
                if _hollow_active and self._endpoint_source == "local":
                    _new_ip = os.environ.get("JARVIS_INVINCIBLE_NODE_IP", "")
                    _new_port_str = os.environ.get("JARVIS_INVINCIBLE_NODE_PORT", "")
                    if _new_ip and _new_port_str:
                        try:
                            _new_port = int(_new_port_str)
                            if _new_ip != self._config.prime_host or _new_port != self._config.prime_port:
                                logger.info(
                                    f"[PrimeClient] v232.0: Detected GCP VM via env vars: "
                                    f"{_new_ip}:{_new_port}"
                                )
                                await self.update_endpoint(_new_ip, _new_port)
                        except (ValueError, Exception) as _env_err:
                            logger.debug(f"[PrimeClient] Env var promotion check failed: {_env_err}")
                elif not _hollow_active and self._endpoint_source == "gcp_vm":
                    logger.info("[PrimeClient] v232.0: Hollow client deactivated, demoting")
                    await self.demote_to_fallback()

            except asyncio.TimeoutError:
                # v258.0: Backoff + log dedup on timeout
                self._health_consecutive_failures += 1
                self._health_backoff_interval = min(
                    self._config.health_check_interval * (
                        self._health_backoff_factor ** self._health_consecutive_failures
                    ),
                    self._health_max_backoff,
                )
                if not self._health_failure_logged:
                    logger.warning(
                        "[PrimeClient] Health check timed out after %.0fs "
                        "(failure #%d, next in %.0fs)",
                        self._config.health_check_timeout,
                        self._health_consecutive_failures,
                        self._health_backoff_interval,
                    )
                    self._health_failure_logged = True
                else:
                    logger.debug(
                        "[PrimeClient] Health timeout #%d (backoff %.0fs)",
                        self._health_consecutive_failures,
                        self._health_backoff_interval,
                    )
            except asyncio.CancelledError:
                logger.info("[PrimeClient] Health monitor cancelled")
                break
            except Exception as e:
                # v258.0: Same backoff for general errors
                self._health_consecutive_failures += 1
                self._health_backoff_interval = min(
                    self._config.health_check_interval * (
                        self._health_backoff_factor ** self._health_consecutive_failures
                    ),
                    self._health_max_backoff,
                )
                logger.debug(
                    "[PrimeClient] Health check error #%d (backoff %.0fs): %s",
                    self._health_consecutive_failures,
                    self._health_backoff_interval,
                    e,
                )

    async def _check_health(self) -> PrimeStatus:
        """Check Prime health status.

        v270.1: Parse and store JSON response as ``_last_health_data`` so the
        v276.0 version gate can validate the health schema during hot-swap.
        Previously the JSON body was never read, leaving ``_last_health_data``
        empty and causing the schema validation to always fail.
        """
        try:
            async with self._pool.get_session() as session:
                # Handle both aiohttp and httpx
                if hasattr(session, 'get'):
                    # aiohttp style
                    async with session.get(
                        self._config.health_url,
                        timeout=self._config.health_check_timeout
                    ) as resp:
                        if resp.status == 200:
                            self._status = PrimeStatus.AVAILABLE
                        elif resp.status < 500:
                            self._status = PrimeStatus.DEGRADED
                        else:
                            self._status = PrimeStatus.UNAVAILABLE
                        # v270.1: Parse JSON body for schema validation
                        try:
                            self._last_health_data = await resp.json()
                        except Exception:
                            self._last_health_data = {}
                else:
                    # httpx style
                    resp = await session.get(self._config.health_url)
                    if resp.status == 200:
                        self._status = PrimeStatus.AVAILABLE
                    elif resp.status < 500:
                        self._status = PrimeStatus.DEGRADED
                    else:
                        self._status = PrimeStatus.UNAVAILABLE
                    # v270.1: Parse JSON body for schema validation
                    try:
                        self._last_health_data = resp.json()
                    except Exception:
                        self._last_health_data = {}

            self._last_health_check = time.time()
            # v276.0 Phase 12: Record forward reachability for partition detection
            try:
                from backend.core.partition_aware_health import PartitionDetector
                _det = getattr(self, "_partition_detector", None)
                if _det is None:
                    _det = PartitionDetector("prime_client")
                    self._partition_detector = _det
                _det.record_forward(
                    self._status != PrimeStatus.UNAVAILABLE,
                    latency_ms=(time.time() - self._last_health_check) * 1000
                        if self._last_health_check else 0.0,
                )
            except ImportError:
                pass
            return self._status

        except Exception as e:
            # Said when the state changes, not on every probe: a J-Prime that
            # answered and stopped is a WARNING once; one that has not
            # answered yet (the Trinity phase starts it after this loop
            # begins) is said once, at INFO; and an unchanged failure is
            # DEBUG -- it was a WARNING every 10 s through a whole boot
            # (2026-11-14 23:30).
            was = self._status
            if was in (PrimeStatus.AVAILABLE, PrimeStatus.DEGRADED):
                logger.warning(f"[PrimeClient] J-Prime stopped answering: {type(e).__name__}: {e}")
            elif was == PrimeStatus.UNKNOWN:
                logger.info(f"[PrimeClient] J-Prime not answering yet ({type(e).__name__}); still checking")
            else:
                logger.debug(f"[PrimeClient] Health check failed: {type(e).__name__}: {e}")
            self._status = PrimeStatus.UNAVAILABLE
            self._last_health_check = time.time()
            # v276.0 Phase 12: Record forward failure
            try:
                from backend.core.partition_aware_health import PartitionDetector
                _det = getattr(self, "_partition_detector", None)
                if _det is None:
                    _det = PartitionDetector("prime_client")
                    self._partition_detector = _det
                _det.record_forward(False, error=str(e))
            except ImportError:
                pass
            return self._status

    # -----------------------------------------------------------------
    # Capability contract fetch
    # -----------------------------------------------------------------

    @property
    def capability_url(self) -> str:
        # Use host/port primitives directly (same pattern as health_url) so the URL
        # is stable regardless of prime_api_version being empty or changed.
        return f"http://{self._config.prime_host}:{self._config.prime_port}/v1/capability"

    async def fetch_capability(self) -> dict:
        """Fetch compute contract from /v1/capability.

        Returns dict with: compute_class, model_id, model_artifact, gpu_layers,
        tok_s_estimate, host, schema_version.

        Raises:
            CapabilityFetchError: on HTTP error or JSON parse failure
        """
        import aiohttp
        timeout = aiohttp.ClientTimeout(total=10.0)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as sess:
                async with sess.get(self.capability_url) as resp:
                    if resp.status != 200:
                        raise CapabilityFetchError(
                            f"capability fetch failed: HTTP {resp.status} from {self.capability_url}"
                        )
                    try:
                        data = await resp.json(content_type=None)
                    except Exception as exc:
                        raise CapabilityFetchError(
                            f"capability JSON parse error: {exc}"
                        ) from exc
        except CapabilityFetchError:
            raise
        except Exception as exc:
            raise CapabilityFetchError(
                f"capability fetch error ({type(exc).__name__}): {exc}"
            ) from exc
        return data

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        context: Optional[List[Dict[str, str]]] = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        model_name: Optional[str] = None,
        task_profile: Optional[TaskProfile] = None,
        media_parts: Optional[List[Dict[str, Any]]] = None,
        image_caller: str = "",
        **kwargs
    ) -> PrimeResponse:
        """
        Generate a response from Prime.

        ``media_parts`` are OpenAI content parts (``image_url``) sent beside the
        prompt in the user message. Named, not left to ``**kwargs``: every extra
        there is filed under request metadata, which the model never sees.

        Args:
            prompt: The user prompt
            system_prompt: Optional system prompt
            context: Optional conversation history
            max_tokens: Maximum tokens to generate
            temperature: Sampling temperature
            **kwargs: Additional parameters

        Returns:
            PrimeResponse with the generated content
        """
        # v237.0: Extract stop sequences from kwargs before they go to metadata.
        # Without this, stop silently becomes metadata={"stop": [...]} which
        # J-Prime ignores (it expects stop as a top-level payload field).
        stop = kwargs.pop("stop", None)

        request = PrimeRequest(
            prompt=prompt,
            system_prompt=system_prompt,
            context=context,
            max_tokens=max_tokens,
            temperature=temperature,
            stop=stop,
            metadata=kwargs,
            model_name=model_name,
            task_profile=task_profile,
            media_parts=media_parts,
            image_caller=image_caller,
        )

        return await self._execute_request(request)

    async def generate_with_fallback(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        context: Optional[List[Dict[str, str]]] = None,
        fallback_to_cloud: bool = True,
        **kwargs
    ) -> PrimeResponse:
        """
        Generate with automatic fallback to cloud if Prime fails.

        This is the recommended method for production use.
        """
        request = PrimeRequest(
            prompt=prompt,
            system_prompt=system_prompt,
            context=context,
            metadata=kwargs,
        )

        # Try Prime first
        if await self._circuit.can_execute() and self._status != PrimeStatus.UNAVAILABLE:
            try:
                response = await self._execute_request(request)
                return response
            except Exception as e:
                logger.warning(f"[PrimeClient] Prime request failed: {e}")
                if not fallback_to_cloud or not self._config.enable_cloud_fallback:
                    raise

        # Fallback to cloud
        if fallback_to_cloud and self._config.enable_cloud_fallback:
            return await self._execute_cloud_fallback(request)

        # No fallback available
        raise RuntimeError("Prime unavailable and cloud fallback disabled")

    async def generate_stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        context: Optional[List[Dict[str, str]]] = None,
        **kwargs
    ) -> AsyncGenerator[str, None]:
        """
        Generate streaming response from Prime.

        Yields content chunks as they arrive.
        """
        # v236.0: Extract adaptive params from kwargs before dumping rest to metadata.
        # Without this, max_tokens/temperature from AdaptivePromptBuilder end up in
        # metadata (ignored by llama-cpp-python) instead of PrimeRequest fields.
        # v237.0: Also extract stop sequences (same as generate()).
        stop = kwargs.pop("stop", None)
        request = PrimeRequest(
            prompt=prompt,
            system_prompt=system_prompt,
            context=context,
            stream=True,
            max_tokens=kwargs.pop("max_tokens", 4096),
            temperature=kwargs.pop("temperature", 0.7),
            stop=stop,
            metadata=kwargs,
        )

        async with closing_stream(self._execute_stream_request(request)) as chunks:
            async for chunk in chunks:
                yield chunk

    def set_lifecycle_manager(self, lifecycle: object) -> None:
        """Wire VMLifecycleManager for drain-safe work tracking. Call once at startup."""
        self._lifecycle = lifecycle

    async def _execute_request(self, request: PrimeRequest) -> PrimeResponse:
        """Execute a request to Prime."""
        if not self._initialized:
            await self.initialize()

        # A local model on a Mac that is thrashing stays out of RAM
        # (local_model_residency): refused now, the caller falls back.
        from backend.core import local_model_residency as _residency

        _residency.ensure_registered()
        _parked = _residency.parked_reason(self._config.prime_host)
        if _parked:
            raise _residency.LocalModelParked(_parked)

        # Check circuit breaker
        if not await self._circuit.can_execute():
            raise RuntimeError("Circuit breaker is open - Prime appears unhealthy")

        if self._lifecycle is not None:
            from backend.core.vm_lifecycle_manager import ActivityClass
            async with self._lifecycle.work_slot(
                ActivityClass.MEANINGFUL, description="prime_client.execute_request"
            ):
                return await self._do_execute_request(request)
        return await self._do_execute_request(request)

    async def _do_execute_request(self, request: PrimeRequest) -> PrimeResponse:
        """Inner HTTP send — called by _execute_request, wrapped by work_slot."""
        start_time = time.time()

        try:
            payload = self._build_payload(request)

            async with self._pool.get_session() as session:
                # Use OpenAI-compatible chat completions endpoint
                url = self._chat_completions_url()

                # v242.0: Extract X-Model-Id header from J-Prime response
                response_headers = {}

                # v276.0: Inject trace context headers for cross-boundary tracing
                _req_headers = {}
                if _TRACE_HTTP_AVAILABLE and _merge_trace_headers:
                    try:
                        _req_headers = _merge_trace_headers(_req_headers)
                    except Exception:
                        pass

                # aiohttp.ClientSession - use context manager for response
                try:
                    data, response_headers = await self._post_inference(
                        session, url, payload, _req_headers, request.image_caller,
                    )
                except Exception as post_exc:
                    # Fail-soft (bulletproof mandate): a request-side cache field
                    # the server REJECTS (e.g. a strict Pydantic 422 on the
                    # unknown ``cache_prompt``/``keep_alive`` key) must NOT break
                    # generation. Strip ONLY the opt-in cache fields and retry
                    # ONCE with the byte-identical legacy body. If no cache fields
                    # were present, or the legacy retry also fails, the error
                    # propagates unchanged (no masking of a genuine outage).
                    _legacy = {
                        k: v for k, v in payload.items()
                        if k not in _JPRIME_CACHE_FIELD_KEYS
                    }
                    if len(_legacy) == len(payload):
                        raise
                    logger.debug(
                        "[PrimeClient] request-side cache fields rejected (%s); "
                        "retrying with legacy body", post_exc,
                    )
                    data, response_headers = await self._post_inference(
                        session, url, _legacy, _req_headers, request.image_caller,
                    )

                # v276.0: Extract incoming trace context from Prime response
                if _TRACE_HTTP_AVAILABLE and _extract_trace_from_response:
                    try:
                        _extract_trace_from_response(response_headers)
                    except Exception:
                        pass

            latency_ms = (time.time() - start_time) * 1000

            await self._circuit.record_success()

            # Parse OpenAI-compatible response format
            content = ""
            if "choices" in data and len(data["choices"]) > 0:
                choice = data["choices"][0]
                if "message" in choice:
                    content = choice["message"].get("content", "")
                elif "text" in choice:
                    content = choice["text"]
            else:
                # Fallback for non-standard responses
                content = data.get("content", data.get("response", ""))

            # Extract token usage
            usage = data.get("usage", {})
            tokens_used = usage.get("total_tokens", 0)

            # v242.0: Extract model_id from X-Model-Id header (set by GCPModelSwapCoordinator)
            model_id = response_headers.get("X-Model-Id") or data.get("model", "jarvis-prime")

            resp_metadata = data.get("metadata", {})
            resp_metadata["model_id"] = model_id

            return PrimeResponse(
                content=content,
                request_id=request.request_id,
                model=model_id,
                source="local_prime",
                latency_ms=latency_ms,
                tokens_used=tokens_used,
                metadata=resp_metadata,
            )

        except Exception as e:
            await self._circuit.record_failure()
            logger.error(f"[PrimeClient] Request failed: {e}")
            raise

    async def _execute_stream_request(
        self,
        request: PrimeRequest
    ) -> AsyncGenerator[str, None]:
        """Execute a streaming request to Prime.

        Requires Python 3.10+ for correct GeneratorExit propagation through async with.
        """
        if not self._initialized:
            await self.initialize()

        if not await self._circuit.can_execute():
            raise RuntimeError("Circuit breaker is open")

        if self._lifecycle is not None:
            from backend.core.vm_lifecycle_manager import ActivityClass
            async with self._lifecycle.work_slot(
                ActivityClass.MEANINGFUL, description="prime_client.stream_chunks"
            ):
                async with closing_stream(self._do_execute_stream_request(request)) as chunks:
                    async for chunk in chunks:
                        yield chunk
        else:
            async with closing_stream(self._do_execute_stream_request(request)) as chunks:
                async for chunk in chunks:
                    yield chunk

    def _chat_completions_url(self) -> str:
        """J-Prime's OpenAI-compatible chat endpoint -- one for a whole answer
        and for a streamed one."""
        return f"{self._config.base_url}/chat/completions"

    @staticmethod
    def _stream_piece(event: Dict[str, Any]) -> str:
        """The text one server-sent event carries (OpenAI chat-completion
        chunk: ``choices[0].delta.content``; a completion chunk's ``text``).
        An error event raises: it is not something the model said."""
        if event.get("error"):
            raise RuntimeError(f"Prime stream error: {event['error']}")
        choices = event.get("choices") or []
        if not choices:
            return ""
        choice = choices[0]
        delta = choice.get("delta") or {}
        return delta.get("content") or choice.get("text") or ""

    async def _do_execute_stream_request(
        self,
        request: PrimeRequest
    ) -> AsyncGenerator[str, None]:
        """Inner streaming send -- called by _execute_stream_request, wrapped by work_slot.

        The same endpoint and payload as a whole answer, with ``stream`` set;
        the reply arrives as server-sent events (``data: {...}`` lines, then
        ``data: [DONE]``). It used to post to ``/generate/stream`` (no such
        route on J-Prime), read a ``content`` field no chunk carries, and take
        the httpx branch for an aiohttp session -- local streaming had never
        worked (2026-10-15)."""
        try:
            payload = self._build_payload(request)
            payload["stream"] = True
            url = self._chat_completions_url()

            async with _checked(payload, request.image_caller), self._pool.get_session() as session:
                # v276.0: Inject trace context headers for cross-boundary tracing
                _req_headers = {}
                if _TRACE_HTTP_AVAILABLE and _merge_trace_headers:
                    try:
                        _req_headers = _merge_trace_headers(_req_headers)
                    except Exception:
                        pass

                if hasattr(session, "stream"):
                    # httpx: streaming is its own call
                    async with session.stream("POST", url, json=payload,
                                              headers=_req_headers or None) as resp:
                        status = getattr(resp, "status_code", None) or getattr(resp, "status", None)
                        if status != 200:
                            raise RuntimeError(f"Prime returned {status}")
                        self._last_stream_model_id = dict(resp.headers).get("X-Model-Id", "jarvis-prime")
                        lines = resp.aiter_lines()
                        async with closing_stream(self._stream_pieces(lines)) as pieces:
                            async for piece in pieces:
                                yield piece
                else:
                    # aiohttp: the response body is read line by line
                    async with session.post(url, json=payload, headers=_req_headers or None) as resp:
                        if resp.status != 200:
                            text = await resp.text()
                            raise RuntimeError(f"Prime returned {resp.status}: {text}")
                        # v242.1: Extract X-Model-Id from streaming response headers
                        self._last_stream_model_id = dict(resp.headers).get("X-Model-Id", "jarvis-prime")
                        async with closing_stream(self._stream_pieces(resp.content)) as pieces:
                            async for piece in pieces:
                                yield piece

            await self._circuit.record_success()

        except Exception as e:
            await self._circuit.record_failure()
            logger.error(f"[PrimeClient] Stream request failed: {e}")
            raise

    async def _stream_pieces(self, lines: Any) -> AsyncGenerator[str, None]:
        """The text of a server-sent event stream, piece by piece, to [DONE];
        the last piece says why the model stopped (``speech_segments.Ended``,
        text-free: the finish reason the stream reported, "" if none) -- a
        reply cut by its token cap is then closed on a complete sentence by
        whoever voices it. A stream that breaks off has no last piece."""
        from backend.core.speech_segments import Ended

        finish = ""
        async for raw in lines:
            line = (raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)).strip()
            if not line.startswith("data:"):
                continue
            body = line[len("data:"):].strip()
            if body == "[DONE]":
                break
            event = json.loads(body)
            finish = self._stream_finish(event) or finish
            piece = self._stream_piece(event)
            if piece:
                yield piece
        yield Ended(finish)

    @staticmethod
    def _stream_finish(event: Dict[str, Any]) -> str:
        """The finish reason one server-sent event carries ("" until the last)."""
        choices = event.get("choices") if isinstance(event, dict) else None
        if not choices or not isinstance(choices[0], dict):
            return ""
        return str(choices[0].get("finish_reason") or "")

    async def _execute_cloud_fallback(self, request: PrimeRequest) -> PrimeResponse:
        """Execute fallback to cloud Claude API."""
        start_time = time.time()

        try:
            # Import graceful degradation for cloud fallback
            try:
                from backend.core.graceful_degradation import get_degradation, InferenceTarget
                degradation = get_degradation()
            except ImportError:
                degradation = None

            # Try to use existing Claude client
            if self._cloud_client is None:
                try:
                    from anthropic import AsyncAnthropic
                    api_key = os.getenv("ANTHROPIC_API_KEY")
                    if api_key:
                        from backend.core import anthropic_seam
                        self._cloud_client = anthropic_seam.async_client(key=api_key)
                except ImportError:
                    pass

            if self._cloud_client is None:
                raise RuntimeError("Cloud Claude client not available")

            # Build messages for Claude
            messages = []
            if request.context:
                messages.extend(request.context)
            messages.append({"role": "user", "content": request.prompt})

            # Call Claude API — use InteractiveBrainRouter for model selection
            from backend.core.interactive_brain_router import claude_model_for
            response = await self._cloud_client.messages.create(
                model=claude_model_for("heavy"),
                max_tokens=request.max_tokens,
                system=request.system_prompt or "You are JARVIS, an intelligent AI assistant.",
                messages=messages,
            )

            latency_ms = (time.time() - start_time) * 1000

            # Update degradation status if available
            if degradation:
                degradation.update_target_health(
                    InferenceTarget.CLOUD_CLAUDE,
                    degradation._targets[InferenceTarget.CLOUD_CLAUDE].health
                )

            content = response.content[0].text if response.content else ""

            return PrimeResponse(
                content=content,
                request_id=request.request_id,
                model=response.model,
                source="cloud_claude",
                latency_ms=latency_ms,
                tokens_used=response.usage.output_tokens if response.usage else 0,
                fallback_used=True,
                fallback_reason="prime_unavailable",
                metadata={"usage": response.usage.model_dump() if response.usage else {}},
            )

        except Exception as e:
            logger.error(f"[PrimeClient] Cloud fallback failed: {e}")
            raise RuntimeError(f"Both Prime and cloud fallback failed: {e}")

    async def _post_inference(
        self,
        session: Any,
        url: str,
        payload: Dict[str, Any],
        req_headers: Dict[str, str],
        image_caller: str = "",
    ) -> "tuple[Dict[str, Any], Dict[str, Any]]":
        """POST one inference ``payload``; return ``(data, response_headers)``.

        Raises ``RuntimeError`` on a non-200. Handles both aiohttp (async
        context-manager response) and httpx (plain awaitable) session styles —
        the exact behavior the inline block had before, extracted so the
        fail-soft retry in ``_do_execute_request`` can re-issue with a stripped
        body without duplicating the transport logic.

        Each POST is one send to the exits' check (``image_egress``): its
        pictures, if any, leave as *image_caller* or not at all.
        """
        async with _checked(payload, image_caller):
            return await self._posted(session, url, payload, req_headers)

    async def _posted(self, session: Any, url: str, payload: Dict[str, Any],
                      req_headers: Dict[str, str]) -> "tuple[Dict[str, Any], Dict[str, Any]]":
        """The POST itself, aiohttp or httpx (:meth:`_post_inference`)."""
        try:
            async with session.post(
                url, json=payload, headers=req_headers or None,
            ) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    raise RuntimeError(f"Prime returned {resp.status}: {text}")
                data = await resp.json()
                return data, dict(resp.headers)
        except TypeError:
            # Fallback for httpx style (no context manager on response)
            resp = await session.post(url, json=payload, headers=req_headers or None)
            if resp.status_code != 200:
                raise RuntimeError(f"Prime returned {resp.status_code}: {resp.text}")
            return resp.json(), dict(resp.headers)

    def _build_payload(self, request: PrimeRequest) -> Dict[str, Any]:
        """Build request payload for Prime API (OpenAI-compatible format)."""
        # Build messages list in OpenAI format
        messages = []

        # Add system prompt if provided
        if request.system_prompt:
            messages.append({
                "role": "system",
                "content": request.system_prompt
            })

        # Add context as system message if provided
        if request.context:
            context_str = str(request.context) if not isinstance(request.context, str) else request.context
            messages.append({
                "role": "system",
                "content": f"Context: {context_str}"
            })

        # Add the user prompt
        messages.append({
            "role": "user",
            "content": _user_content(request),
        })

        # Task 3: model priority — explicit model_name > task_profile.model > default
        model_id = (
            request.model_name
            or (request.task_profile.model if request.task_profile else None)
            or "jarvis-prime"
        )

        payload = {
            "messages": messages,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
            "model": model_id,
        }

        if request.metadata:
            payload["metadata"] = request.metadata

        # v237.0: Stop sequences for generation control
        if request.stop:
            payload["stop"] = request.stop

        # Task 3: forward task_profile so J-Prime can dispatch the right GGUF
        if request.task_profile is not None:
            payload["task_profile"] = request.task_profile.as_dict()

        # Request-side prefix KV-cache reuse (opt-in, default OFF → legacy body).
        # Merged LAST so the stable(system)→volatile(user) message ordering above
        # is the KV-prefix the resident engine reuses. Metadata-only: never alters
        # prompt SEMANTICS. Empty dict when the master gate is OFF.
        payload.update(_jprime_cache_fields())

        return payload

    def get_status(self) -> Dict[str, Any]:
        """Get current client status."""
        return {
            "status": self._status.value,
            "initialized": self._initialized,
            "last_health_check": self._last_health_check,
            "circuit_breaker": self._circuit.get_state(),
            "config": {
                "base_url": self._config.base_url,
                "pool_size": self._config.pool_size,
                "enable_cloud_fallback": self._config.enable_cloud_fallback,
            },
        }

    @property
    def is_available(self) -> bool:
        """Check if Prime is currently available."""
        return self._status in (PrimeStatus.AVAILABLE, PrimeStatus.DEGRADED)


# =============================================================================
# SINGLETON ACCESS
# =============================================================================

_prime_client: Optional[PrimeClient] = None
_client_lock: Optional[asyncio.Lock] = None  # v90.0: Lazy lock initialization


async def get_prime_client(config: Optional[PrimeClientConfig] = None) -> PrimeClient:
    """
    Get the singleton PrimeClient instance.

    Thread-safe with double-check locking.
    """
    global _prime_client, _client_lock

    if _prime_client is not None and _prime_client._initialized:
        return _prime_client

    # v90.0: Lazy lock creation to avoid "no event loop" errors at module load
    if _client_lock is None:
        _client_lock = asyncio.Lock()

    async with _client_lock:
        if _prime_client is not None and _prime_client._initialized:
            return _prime_client

        _prime_client = PrimeClient(config)
        await _prime_client.initialize()
        return _prime_client


def existing_prime_client() -> Optional[PrimeClient]:
    """The client if one was made, else None: telling it something never creates one."""
    return _prime_client


async def close_prime_client() -> None:
    """Close the singleton client."""
    global _prime_client

    if _prime_client:
        await _prime_client.close()
        _prime_client = None
