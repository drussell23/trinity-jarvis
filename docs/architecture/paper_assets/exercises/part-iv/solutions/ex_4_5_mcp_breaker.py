"""Reference solution for Exercise 4.5 (MCP routing and the external breaker, §22.7)."""
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional, Tuple

THRESHOLD = 3
BASE_COOLDOWN_S = 30.0
MAX_COOLDOWN_S = 600.0

CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"


def qualify(server: str, tool: str) -> str:
    return f"mcp_{server}_{tool}"


def server_of(qualified_name: str, servers: Iterable[str]) -> str:
    name = str(qualified_name or "")
    if not name.startswith("mcp_"):
        return ""
    rest = name[len("mcp_"):]
    # Longest first: server names may contain underscores, so splitting on the
    # first "_" would send mcp_gods_eye_view_x to a server called "gods".
    for server in sorted(servers, key=len, reverse=True):
        if rest.startswith(server + "_"):
            return server
    return ""


def route(qualified_name: str, servers: Iterable[str]) -> Optional[Tuple[str, str]]:
    server = server_of(qualified_name, servers)
    if not server:
        return None
    return server, qualified_name[len("mcp_") + len(server) + 1:]


class Breaker:
    def __init__(self, clock: Callable[[], float], threshold: int = THRESHOLD,
                 base_cooldown_s: float = BASE_COOLDOWN_S,
                 max_cooldown_s: float = MAX_COOLDOWN_S) -> None:
        self._clock = clock
        self._threshold = threshold
        self._base = base_cooldown_s
        self._max = max_cooldown_s
        self._state = CLOSED
        self.failures = 0
        self.trips = 0
        self.open_until = 0.0
        self.trial_in_flight = False
        self.last_reason = ""

    @property
    def state(self) -> str:
        # HALF_OPEN is never stored: it is OPEN whose cooldown has lapsed.
        if self._state == OPEN and self._clock() >= self.open_until:
            return HALF_OPEN
        return self._state

    def admit(self) -> bool:
        state = self.state
        if state == CLOSED:
            return True
        if state == HALF_OPEN and not self.trial_in_flight:
            self.trial_in_flight = True       # exactly one trial; the rest fail fast
            return True
        return False

    def record_success(self) -> None:
        self._state, self.failures, self.trips = CLOSED, 0, 0
        self.trial_in_flight = False
        self.last_reason = ""

    def record_failure(self, reason: str) -> None:
        self.last_reason = reason
        trial = self.trial_in_flight
        self.trial_in_flight = False
        self.failures += 1
        # failures is not reset by a trip, so a late failure from a call admitted
        # while CLOSED re-trips the breaker and doubles the cooldown again.
        if trial or self.failures >= self._threshold:
            self.trips += 1
            cooldown = min(self._max, self._base * (2 ** (self.trips - 1)))
            self._state = OPEN
            self.open_until = self._clock() + cooldown

    def release_trial(self) -> None:
        self.trial_in_flight = False

    def retry_in_s(self) -> float:
        return max(0.0, round(self.open_until - self._clock(), 1))


@dataclass(frozen=True)
class Outcome:
    ok: bool
    value: Any = None
    reason: str = ""
    state: str = CLOSED


def guard(breaker: Breaker, call: Callable[[], Any],
          valid: Optional[Callable[[Any], bool]] = None) -> Outcome:
    if not breaker.admit():
        return Outcome(False, reason=f"open: {breaker.last_reason or 'recent failures'}"
                                     f" (retry in {breaker.retry_in_s():.0f}s)", state=OPEN)
    try:
        value = call()
    except TimeoutError:
        breaker.record_failure("timeout")
        return Outcome(False, reason="timeout", state=breaker.state)
    except Exception as exc:  # every fault is an outcome, never an exception
        reason = f"error: {type(exc).__name__}: {exc}"[:240]
        breaker.record_failure(reason)
        return Outcome(False, reason=reason, state=breaker.state)
    try:
        ok = valid is None or bool(valid(value))
    except Exception:
        ok = False                            # a validator that throws calls it malformed
    if not ok:
        breaker.record_failure("malformed")
        return Outcome(False, value=value, reason="malformed", state=breaker.state)
    breaker.record_success()
    return Outcome(True, value=value, state=CLOSED)
