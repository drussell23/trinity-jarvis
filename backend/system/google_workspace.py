

"""Google Workspace client: sign-in, Gmail and Google Calendar.

The one Google client JARVIS keeps (operator, 2026-12-19: mail and calendar
only). It was the client half of ``neural_mesh.agents.google_workspace_agent``;
the agent, its keyword intent detector, its computer-use tier and its Docs,
Sheets and contacts actions were deleted with the hardcoded agents.

Users: ``core.personal_accounts`` (mail and calendar for every account, the
``mail_calendar_agent`` actions), ``core.flight_check`` (the pre-flight Google
probe) and ``scripts/google_oauth_setup.py`` (the one-time sign-in).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import ssl
import sys
import tempfile
import threading
import time
from collections import namedtuple
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from backend.core import google_api
from backend.core import portable_fcntl as fcntl
from backend.core.optional_dependencies import note_missing

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

_TOKEN_REFRESH_FLIGHTS: Dict[str, asyncio.Task] = {}

_TOKEN_REFRESH_FLIGHTS_LOCK: Optional[asyncio.Lock] = None


@dataclass
class CircuitState:
    """State for a single API circuit breaker."""
    failures: int = 0
    successes_since_half_open: int = 0
    last_failure_time: float = 0.0
    state: str = "closed"  # closed, open, half_open
    consecutive_successes: int = 0


class AuthState(str, Enum):
    """Authentication state for Google Workspace client.

    5-state machine with visual fallback support:

        UNAUTHENTICATED ──(credentials_loaded)──> AUTHENTICATED
        AUTHENTICATED ──(token_expired)──> REFRESHING
        REFRESHING ──(refresh_success)──> AUTHENTICATED
        REFRESHING ──(permanent_failure)──> DEGRADED_VISUAL
        DEGRADED_VISUAL ──(write_action)──> NEEDS_REAUTH_GUIDED
        DEGRADED_VISUAL ──(api_probe_success)──> AUTHENTICATED
        NEEDS_REAUTH_GUIDED ──(token_healed)──> UNAUTHENTICATED
    """
    UNAUTHENTICATED = "unauthenticated"
    AUTHENTICATED = "authenticated"
    REFRESHING = "refreshing"
    DEGRADED_VISUAL = "degraded_visual"
    NEEDS_REAUTH_GUIDED = "needs_reauth_guided"
    # Legacy alias — existing code using AuthState.NEEDS_REAUTH continues to work
    NEEDS_REAUTH = "needs_reauth_guided"


AuthTransition = namedtuple(
    "AuthTransition", ["from_state", "event", "to_state", "reason_code"]
)

_AUTH_TRANSITIONS = [
    AuthTransition("unauthenticated", "credentials_loaded", "authenticated", "auth_healthy"),
    AuthTransition("unauthenticated", "permanent_failure", "needs_reauth_guided", "auth_guided_recovery"),
    AuthTransition("authenticated", "token_expired", "refreshing", "auth_refreshing"),
    AuthTransition("authenticated", "permanent_failure", "degraded_visual", "auth_refresh_permanent_fail"),
    AuthTransition("refreshing", "refresh_success", "authenticated", "auth_healthy"),
    AuthTransition("refreshing", "transient_failure", "refreshing", "auth_refresh_transient_fail"),
    AuthTransition("refreshing", "permanent_failure", "degraded_visual", "auth_refresh_permanent_fail"),
    AuthTransition("degraded_visual", "write_action", "needs_reauth_guided", "auth_guided_recovery"),
    AuthTransition("degraded_visual", "api_probe_success", "authenticated", "auth_auto_healed"),
    AuthTransition("degraded_visual", "credentials_loaded", "authenticated", "auth_healthy"),
    AuthTransition("degraded_visual", "permanent_failure", "needs_reauth_guided", "auth_guided_recovery"),
    AuthTransition("needs_reauth_guided", "token_healed", "unauthenticated", "auth_auto_healed"),
    AuthTransition("needs_reauth_guided", "credentials_loaded", "authenticated", "auth_healthy"),
    AuthTransition("needs_reauth_guided", "permanent_failure", "needs_reauth_guided", "auth_guided_recovery"),
]


#: The sign-in states in which no API call is attempted.
_NO_API_STATES = frozenset({AuthState.NEEDS_REAUTH, AuthState.NEEDS_REAUTH_GUIDED, AuthState.DEGRADED_VISUAL})


class TokenHealthStatus(str, Enum):
    """Token file health status (file-parse-only, no network)."""
    HEALTHY = "healthy"
    EXPIRED_REFRESHABLE = "expired_refreshable"
    PERMANENTLY_INVALID = "permanently_invalid"
    MISSING = "missing"
    CORRUPT = "corrupt"


class PerAPICircuitBreaker:
    """
    Per-API circuit breaker with adaptive recovery.

    Each Google API (Gmail, Calendar, Drive, Sheets) has its own circuit breaker,
    allowing failures in one API not to affect others.

    States:
    - closed: Normal operation, requests flow through
    - open: Too many failures, requests fail fast
    - half_open: Testing if API has recovered

    Features:
    - Exponential backoff with jitter
    - Adaptive failure threshold based on recent success rate
    - Automatic recovery detection
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        half_open_max_calls: int = 3,
    ):
        self._circuits: Dict[str, CircuitState] = {}
        self._failure_threshold = failure_threshold
        self._recovery_timeout = recovery_timeout
        self._half_open_max_calls = half_open_max_calls
        self._lock = asyncio.Lock()

    def _get_circuit(self, api_name: str) -> CircuitState:
        """Get or create circuit for an API."""
        if api_name not in self._circuits:
            self._circuits[api_name] = CircuitState()
        return self._circuits[api_name]

    async def can_execute(self, api_name: str) -> bool:
        """Check if a request can be executed for this API."""
        async with self._lock:
            circuit = self._get_circuit(api_name)
            current_time = asyncio.get_event_loop().time()

            if circuit.state == "closed":
                return True

            elif circuit.state == "open":
                # Check if recovery timeout has elapsed
                if current_time - circuit.last_failure_time >= self._recovery_timeout:
                    circuit.state = "half_open"
                    circuit.successes_since_half_open = 0
                    logger.info(f"[CircuitBreaker] {api_name}: open → half_open")
                    return True
                return False

            elif circuit.state == "half_open":
                # Allow limited requests to test recovery
                return circuit.successes_since_half_open < self._half_open_max_calls

            return True

    async def record_success(self, api_name: str) -> None:
        """Record a successful API call."""
        async with self._lock:
            circuit = self._get_circuit(api_name)
            circuit.consecutive_successes += 1

            if circuit.state == "half_open":
                circuit.successes_since_half_open += 1
                if circuit.successes_since_half_open >= self._half_open_max_calls:
                    circuit.state = "closed"
                    circuit.failures = 0
                    logger.info(f"[CircuitBreaker] {api_name}: half_open → closed (recovered)")

            elif circuit.state == "closed":
                # Reset failure count on success
                circuit.failures = max(0, circuit.failures - 1)

    async def record_failure(self, api_name: str) -> None:
        """Record a failed API call."""
        async with self._lock:
            circuit = self._get_circuit(api_name)
            circuit.failures += 1
            circuit.consecutive_successes = 0
            circuit.last_failure_time = asyncio.get_event_loop().time()

            if circuit.state == "half_open":
                # Failure during half-open goes back to open
                circuit.state = "open"
                logger.warning(f"[CircuitBreaker] {api_name}: half_open → open (still failing)")

            elif circuit.state == "closed" and circuit.failures >= self._failure_threshold:
                circuit.state = "open"
                logger.warning(f"[CircuitBreaker] {api_name}: closed → open (threshold reached)")

    def get_status(self) -> Dict[str, Dict[str, Any]]:
        """Get status of all circuits."""
        return {
            api_name: {
                "state": circuit.state,
                "failures": circuit.failures,
                "consecutive_successes": circuit.consecutive_successes,
            }
            for api_name, circuit in self._circuits.items()
        }


_api_circuit_breaker: Optional[PerAPICircuitBreaker] = None


def get_api_circuit_breaker() -> PerAPICircuitBreaker:
    """Get the global per-API circuit breaker instance."""
    global _api_circuit_breaker
    if _api_circuit_breaker is None:
        _api_circuit_breaker = PerAPICircuitBreaker()
    return _api_circuit_breaker


GOOGLE_API_AVAILABLE = google_api.AVAILABLE

if not GOOGLE_API_AVAILABLE:
    note_missing("google-api-python-client", "Gmail / Google Calendar", install=google_api.INSTALL)


def resolve_day(value: Optional[str], today: Optional[date] = None) -> date:
    """The calendar day a request names.

    An ISO date is what the Mind gives (the workspace detector asks for one,
    told today's date). The day words are the reflex when it could not
    answer: today, tomorrow, yesterday, and a weekday name -- this host's
    own (``calendar.day_name``) -- meaning its next occurrence, today
    included. Anything else is today, said in the log rather than silently.
    """
    import calendar

    today = today or date.today()
    text = (value or "").strip().lower()
    if not text or text == "today":
        return today
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    relative = {"tomorrow": 1, "yesterday": -1}
    if text in relative:
        return today + timedelta(days=relative[text])
    weekdays = [name.lower() for name in calendar.day_name]
    if text in weekdays:
        return today + timedelta(days=(weekdays.index(text) - today.weekday()) % 7)
    logger.info("[GoogleWorkspace] day %r not understood; using today", value)
    return today


def event_meeting(event: Dict[str, Any]) -> Dict[str, Any]:
    """Where an event is held online: ``meeting_platform`` and
    ``meeting_link`` (both "" when it is not).

    The calendar names the platform itself when the meeting was attached as
    a conference (``conferenceData.conferenceSolution.name``: "Google Meet",
    "Microsoft Teams Meeting", an add-on's own name) with its video entry
    point. An invite pasted from elsewhere carries only a link, in the
    location; its host is then what names the platform -- the composer says
    it in words. Only ``hangoutLink`` was kept before: a Teams event lost its
    link, and nothing said what kind of meeting anything was.
    """
    import re
    from urllib.parse import urlparse

    conference = event.get("conferenceData") or {}
    platform = str((conference.get("conferenceSolution") or {}).get("name") or "")
    video = [p.get("uri") for p in conference.get("entryPoints") or []
             if p.get("entryPointType") == "video" and p.get("uri")]
    link = video[0] if video else str(event.get("hangoutLink") or "")
    if not link:
        found = re.search(r"https?://\S+", str(event.get("location") or ""))
        link = found.group(0).rstrip(".,;)") if found else ""
    if link and not platform:
        platform = urlparse(link).hostname or ""
    return {"meeting_platform": platform, "meeting_link": link}


def local_day_window(day: date, days: int = 1) -> Tuple[datetime, datetime]:
    """Local midnight of *day* to local midnight *days* later, as aware
    datetimes -- each with the offset the host's zone has on that date, so a
    window across a daylight-saving change is still whole days."""
    start = datetime.combine(day, datetime.min.time()).astimezone()
    end = datetime.combine(day + timedelta(days=max(1, int(days))), datetime.min.time()).astimezone()
    return start, end


def _oauth_setup_command() -> str:
    """The command that connects Google: this checkout's setup script, run
    by the interpreter JARVIS itself runs on (not a bare ``python3``, which
    on Windows is not the JARVIS environment). One definition, used by
    every message that tells the user how to connect."""
    import shlex
    script = Path(__file__).resolve().parents[2] / "scripts" / "google_oauth_setup.py"
    if os.name == "nt":
        return f'& "{sys.executable}" "{script}"'
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"


OAUTH_SETUP_COMMAND = _oauth_setup_command()


async def verify_workspace(client: Any) -> List[Tuple[str, bool, str]]:
    """Read once through each service with *client*'s sign-in:
    ``(service, ok, what was read or why not)``, the services read
    concurrently. The one verification for the sign-in script and the
    pre-flight checklist (backend/core/flight_check)."""
    checks = (
        ("Gmail", client.fetch_unread_emails(limit=5),
         lambda r: f"{r.get('count', len(r.get('emails', [])))} unread"),
        ("Calendar", client.get_calendar_events(days=1),
         lambda r: f"{len(r.get('events', []))} event(s) today"),
    )
    results = await asyncio.gather(*(call for _, call, _ in checks), return_exceptions=True)
    verified: List[Tuple[str, bool, str]] = []
    for (name, _, describe), result in zip(checks, results):
        if isinstance(result, BaseException):
            verified.append((name, False, f"{type(result).__name__}: {result}"))
        elif isinstance(result, dict) and result.get("error"):
            verified.append((name, False, str(result["error"])))
        else:
            verified.append((name, True, describe(result if isinstance(result, dict) else {})))
    return verified


GOOGLE_WORKSPACE_SCOPES = [
    # Gmail
    'https://www.googleapis.com/auth/gmail.readonly',
    'https://www.googleapis.com/auth/gmail.send',
    'https://www.googleapis.com/auth/gmail.compose',
    'https://www.googleapis.com/auth/gmail.modify',
    # Calendar
    'https://www.googleapis.com/auth/calendar.readonly',
    'https://www.googleapis.com/auth/calendar.events',
    # Drive (for attachments)
    'https://www.googleapis.com/auth/drive.file',
    # Contacts
    'https://www.googleapis.com/auth/contacts.readonly',
]

_TOKEN_LOCK_TIMEOUT = float(os.environ.get("JARVIS_GWS_TOKEN_LOCK_TIMEOUT", "5.0"))

_AUTH_NETWORK_TIMEOUT = float(os.environ.get("JARVIS_GWS_AUTH_NETWORK_TIMEOUT", "8.0"))

_AUTH_PROBE_BACKOFF_SECONDS = float(os.environ.get("JARVIS_GWS_AUTH_PROBE_BACKOFF_SECONDS", "30.0"))

_TOKEN_EXPIRY_SKEW_SECONDS = float(os.environ.get("JARVIS_GWS_TOKEN_EXPIRY_SKEW_SECONDS", "60.0"))

_PERMANENT_FAILURE_PATTERNS = frozenset({
    "invalid_grant",
    "Token has been expired or revoked",
    "Token has been revoked",
    "invalid_client",
    "unauthorized_client",
    "access_denied",
})

_AUTH_ERROR_MESSAGES = {
    "invalid_grant": "OAuth token revoked or expired",
    "invalid_client": "OAuth client credentials invalid",
    "unauthorized_client": "OAuth client not authorized for this scope",
    "access_denied": "Access denied by Google",
}

_SCOPE_SUPERSETS: Dict[str, Set[str]] = {
    "https://mail.google.com/": {
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.compose",
        "https://www.googleapis.com/auth/gmail.modify",
    },
    "https://www.googleapis.com/auth/calendar": {
        "https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/calendar.events",
    },
    "https://www.googleapis.com/auth/contacts": {
        "https://www.googleapis.com/auth/contacts.readonly",
    },
    "https://www.googleapis.com/auth/drive": {
        "https://www.googleapis.com/auth/drive.file",
    },
}


def _get_token_refresh_flights_lock() -> asyncio.Lock:
    """Lazy async guard for account-scoped refresh single-flight registry."""
    global _TOKEN_REFRESH_FLIGHTS_LOCK
    if _TOKEN_REFRESH_FLIGHTS_LOCK is None:
        _TOKEN_REFRESH_FLIGHTS_LOCK = asyncio.Lock()
    return _TOKEN_REFRESH_FLIGHTS_LOCK


@dataclass
class GoogleWorkspaceConfig:
    """Where the Google sign-in is kept, and the client's limits."""
    credentials_path: str = field(
        default_factory=lambda: os.getenv(
            'GOOGLE_CREDENTIALS_PATH',
            str(_state_dirs().data_dir / 'google_credentials.json')
        )
    )
    token_path: str = field(
        default_factory=lambda: os.getenv(
            'GOOGLE_TOKEN_PATH',
            str(_state_dirs().data_dir / 'google_workspace_token.json')
        )
    )
    max_email_body_preview: int = 500
    default_event_duration_minutes: int = 60
    cache_ttl_seconds: float = 300.0  # 5 minutes
    operation_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("JARVIS_GOOGLE_OPERATION_TIMEOUT", "15.0"))
    )
    oauth_interactive_auth: bool = field(
        default_factory=lambda: os.getenv(
            "JARVIS_GOOGLE_INTERACTIVE_AUTH", "false"
        ).lower() in {"1", "true", "yes"}
    )


_SHARED_CLIENT: Optional["GoogleWorkspaceClient"] = None


def shared_workspace_client(config: Optional[GoogleWorkspaceConfig] = None) -> "GoogleWorkspaceClient":
    """The process's ONE Google API client: one token, one refresh, one set of
    circuit breakers for every caller (this agent, core.personal_accounts).
    Two clients refreshed and rewrote the same token file independently."""
    global _SHARED_CLIENT
    if _SHARED_CLIENT is None:
        _SHARED_CLIENT = GoogleWorkspaceClient(config)
    return _SHARED_CLIENT


class GoogleWorkspaceClient:
    """
    Async-compatible client for Google Workspace APIs.

    Handles authentication and provides methods for:
    - Gmail operations
    - Calendar operations
    - Contacts operations

    v3.1 Enhancements:
    - Proactive OAuth token refresh
    - Token expiration monitoring
    - Automatic retry with fresh token on 401
    """

    def __init__(self, config: Optional[GoogleWorkspaceConfig] = None):
        """Initialize the Google Workspace client."""
        self.config = config or GoogleWorkspaceConfig()
        self._creds: Optional[Any] = None
        self._gmail_service = None
        self._calendar_service = None
        self._people_service = None
        self._authenticated = False
        self._lock = asyncio.Lock()
        self._cache: Dict[str, Tuple[Any, float]] = {}
        self._token_refresh_buffer = 300  # Refresh 5 minutes before expiry
        self._last_token_check = 0.0
        self._init_auth_state()

    def _init_auth_state(self) -> None:
        """The sign-in's state machine, its counters and its locks."""
        self._auth_state: AuthState = AuthState.UNAUTHENTICATED
        self._token_health: TokenHealthStatus = TokenHealthStatus.MISSING
        self._last_auth_failure_reason: Optional[str] = None
        self._token_file_lock: threading.RLock = threading.RLock()
        self._token_mtime: Optional[float] = None

        # Auth observability counters
        self._auth_permanent_fail_total: int = 0
        self._auth_transient_fail_total: int = 0
        self._auth_autoheal_total: int = 0
        self._token_backup_fail_total: int = 0

        # v_autonomy: Auth state machine v2
        self._auth_transition_lock = asyncio.Lock()
        self._auth_transition_sync_lock = threading.RLock()
        self._auth_transition_counts: Dict[str, int] = {}
        self._refresh_attempts = 0
        self._max_refresh_attempts = int(os.getenv("JARVIS_AUTH_MAX_REFRESH_ATTEMPTS", "3"))
        self._auth_probe_count = 0
        self._auth_probe_max = int(os.getenv("JARVIS_AUTH_PROBE_MAX", "30"))
        self._last_auth_probe: float = 0.0
        self._auth_probe_backoff_seconds = _AUTH_PROBE_BACKOFF_SECONDS

    def _token_lock_name(self) -> str:
        """Account-scoped token lock name derived from the token path."""
        token_path = os.path.abspath(self.config.token_path)
        digest = hashlib.sha256(token_path.encode("utf-8")).hexdigest()[:16]
        return f"google-workspace-token-{digest}"

    @contextmanager
    def _acquire_token_file_lock_sync(
        self,
        *,
        timeout_s: Optional[float] = None,
        assume_locked: bool = False,
    ):
        """Acquire thread-local and cross-process token lock for file mutation."""
        if assume_locked:
            yield None
            return

        timeout_s = _TOKEN_LOCK_TIMEOUT if timeout_s is None else max(0.1, float(timeout_s))
        deadline = time.monotonic() + timeout_s
        token_dir = os.path.dirname(self.config.token_path) or "."
        os.makedirs(token_dir, exist_ok=True)
        lock_path = f"{self.config.token_path}.lock"

        with self._token_file_lock:
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"Timed out acquiring token lock for {self.config.token_path}"
                            )
                        time.sleep(0.05)
                yield fd
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                os.close(fd)

    def _normalize_scopes(self, raw_scopes: Any) -> Set[str]:
        """Normalize a scope payload to a comparable effective scope set."""
        if raw_scopes is None:
            return set()
        if isinstance(raw_scopes, str):
            scopes = {scope.strip() for scope in raw_scopes.split() if scope.strip()}
        elif isinstance(raw_scopes, (list, tuple, set, frozenset)):
            scopes = {str(scope).strip() for scope in raw_scopes if str(scope).strip()}
        else:
            return set()

        effective = set(scopes)
        for scope in list(scopes):
            effective.update(_SCOPE_SUPERSETS.get(scope, set()))
        return effective

    def _missing_required_scopes(self, raw_scopes: Any) -> Set[str]:
        """Return required scopes that are not satisfied by the granted set."""
        effective = self._normalize_scopes(raw_scopes)
        if not effective:
            return set(GOOGLE_WORKSPACE_SCOPES)
        return {scope for scope in GOOGLE_WORKSPACE_SCOPES if scope not in effective}

    def _validate_current_credentials_scopes(self) -> Tuple[bool, Optional[str]]:
        """Validate that the in-memory credentials cover all required scopes."""
        if not self._creds:
            return False, "OAuth credentials are missing"

        granted_scopes = getattr(self._creds, "granted_scopes", None)
        if not granted_scopes:
            granted_scopes = getattr(self._creds, "scopes", None)

        missing_scopes = self._missing_required_scopes(granted_scopes)
        if missing_scopes:
            return (
                False,
                "OAuth token missing required scopes: "
                + ", ".join(sorted(missing_scopes)[:4]),
            )
        return True, None

    def _credentials_need_refresh(self, creds: Optional[Any] = None) -> bool:
        """Check whether credentials are expired or inside the refresh window."""
        creds = creds or self._creds
        if creds is None:
            return True

        if getattr(creds, "expired", False):
            return True

        expiry = getattr(creds, "expiry", None)
        if not expiry:
            return True

        try:
            from datetime import timezone

            expiry_ts = expiry.replace(tzinfo=timezone.utc).timestamp()
            time_until_expiry = expiry_ts - time.time()
            refresh_threshold = self._token_refresh_buffer + _TOKEN_EXPIRY_SKEW_SECONDS
            return time_until_expiry <= refresh_threshold
        except Exception:
            return True

    def _persist_credentials_sync(self, *, assume_locked: bool = False) -> bool:
        """Persist OAuth credentials with fsync + atomic rename."""
        if not self._creds:
            return False

        token_dir = os.path.dirname(self.config.token_path) or "."
        os.makedirs(token_dir, exist_ok=True)
        payload = self._creds.to_json()

        with self._acquire_token_file_lock_sync(assume_locked=assume_locked):
            self._replace_token_file(token_dir, payload)
            self._token_mtime = os.path.getmtime(self.config.token_path)
            self._token_health = self._check_token_health()
            return self._token_health not in {
                TokenHealthStatus.CORRUPT,
                TokenHealthStatus.PERMANENTLY_INVALID,
            }

    def _replace_token_file(self, token_dir: str, payload: str) -> None:
        """*payload* as the token file, whole or not at all."""
        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(
                prefix=f"{Path(self.config.token_path).name}.",
                suffix=".tmp",
                dir=token_dir,
                text=True,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.config.token_path)
            self._sync_directory(token_dir)
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except FileNotFoundError:
                    pass

    @staticmethod
    def _sync_directory(path: str) -> None:
        """The rename itself on disk, where directories can be opened."""
        try:
            dir_fd = os.open(path, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    def _load_credentials_from_disk_sync(
        self,
        *,
        require_fresh: bool = False,
        assume_locked: bool = False,
    ) -> bool:
        """Load credentials from disk if available and scope-compatible."""
        if not GOOGLE_API_AVAILABLE or not os.path.exists(self.config.token_path):
            return False

        with self._acquire_token_file_lock_sync(assume_locked=assume_locked):
            try:
                file_mtime = os.path.getmtime(self.config.token_path)
            except OSError:
                return False

            if require_fresh and self._token_mtime is not None and file_mtime <= self._token_mtime:
                return False

            try:
                creds = google_api.libs().credentials.Credentials.from_authorized_user_file(
                    self.config.token_path,
                    GOOGLE_WORKSPACE_SCOPES,
                )
            except Exception:
                return False

            granted_scopes = getattr(creds, "granted_scopes", None) or getattr(creds, "scopes", None)
            if self._missing_required_scopes(granted_scopes):
                return False

            self._creds = creds
            self._token_mtime = file_mtime
            self._token_health = self._check_token_health()
            return True

    async def _run_refresh_singleflight(self, refresh_coro: Callable[[], Any]) -> bool:
        """Coalesce concurrent refresh attempts for the same account."""
        refresh_key = self._token_lock_name()
        guard = _get_token_refresh_flights_lock()
        owner = False

        async with guard:
            task = _TOKEN_REFRESH_FLIGHTS.get(refresh_key)
            if task is None or task.done():
                task = asyncio.create_task(refresh_coro())
                _TOKEN_REFRESH_FLIGHTS[refresh_key] = task
                owner = True

        try:
            return bool(await task)
        finally:
            if owner:
                async with guard:
                    current = _TOKEN_REFRESH_FLIGHTS.get(refresh_key)
                    if current is task:
                        _TOKEN_REFRESH_FLIGHTS.pop(refresh_key, None)

    async def _mark_permanent_auth_failure_async(
        self,
        reason: str,
        *,
        clear_credentials: bool = True,
        backup_stale_token: bool = True,
    ) -> None:
        """Drive permanent auth failure through the transition engine."""
        if backup_stale_token:
            self._backup_stale_token()
        await self._handle_auth_event("permanent_failure")
        self._last_auth_failure_reason = reason
        self._auth_permanent_fail_total += 1
        if clear_credentials:
            self._clear_all_credentials()

    def _mark_permanent_auth_failure_sync(
        self,
        reason: str,
        *,
        clear_credentials: bool = True,
        backup_stale_token: bool = True,
    ) -> None:
        """Synchronous permanent failure helper for auth code running in threads."""
        if backup_stale_token:
            self._backup_stale_token()
        self._handle_auth_event_sync("permanent_failure")
        self._last_auth_failure_reason = reason
        self._auth_permanent_fail_total += 1
        if clear_credentials:
            self._clear_all_credentials()

    async def _ensure_valid_token(self) -> bool:
        """Is the token valid, refreshed first if it is about to expire?
        Asked before each API operation."""
        if self._auth_state in {AuthState.NEEDS_REAUTH, AuthState.NEEDS_REAUTH_GUIDED}:
            if not self._healed_on_disk():
                return False

        if self._auth_state == AuthState.DEGRADED_VISUAL:
            probed = await self._probe_degraded()
            if probed is not None:
                return probed

        if not self._creds:
            return False

        # v291.2: a token validated within the last 30s in a healthy state is
        # not validated again: _ensure_authenticated() and _execute_with_retry()
        # ask 0-100ms apart.
        now = time.monotonic()
        if (
            self._last_token_check > 0
            and (now - self._last_token_check) < 30.0
            and self._auth_state not in _NO_API_STATES
        ):
            return True

        try:
            return await self._validated_or_refreshed(now)
        except Exception as e:
            logger.warning("Token check failed: %s", e)
            if self._is_permanent_auth_failure(e):
                await self._mark_permanent_auth_failure_async(
                    self._sanitize_auth_error(e),
                    backup_stale_token=False,
                )
            return False  # Don't proceed with unknown token state

    def _healed_on_disk(self) -> bool:
        """Was the dead token file replaced by a valid one (a new sign-in)
        since it was read? The auth state is reset when it was."""
        try:
            current_mtime = os.path.getmtime(self.config.token_path)
            if self._token_mtime is None or current_mtime <= self._token_mtime:
                return False
            new_health = self._check_token_health()
            if new_health not in (TokenHealthStatus.HEALTHY, TokenHealthStatus.EXPIRED_REFRESHABLE):
                logger.warning(
                    "Token file changed but still invalid (%s) — staying in NEEDS_REAUTH",
                    new_health,
                )
                self._token_mtime = current_mtime
                return False
            logger.info(
                "Token file changed on disk (mtime %s->%s) and passes validation "
                "— resetting auth state",
                self._token_mtime, current_mtime,
            )
            self.reset_auth_state()
            self._token_mtime = current_mtime
            self._auth_autoheal_total += 1
            return True
        except OSError:
            return False

    async def _probe_degraded(self) -> Optional[bool]:
        """Try the token on disk again, spaced out and a bounded number of
        times. None: a token was loaded that still has to be refreshed."""
        now = time.monotonic()
        if self._auth_probe_count >= self._auth_probe_max:
            return False
        if (now - self._last_auth_probe) < self._auth_probe_backoff_seconds:
            return False
        self._last_auth_probe = now
        self._auth_probe_count += 1

        if not self._load_credentials_from_disk_sync(require_fresh=True):
            return False
        if self._credentials_need_refresh():
            return None
        await self._handle_auth_event("api_probe_success")
        self._auth_autoheal_total += 1
        return True

    async def _validated_or_refreshed(self, now: float) -> bool:
        """The token's scopes checked, and the token refreshed if it expired."""
        scopes_valid, scope_reason = self._validate_current_credentials_scopes()
        if not scopes_valid:
            await self._mark_permanent_auth_failure_async(
                scope_reason or "OAuth token missing required scopes"
            )
            return False

        if self._credentials_need_refresh():
            logger.info("[GoogleWorkspaceClient] Token expired, refreshing...")
            if not await self._refresh_token():
                return False
        self._last_token_check = now
        return True

    async def _refresh_token(self) -> bool:
        """Refresh the OAuth token: one refresh for callers that arrive together."""
        return await self._run_refresh_singleflight(self._refresh_once)

    async def _refresh_once(self) -> bool:
        async with self._lock:
            try:
                if not self._creds or not hasattr(self._creds, 'refresh'):
                    return False
                if self._auth_state == AuthState.AUTHENTICATED:
                    await self._handle_auth_event("token_expired")
                outcome, detail = await asyncio.wait_for(
                    asyncio.get_event_loop().run_in_executor(None, self._refresh_and_persist_sync),
                    timeout=_AUTH_NETWORK_TIMEOUT,
                )
                return await self._settle_refresh(outcome, detail)
            except asyncio.TimeoutError:
                logger.warning(
                    "[GoogleWorkspaceClient] _refresh_token() timed out after %.1fs "
                    "(network issue, not permanent auth failure)",
                    _AUTH_NETWORK_TIMEOUT,
                )
                await self._note_transient_failure()
            except Exception as e:
                if self._is_permanent_auth_failure(e):
                    reason = self._sanitize_auth_error(e)
                    logger.error("[GoogleWorkspaceClient] Permanent failure in token refresh: %s", reason)
                    await self._mark_permanent_auth_failure_async(reason)
                else:
                    logger.error("Token refresh failed (transient): %s", e)
                    await self._note_transient_failure()
            return False

    async def _note_transient_failure(self) -> None:
        await self._handle_auth_event("transient_failure")
        self._auth_transient_fail_total += 1

    def _refresh_and_persist_sync(self) -> Tuple[str, Optional[str]]:
        """``(outcome, why)`` of one refresh, under the token file's lock: a
        token another process refreshed meanwhile is read, not refreshed again."""
        with self._acquire_token_file_lock_sync():
            if self._load_credentials_from_disk_sync(
                require_fresh=True,
                assume_locked=True,
            ) and not self._credentials_need_refresh():
                return "reloaded", None

            self._creds.refresh(google_api.libs().requests.Request())
            scopes_valid, scope_reason = self._validate_current_credentials_scopes()
            if not scopes_valid:
                return "permanent_failure", scope_reason
            if not self._persist_credentials_sync(assume_locked=True):
                return "transient_failure", "Failed to persist refreshed OAuth token"
            return "refresh_success", None

    async def _settle_refresh(self, outcome: str, detail: Optional[str]) -> bool:
        """The services and the auth state after a refresh that ended in *outcome*."""
        if outcome in {"refresh_success", "reloaded"}:
            logger.info("[GoogleWorkspaceClient] Token refreshed successfully")
            await self._rebuild_services()
            if self._auth_state == AuthState.DEGRADED_VISUAL:
                await self._handle_auth_event("api_probe_success")
            else:
                await self._handle_auth_event("refresh_success")
            self._token_health = self._check_token_health()
            return True

        if outcome == "permanent_failure":
            await self._mark_permanent_auth_failure_async(
                detail or "OAuth refresh failed permanently",
                clear_credentials=False,
                backup_stale_token=False,
            )
            return False

        await self._note_transient_failure()
        self._last_auth_failure_reason = detail
        return False

    async def _rebuild_services(self) -> None:
        """Rebuild Google API services with fresh credentials."""
        try:
            loop = asyncio.get_event_loop()

            def build_services():
                if GOOGLE_API_AVAILABLE:
                    self._gmail_service = google_api.libs().discovery.build('gmail', 'v1', credentials=self._creds)
                    self._calendar_service = google_api.libs().discovery.build('calendar', 'v3', credentials=self._creds)
                    self._people_service = google_api.libs().discovery.build('people', 'v1', credentials=self._creds)

            await loop.run_in_executor(None, build_services)

        except Exception as e:
            logger.warning(f"Service rebuild failed: {e}")

    # =========================================================================
    # Auth Recovery — Classifier, Backup, Health Check (Steps 4-6)
    # =========================================================================

    def _is_permanent_auth_failure(self, exc: Exception) -> bool:
        """Classify whether an auth exception is permanent (needs re-auth) or transient.

        Classification priority (most reliable first):
        1. Typed exception: isinstance(exc, RefreshError) with invalid_grant
        2. Structured error payload: check exc.args for error codes
        3. Message pattern fallback: _PERMANENT_FAILURE_PATTERNS string matching
        """
        # Timeouts, connection errors, 5xx are always transient
        if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
            return False
        if isinstance(exc, asyncio.TimeoutError):
            return False

        # Typed RefreshError check
        if isinstance(exc, google_api.refresh_error()):
            # Check args for structured error payload
            for arg in exc.args:
                arg_str = str(arg).lower()
                if any(p in arg_str for p in _PERMANENT_FAILURE_PATTERNS):
                    return True
            # RefreshError without recognized pattern — treat as permanent conservatively
            return True

        # String pattern fallback for other exception types
        error_str = str(exc).lower()
        # 5xx server errors are transient
        for code in ("500", "502", "503", "504"):
            if code in error_str:
                return False
        return any(p in error_str for p in _PERMANENT_FAILURE_PATTERNS)

    def _sanitize_auth_error(self, exc: Exception) -> str:
        """Map raw exception to a safe, user-presentable string."""
        error_str = str(exc).lower()
        for pattern, message in _AUTH_ERROR_MESSAGES.items():
            if pattern in error_str:
                return message
        return f"Authentication failed ({type(exc).__name__})"

    def _backup_stale_token(self, *, assume_locked: bool = False) -> Optional[str]:
        """Atomically back up a stale token file. Returns backup path or None."""
        token_path = self.config.token_path
        with self._acquire_token_file_lock_sync(assume_locked=assume_locked):
            if not os.path.exists(token_path):
                return None

            ts = int(time.time())
            backup_path = f"{token_path}.backup.{ts}"

            # Handle filename collision
            counter = 0
            while os.path.exists(backup_path):
                counter += 1
                backup_path = f"{token_path}.backup.{ts}.{counter}"

            try:
                os.replace(token_path, backup_path)
                logger.info("[GoogleWorkspaceClient] Stale token backed up to %s", backup_path)
                return backup_path
            except OSError as e:
                logger.warning("[GoogleWorkspaceClient] Token backup failed: %s", e)
                self._token_backup_fail_total += 1
                return None

    def _check_token_health(self) -> TokenHealthStatus:
        """File-parse-only token validation (no network calls).

        Required schema fields: token, refresh_token, client_id, client_secret.
        Optional: expiry (ISO format).
        """
        try:
            with open(self.config.token_path, 'r') as f:
                data = json.load(f)
        except FileNotFoundError:
            return TokenHealthStatus.MISSING
        except (json.JSONDecodeError, ValueError):
            return TokenHealthStatus.CORRUPT

        required = ("refresh_token", "token", "client_id", "client_secret")
        if not isinstance(data, dict) or not all(data.get(name) for name in required):
            return TokenHealthStatus.CORRUPT

        granted_scopes = data.get("scopes")
        if granted_scopes is None:
            granted_scopes = data.get("scope")
        if self._missing_required_scopes(granted_scopes):
            return TokenHealthStatus.PERMANENTLY_INVALID
        return self._expiry_health(data.get("expiry"))

    @staticmethod
    def _expiry_health(expiry_str: Any) -> TokenHealthStatus:
        """Healthy only with an expiry that is read and still ahead: none, or
        one that cannot be read, counts as expired but refreshable."""
        if not expiry_str:
            return TokenHealthStatus.EXPIRED_REFRESHABLE
        try:
            expiry = datetime.fromisoformat(expiry_str.replace("Z", "+00:00"))
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            if expiry > datetime.now(timezone.utc) + timedelta(seconds=_TOKEN_EXPIRY_SKEW_SECONDS):
                return TokenHealthStatus.HEALTHY
        except (ValueError, TypeError):
            pass
        return TokenHealthStatus.EXPIRED_REFRESHABLE

    def _clear_all_credentials(self) -> None:
        """Null out all credential and service objects on permanent failure."""
        self._creds = None
        self._gmail_service = None
        self._calendar_service = None
        self._people_service = None
        self._authenticated = False

    async def _execute_with_retry(
        self,
        operation: Callable[[], Any],
        api_name: str = "google_api",
        timeout: Optional[float] = None,
    ) -> Any:
        """Run one API operation behind its circuit breaker, retried once
        after a token refresh (401) or a transport error. A dead sign-in fails
        at entry, and a permanent auth error is never retried."""
        if self._auth_state in _NO_API_STATES:
            raise RuntimeError(
                f"Google auth permanently failed: {self._last_auth_failure_reason}. "
                + "Re-run: " + OAUTH_SETUP_COMMAND
            )
        circuit_breaker = get_api_circuit_breaker()
        if not await circuit_breaker.can_execute(api_name):
            raise RuntimeError(f"Circuit breaker open for {api_name}")

        limit = max(1.0, float(timeout or self.config.operation_timeout_seconds))
        if not await self._ensure_valid_token():
            raise RuntimeError("Token validation failed — cannot execute API operation")

        try:
            result = await self._run_bounded(operation, limit)
            await circuit_breaker.record_success(api_name)
            return result
        except asyncio.TimeoutError as e:
            await circuit_breaker.record_failure(api_name)
            raise TimeoutError(f"{api_name} operation timed out after {limit:.1f}s") from e
        except Exception as e:
            await self._raise_if_permanent(e)
            try:
                if not await self._ready_to_retry(e):
                    raise
                result = await self._run_bounded(operation, limit)
            except Exception:
                await circuit_breaker.record_failure(api_name)
                raise
            await circuit_breaker.record_success(api_name)
            logger.info("[GoogleWorkspaceClient] Retry succeeded for %s", api_name)
            return result

    @staticmethod
    async def _run_bounded(operation: Callable[[], Any], limit: float) -> Any:
        return await asyncio.wait_for(
            asyncio.get_event_loop().run_in_executor(None, operation), timeout=limit)

    async def _raise_if_permanent(self, error: Exception) -> None:
        """A permanent auth failure ends here: no retry, and not the circuit
        breaker's to count."""
        if not self._is_permanent_auth_failure(error):
            return
        reason = self._sanitize_auth_error(error)
        logger.error("[GoogleWorkspaceClient] Permanent auth failure in API call: %s", reason)
        await self._mark_permanent_auth_failure_async(reason)
        raise RuntimeError(
            f"Google auth permanently failed: {reason}. "
            + "Re-run: " + OAUTH_SETUP_COMMAND
        ) from error

    async def _ready_to_retry(self, error: Exception) -> bool:
        """Was what made the operation fail put right, so it may run again?"""
        error_str = str(error).lower()
        if "401" in error_str or "unauthorized" in error_str:
            logger.warning("[GoogleWorkspaceClient] Auth error, attempting token refresh...")
            if await self._refresh_token():
                return True
        if not self._is_transport_error(error):
            return False
        logger.warning(
            "[GoogleWorkspaceClient] Transport error (%s: %s), "
            "rebuilding services and retrying...",
            type(error).__name__, error,
        )
        await self._rebuild_services()
        # Let the OS drop its stale TCP/TLS state (sleep/wake, network change):
        # without it the retry meets the same dead connection.
        await asyncio.sleep(1.0)
        return True

    @staticmethod
    def _is_transport_error(error: Exception) -> bool:
        """v281.1: a stale httplib2 connection (after a network blip or
        sleep/wake), not an answer from Google."""
        error_str = str(error).lower()
        return isinstance(error, (ssl.SSLError, ConnectionError)) or any(
            sign in error_str for sign in (
                "ssl", "wrong version", "connection reset", "broken pipe", "servernotfounderror"))

    async def authenticate(self, interactive: Optional[bool] = None) -> bool:
        """Sign in to Google's APIs; True when signed in."""
        if not GOOGLE_API_AVAILABLE:
            logger.error("Google API libraries not available")
            return False

        if interactive is None:
            interactive = bool(self.config.oauth_interactive_auth)

        async with self._lock:
            if self._authenticated:
                return True
            try:
                return await self._authenticate_off_loop(interactive)
            except asyncio.TimeoutError:
                # Network timeout is TRANSIENT — not a revoked token
                logger.warning(
                    "[GoogleWorkspaceClient] authenticate() timed out after %.1fs "
                    "(network issue, not permanent auth failure)",
                    _AUTH_NETWORK_TIMEOUT,
                )
                self._auth_transient_fail_total += 1
                return False
            except Exception as e:
                logger.exception(f"Authentication failed: {e}")
                return False

    async def _authenticate_off_loop(self, interactive: bool) -> bool:
        """The sign-in on a thread, bounded by the network timeout -- except an
        interactive one: a person in the browser consent screen is not a
        network call, and the timeout cut the setup off mid-consent."""
        self._authenticated = await asyncio.wait_for(
            asyncio.get_event_loop().run_in_executor(
                None, lambda: self._authenticate_sync(interactive=interactive)),
            timeout=None if interactive else _AUTH_NETWORK_TIMEOUT,
        )
        if self._authenticated:
            await self._handle_auth_event("credentials_loaded")
        return self._authenticated

    def _authenticate_sync(self, interactive: bool = False) -> bool:
        """Sign in (on a thread): the token on disk, refreshed or replaced by a
        browser sign-in where it is not valid, then the services. A permanent
        failure backs the stale token up and is remembered; a transient one is
        counted."""
        try:
            if not self._token_file_usable():
                return False
            if not self._creds or not self._creds.valid:
                if self._creds and self._creds.expired and self._creds.refresh_token:
                    signed_in = self._refresh_saved_sync()
                else:
                    signed_in = self._browser_sign_in_sync(interactive)
                if not signed_in:
                    return False
            return self._connect_services_sync()
        except FileNotFoundError:
            logger.info("[GoogleWorkspaceClient] Token file not found")
            self._token_health = TokenHealthStatus.MISSING
            return False
        except Exception as e:
            # Last-resort catch — classify before giving up
            if self._is_permanent_auth_failure(e):
                reason = self._sanitize_auth_error(e)
                logger.error("[GoogleWorkspaceClient] Permanent auth failure: %s", reason)
                self._retire_token_sync(reason)
            else:
                logger.exception("Sync authentication failed: %s", e)
                self._auth_transient_fail_total += 1
            return False

    def _retire_token_sync(self, reason: str) -> None:
        """The token is dead: backed up, and the sign-in marked as needing a person."""
        self._backup_stale_token()
        self._mark_permanent_auth_failure_sync(reason, backup_stale_token=False)

    def _token_file_usable(self) -> bool:
        """The saved token loaded; True also where none was saved yet."""
        if not os.path.exists(self.config.token_path):
            return True
        try:
            if self._load_credentials_from_disk_sync():
                return True
            logger.warning("[GoogleWorkspaceClient] Token file invalid or missing required scopes")
            self._retire_token_sync("Token file is invalid or missing required scopes")
        except (json.JSONDecodeError, ValueError) as e:
            logger.warning("[GoogleWorkspaceClient] Token file corrupt: %s", e)
            self._retire_token_sync("Token file is corrupt")
        return False

    def _refresh_saved_sync(self) -> bool:
        """The expired saved token refreshed, checked and saved."""
        logger.info("Refreshing Google OAuth token...")
        try:
            self._creds.refresh(google_api.libs().requests.Request())
            scopes_valid, scope_reason = self._validate_current_credentials_scopes()
            if not scopes_valid:
                logger.error(
                    "[GoogleWorkspaceClient] Refreshed token missing required scopes: %s", scope_reason)
                self._retire_token_sync(scope_reason or "Refreshed token missing required scopes")
                return False
            if self._persist_credentials_sync():
                return True
            logger.warning("[GoogleWorkspaceClient] Failed to persist refreshed token")
        except Exception as refresh_exc:
            if self._is_permanent_auth_failure(refresh_exc):
                reason = self._sanitize_auth_error(refresh_exc)
                logger.error("[GoogleWorkspaceClient] Permanent auth failure during refresh: %s", reason)
                self._retire_token_sync(reason)
                return False
            logger.warning("[GoogleWorkspaceClient] Transient refresh failure: %s", refresh_exc)
        self._auth_transient_fail_total += 1
        return False

    def _browser_sign_in_sync(self, interactive: bool) -> bool:
        """A new token through Google's consent screen, where a person may be asked."""
        if not interactive:
            logger.info(
                "Google OAuth token missing/invalid and interactive auth disabled; "
                "returning unauthenticated for graceful fallback"
            )
            return False
        if not os.path.exists(self.config.credentials_path):
            logger.error("Google credentials file not found: %s", self.config.credentials_path)
            return False

        logger.info("Starting OAuth flow for Google Workspace...")
        flow = google_api.libs().flow.InstalledAppFlow.from_client_secrets_file(
            self.config.credentials_path, GOOGLE_WORKSPACE_SCOPES
        )
        self._creds = flow.run_local_server(port=0)
        if not self._scopes_granted_sync():
            return False
        if not self._persist_credentials_sync():
            logger.warning("[GoogleWorkspaceClient] Failed to persist new OAuth token")
            self._auth_transient_fail_total += 1
            return False
        return True

    def _scopes_granted_sync(self) -> bool:
        """Does the sign-in hold every scope? One that does not is marked failed."""
        scopes_valid, scope_reason = self._validate_current_credentials_scopes()
        if not scopes_valid:
            self._mark_permanent_auth_failure_sync(
                scope_reason or "OAuth token missing required scopes",
                backup_stale_token=False,
            )
        return scopes_valid

    def _connect_services_sync(self) -> bool:
        """The API services over the signed-in credentials."""
        build = google_api.libs().discovery.build
        self._gmail_service = build('gmail', 'v1', credentials=self._creds)
        self._calendar_service = build('calendar', 'v3', credentials=self._creds)
        self._people_service = build('people', 'v1', credentials=self._creds)
        if not self._scopes_granted_sync():
            return False

        self._handle_auth_event_sync("credentials_loaded")
        # Record mtime for auto-heal detection
        try:
            self._token_mtime = os.path.getmtime(self.config.token_path)
        except OSError:
            pass
        self._token_health = self._check_token_health()
        logger.info("Google Workspace APIs authenticated successfully")
        return True

    async def _ensure_authenticated(self) -> bool:
        """Ensure client is authenticated AND token is valid/fresh.

        v283.0: Concurrency-safe.  All reads/writes of ``_authenticated``
        and ``_auth_state`` are protected by ``self._lock`` to prevent
        TOCTOU races when multiple concurrent commands call this method.
        The lock is NOT held during the long-running ``_ensure_valid_token()``
        call (which may take 10-30s for network token refresh) to avoid
        blocking all other callers.  Instead we use a double-checked pattern:
        acquire → read → release → long work → acquire → write → release.

        The critical distinction: ``_authenticated`` is a cached flag set once
        during initial credential load.  Tokens expire independently of that
        flag (typically after 1 hour).  We must validate the token on every
        call so that expired-but-refreshable tokens are transparently renewed
        instead of hitting the API with stale credentials — which would
        cascade into a permanent NEEDS_REAUTH state.
        """
        # Phase 1: Quick state check under lock — determine action
        _do_initial_auth = False
        async with self._lock:
            if self._auth_state in {AuthState.NEEDS_REAUTH, AuthState.NEEDS_REAUTH_GUIDED}:
                return False
            if not self._authenticated:
                _do_initial_auth = True

        # Not yet authenticated — go through full auth flow.
        # authenticate() acquires self._lock internally.
        if _do_initial_auth:
            return await self.authenticate(interactive=False)

        # Phase 2: Token was loaded at some point — verify it's still valid.
        # This is a long-running operation (network refresh possible),
        # so we do NOT hold the lock here.
        if await self._ensure_valid_token():
            return True

        # Phase 3: Token validation failed — re-check state under lock
        # before deciding next action (another task may have already
        # recovered or marked permanent failure while we were refreshing).
        async with self._lock:
            if self._auth_state in {
                AuthState.NEEDS_REAUTH,
                AuthState.NEEDS_REAUTH_GUIDED,
                AuthState.DEGRADED_VISUAL,
            }:
                return False
            # Transient failure — reset flag so authenticate() does a
            # full credential reload from disk + refresh.
            logger.warning(
                "[GoogleWorkspaceClient] Token validation failed but not permanent "
                "— attempting full re-authentication",
            )
            self._authenticated = False

        # authenticate() acquires self._lock internally
        return await self.authenticate(interactive=False)

    # =========================================================================
    # Public Auth State API (Step 12, 17, 20)
    # =========================================================================

    @property
    def can_attempt_google_api(self) -> bool:
        """Whether this client can attempt Google API calls.

        Checks three conditions:
        1. Google API libraries are available (GOOGLE_API_AVAILABLE)
        2. Auth state is not permanently failed (not NEEDS_REAUTH)
        3. Credentials exist (not intentionally disabled)
        """
        if not GOOGLE_API_AVAILABLE:
            return False
        if self._auth_state in {AuthState.NEEDS_REAUTH, AuthState.NEEDS_REAUTH_GUIDED}:
            return False
        if self._auth_state == AuthState.DEGRADED_VISUAL:
            if self._auth_probe_count >= self._auth_probe_max:
                return False
            if (time.monotonic() - self._last_auth_probe) < self._auth_probe_backoff_seconds:
                return False
        return self._creds is not None

    async def ready(self) -> bool:
        """Signed in now, or signs in -- False only when signing in cannot
        work right now (libraries missing, sign-in permanently failed, or a
        failed probe still backing off). ``can_attempt_google_api`` alone is
        False for a client that has not signed in YET (no credentials loaded
        before the first attempt), so gating on it refused Google outright
        on every fresh client."""
        if not GOOGLE_API_AVAILABLE:
            return False
        if self._creds is not None and not self.can_attempt_google_api:
            return False
        if self._auth_state in {AuthState.NEEDS_REAUTH, AuthState.NEEDS_REAUTH_GUIDED}:
            return False
        return await self._ensure_authenticated()

    async def account_email(self) -> str:
        """The signed-in Google account's address ("" when unknown). Cached."""
        cached = getattr(self, "_account_email", None)
        if cached is not None:
            return cached
        if not await self.ready() or self._gmail_service is None:
            return ""
        try:
            profile = await self._execute_with_retry(
                lambda: self._gmail_service.users().getProfile(userId='me').execute(),
                api_name="gmail", timeout=self.config.operation_timeout_seconds)
            self._account_email = str((profile or {}).get('emailAddress') or "")
        except Exception as exc:  # noqa: BLE001 -- unknown, not fatal
            logger.debug("[Gmail] profile unavailable: %s", exc)
            return ""
        return self._account_email

    @property
    def auth_state(self) -> AuthState:
        """Current authentication state."""
        return self._auth_state

    @property
    def auth_failure_reason(self) -> Optional[str]:
        """Sanitized, user-safe description of why auth failed. None if not failed."""
        return self._last_auth_failure_reason

    def reset_auth_state(self) -> None:
        """Clear NEEDS_REAUTH state after fresh token is available."""
        self._handle_auth_event_sync("reset")
        self._last_auth_failure_reason = None
        self._token_health = TokenHealthStatus.MISSING
        self._creds = None
        self._authenticated = False
        logger.info("[GoogleWorkspaceClient] Auth state reset — will re-authenticate on next request")

    # =========================================================================
    # v_autonomy: Auth State Machine v2 — Behavioral Wiring
    # =========================================================================

    def _apply_auth_event_transition_locked(self, event: str) -> bool:
        """Apply an auth event while holding the sync transition lock."""
        if event == "reset":
            self._refresh_attempts = 0
            self._auth_probe_count = 0
            self._authenticated = False
            self._enter_auth_state(AuthState.UNAUTHENTICATED, event, "auth_reset")
            return True

        current = self._auth_state.value
        step = next((t for t in _AUTH_TRANSITIONS if t.from_state == current and t.event == event), None)
        if step is None:
            logger.debug("[v_autonomy] No transition for state=%s event=%s", current, event)
            return False

        if event == "transient_failure":
            self._refresh_attempts += 1
            if self._refresh_attempts >= self._max_refresh_attempts:
                self._authenticated = False
                self._enter_auth_state(
                    AuthState.DEGRADED_VISUAL, event, "auth_refresh_exhausted", level=logging.WARNING)
                return True

        self._enter_auth_state(AuthState(step.to_state), event, step.reason_code)
        if event in {"refresh_success", "api_probe_success", "credentials_loaded"}:
            self._refresh_attempts = 0
            self._last_auth_failure_reason = None
            self._authenticated = True
            self._auth_probe_count = 0
        elif event in {"permanent_failure", "write_action"}:
            self._authenticated = False
        return True

    def _enter_auth_state(self, state: AuthState, event: str, reason: str, level: int = logging.INFO) -> None:
        old_state, self._auth_state = self._auth_state, state
        self._auth_transition_counts[event] = self._auth_transition_counts.get(event, 0) + 1
        logger.log(
            level, "[v_autonomy] Auth transition: %s -[%s]-> %s (reason: %s)",
            old_state.value, event, state.value, reason,
        )

    def _handle_auth_event_sync(self, event: str) -> bool:
        """Synchronous auth transition entrypoint for thread-executed auth paths."""
        with self._auth_transition_sync_lock:
            return self._apply_auth_event_transition_locked(event)

    async def _handle_auth_event(self, event: str) -> None:
        """Process auth state transition event using constant transition map."""
        async with self._auth_transition_lock:
            with self._auth_transition_sync_lock:
                self._apply_auth_event_transition_locked(event)

    def _build_email_auth_error_response(self) -> Dict[str, Any]:
        """Return structured auth diagnostics for Gmail read commands."""
        def refused(error: str, code: str, action: str) -> Dict[str, Any]:
            return {"error": error, "error_code": code, "action_required": action, "emails": []}

        if not GOOGLE_API_AVAILABLE:
            return refused("Google API libraries are not available", "api_unavailable",
                           "Install: pip install " + google_api.INSTALL)

        if self._auth_state in {AuthState.NEEDS_REAUTH, AuthState.NEEDS_REAUTH_GUIDED}:
            return refused(f"Google auth permanently failed: {self._last_auth_failure_reason}",
                           "needs_reauth", "Re-run: " + OAUTH_SETUP_COMMAND)

        if self._auth_state == AuthState.DEGRADED_VISUAL:
            reason = self._last_auth_failure_reason or "Google Workspace authentication is degraded"
        elif self._token_health == TokenHealthStatus.MISSING:
            reason = "Google Workspace email is not connected"
        elif self._token_health == TokenHealthStatus.CORRUPT:
            reason = "Google Workspace token file is invalid"
        else:
            reason = self._last_auth_failure_reason or "Google Workspace email is not authenticated"
        return refused(reason, "auth_missing", "Run: " + OAUTH_SETUP_COMMAND)

    def _get_cached(self, key: str) -> Optional[Any]:
        """Get cached value if not expired."""
        if key in self._cache:
            value, timestamp = self._cache[key]
            if (datetime.now().timestamp() - timestamp) < self.config.cache_ttl_seconds:
                return value
            del self._cache[key]
        return None

    def _set_cached(self, key: str, value: Any) -> None:
        """Cache a value."""
        self._cache[key] = (value, datetime.now().timestamp())

    # =========================================================================
    # Gmail Operations
    # =========================================================================

    async def fetch_unread_emails(
        self,
        limit: int = 10,
        label: str = "INBOX",
        deadline: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Fetch unread emails.

        Args:
            limit: Maximum number of emails to fetch
            label: Label to filter by
            deadline: v280.5 — Monotonic deadline from command pipeline.
                When provided, the operation timeout is capped to the
                remaining budget instead of using the fixed config value.

        Returns:
            Dictionary with email list and metadata
        """
        # v291.2: Check cache BEFORE auth — cache is a local dict lookup
        # (instant), but _ensure_authenticated() may trigger a network token
        # refresh (up to 8s).  If we have a valid cached result, skip auth
        # entirely.  This prevents the common case where auth cost consumes
        # most of the 10s fetch budget before the API call even starts.
        cache_key = f"unread:{label}:{limit}"
        cached = self._get_cached(cache_key)
        if cached:
            return cached

        if not await self._ensure_authenticated():
            return self._build_email_auth_error_response()

        # v280.5: Budget-aware timeout — cap to remaining deadline budget
        import time as _time
        effective_timeout = self.config.operation_timeout_seconds
        if isinstance(deadline, (int, float)):
            remaining = float(deadline) - _time.monotonic()
            if remaining <= 0:
                return {"error": "deadline_exceeded", "emails": []}
            effective_timeout = min(effective_timeout, max(1.0, remaining - 0.5))

        try:
            result = await self._execute_with_retry(
                lambda: self._fetch_unread_sync(limit, label),
                api_name="gmail",
                timeout=effective_timeout,
            )
            self._set_cached(cache_key, result)
            return result

        except Exception as e:
            # Transport/SSL errors already logged by _execute_with_retry
            import ssl as _ssl
            if isinstance(e, (_ssl.SSLError, ConnectionError, BrokenPipeError)):
                logger.warning("Email fetch failed (transport): %s", e)
            else:
                logger.exception("Error fetching emails: %s", e)
            return {"error": str(e), "emails": []}

    def _fetch_unread_sync(self, limit: int, label: str) -> Dict[str, Any]:
        """Synchronous email fetch."""
        results = self._gmail_service.users().messages().list(
            userId='me',
            labelIds=[label, 'UNREAD'],
            maxResults=limit,
        ).execute()
        read = [self._read_message_sync(entry.get('id')) for entry in results.get('messages', [])]
        emails = [email for email in read if email is not None]
        return {
            "emails": emails,
            "count": len(emails),
            "total_unread": results.get('resultSizeEstimate', 0),
        }

    def _read_message_sync(self, msg_id: Optional[str]) -> Optional[Dict[str, Any]]:
        """One message's headers and snippet, or None where it cannot be read."""
        if not msg_id:
            logger.debug("[Gmail] Skipping message entry with no 'id' field")
            return None
        try:
            msg = self._gmail_service.users().messages().get(
                userId='me',
                id=msg_id,
                format='metadata',
                metadataHeaders=['From', 'To', 'Subject', 'Date', 'Message-ID'],
            ).execute()
        except Exception as fetch_err:
            logger.warning("[Gmail] Failed to fetch message %s: %s", msg_id, fetch_err)
            return None

        headers = {h['name']: h['value'] for h in msg.get('payload', {}).get('headers', [])}
        return {
            "id": msg.get('id', msg_id),
            "thread_id": msg.get('threadId', ''),
            "from": headers.get('From', 'Unknown'),
            "to": headers.get('To', ''),
            "subject": headers.get('Subject', '(no subject)'),
            "date": headers.get('Date', ''),
            # RFC 5322 Message-ID: the same message read through another
            # account (Gmail added to Mail.app) is recognised as one.
            "message_id": headers.get('Message-ID', '') or headers.get('Message-Id', ''),
            "snippet": msg.get('snippet', '')[:self.config.max_email_body_preview],
            "labels": msg.get('labelIds', []),
        }

    async def send_email(
        self,
        to: str,
        subject: str,
        body: str,
        html_body: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Send an email.

        Args:
            to: Recipient email
            subject: Email subject
            body: Plain text body
            html_body: Optional HTML body

        Returns:
            Send result
        """
        if not await self._ensure_authenticated():
            return {"error": "Not authenticated"}

        try:
            return await self._execute_with_retry(
                lambda: self._send_email_sync(to, subject, body, html_body),
                api_name="gmail",
                timeout=self.config.operation_timeout_seconds,
            )
        except Exception as e:
            logger.exception(f"Error sending email: {e}")
            return {"error": str(e)}

    def _send_email_sync(
        self,
        to: str,
        subject: str,
        body: str,
        html_body: Optional[str],
    ) -> Dict[str, Any]:
        """Synchronous email send."""
        if html_body:
            message = MIMEMultipart('alternative')
            message['to'] = to
            message['subject'] = subject
            message.attach(MIMEText(body, 'plain'))
            message.attach(MIMEText(html_body, 'html'))
        else:
            message = MIMEText(body, 'plain')
            message['to'] = to
            message['subject'] = subject

        raw = base64.urlsafe_b64encode(message.as_bytes()).decode('utf-8')

        result = self._gmail_service.users().messages().send(
            userId='me',
            body={'raw': raw},
        ).execute()

        return {
            "status": "sent",
            "message_id": result['id'],
            "thread_id": result.get('threadId'),
            "to": to,
            "subject": subject,
        }

    # =========================================================================
    # Calendar Operations
    # =========================================================================

    async def get_calendar_events(
        self,
        date_str: Optional[str] = None,
        days: int = 1,
    ) -> Dict[str, Any]:
        """
        Get calendar events for a date range.

        Args:
            date_str: Start date (ISO format) or None for today
            days: Number of days to look ahead

        Returns:
            Events data
        """
        if not await self._ensure_authenticated():
            return {"error": "Not authenticated", "events": []}

        # The day(s) asked about, from local midnight to local midnight. Two
        # defects answered "tomorrow" with today's events: a day word failed
        # fromisoformat and fell back to now, silently; and local midnight
        # went to the API stamped "Z" (UTC) -- in Pacific time "today" ran
        # 5 PM yesterday to 5 PM today.
        time_min, time_max = local_day_window(resolve_day(date_str), days)

        cache_key = f"calendar:{time_min.isoformat()}:{days}"
        cached = self._get_cached(cache_key)
        if cached:
            return cached

        try:
            result = await self._execute_with_retry(
                lambda: self._get_events_sync(time_min, time_max),
                api_name="calendar",
                timeout=self.config.operation_timeout_seconds,
            )
            self._set_cached(cache_key, result)
            return result

        except Exception as e:
            logger.exception(f"Error fetching calendar: {e}")
            return {"error": str(e), "events": []}

    def _get_events_sync(
        self,
        time_min: datetime,
        time_max: datetime,
    ) -> Dict[str, Any]:
        """Synchronous calendar fetch."""
        events_result = self._calendar_service.events().list(
            calendarId='primary',
            # Aware datetimes: isoformat carries the offset (RFC 3339).
            timeMin=time_min.isoformat(),
            timeMax=time_max.isoformat(),
            singleEvents=True,
            orderBy='startTime',
        ).execute()
        events = [self._event_facts(event) for event in events_result.get('items', [])]
        return {
            "events": events,
            "count": len(events),
            "date_range": {
                "start": time_min.isoformat(),
                "end": time_max.isoformat(),
            },
        }

    @staticmethod
    def _event_facts(event: Dict[str, Any]) -> Dict[str, Any]:
        start = event.get('start', {})
        end = event.get('end', {})
        return {
            "id": event.get('id'),
            # iCalendar UID: the same meeting read through another account
            # (Google added to Calendar.app) is recognised as one.
            "ical_uid": event.get('iCalUID', ''),
            "title": event.get('summary', '(No title)'),
            "description": event.get('description', ''),
            "location": event.get('location', ''),
            "start": start.get('dateTime') or start.get('date'),
            "end": end.get('dateTime') or end.get('date'),
            "is_all_day": 'date' in start and 'dateTime' not in start,
            "attendees": [
                {
                    "email": a.get('email'),
                    "name": a.get('displayName'),
                    "response": a.get('responseStatus'),
                }
                for a in event.get('attendees', [])
            ],
            **event_meeting(event),
            "status": event.get('status'),
        }

    async def create_calendar_event(
        self,
        title: str,
        start: str,
        end: Optional[str] = None,
        description: str = "",
        location: str = "",
        attendees: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Create a calendar event.

        Args:
            title: Event title
            start: Start time (ISO format)
            end: End time (ISO format) or None for default duration
            description: Event description
            location: Event location
            attendees: List of attendee emails

        Returns:
            Created event info
        """
        if not await self._ensure_authenticated():
            return {"error": "Not authenticated"}

        try:
            return await self._execute_with_retry(
                lambda: self._create_event_sync(
                    title, start, end, description, location, attendees
                ),
                api_name="calendar",
                timeout=self.config.operation_timeout_seconds,
            )
        except Exception as e:
            logger.exception(f"Error creating event: {e}")
            return {"error": str(e)}

    def _create_event_sync(
        self,
        title: str,
        start: str,
        end: Optional[str],
        description: str,
        location: str,
        attendees: Optional[List[str]],
    ) -> Dict[str, Any]:
        """Synchronous event creation."""
        # Parse start time
        start_dt = datetime.fromisoformat(start.replace('Z', '+00:00'))

        # Calculate end time if not provided
        if end:
            end_dt = datetime.fromisoformat(end.replace('Z', '+00:00'))
        else:
            end_dt = start_dt + timedelta(minutes=self.config.default_event_duration_minutes)

        event_body = {
            'summary': title,
            'description': description,
            'location': location,
            'start': {'dateTime': start_dt.isoformat(), 'timeZone': 'America/Los_Angeles'},
            'end': {'dateTime': end_dt.isoformat(), 'timeZone': 'America/Los_Angeles'},
        }

        if attendees:
            event_body['attendees'] = [{'email': email} for email in attendees]

        event = self._calendar_service.events().insert(
            calendarId='primary',
            body=event_body,
        ).execute()

        return {
            "status": "created",
            "event_id": event.get('id'),
            "title": title,
            "start": start,
            "end": end_dt.isoformat(),
            "link": event.get('htmlLink'),
        }
