"""Exercise 4.5 — routing an MCP call and the breaker in front of it (§22.7).

The model calls an external tool as ``mcp_<server>_<tool>``. Policy Rule 0b allows
every such name; the backend then finds the server by the longest connected
server name the call starts with (``GovernanceMCPClient.server_of``,
``mcp_tool_client.py:669``) and calls it through that server's circuit breaker
(``external_breaker.py``: ``ExternalBreaker``, ``guard``). Implement both, with an
injected clock so the breaker can be tested without waiting.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-iv -k ex_4_5
Use only the standard library.
"""
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional, Tuple

# Defaults with no JARVIS_* variable set (external_breaker.py:55-64).
THRESHOLD = 3              # JARVIS_EXTERNAL_BREAKER_THRESHOLD
BASE_COOLDOWN_S = 30.0     # JARVIS_EXTERNAL_BREAKER_COOLDOWN_S
MAX_COOLDOWN_S = 600.0     # JARVIS_EXTERNAL_BREAKER_MAX_COOLDOWN_S

CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"


def qualify(server: str, tool: str) -> str:
    """The name the prompt advertises: ``f"mcp_{server}_{tool}"``."""
    raise NotImplementedError


def server_of(qualified_name: str, servers: Iterable[str]) -> str:
    """``server_of``: the connected server a qualified name addresses, or ``""``.

    A name not starting with ``"mcp_"`` gives ``""``. Otherwise, with ``rest`` the
    name after ``"mcp_"``, try the servers longest first and return the first ``s``
    with ``rest.startswith(s + "_")``. (Among servers of equal length any order may
    be used; at most one of them can match.) O(k log k + k L) for k servers.
    """
    raise NotImplementedError


def route(qualified_name: str, servers: Iterable[str]) -> Optional[Tuple[str, str]]:
    """``(server, tool)`` as ``call_tool`` splits it (``mcp_tool_client.py:696-700``), or
    ``None`` when no connected server matches."""
    raise NotImplementedError


class Breaker:
    """``ExternalBreaker`` (``external_breaker.py:76-147``) with an injected clock.

    State: ``_state`` in {CLOSED, OPEN}, ``failures``, ``trips``, ``open_until``,
    ``trial_in_flight``, ``last_reason``. The *effective* state is HALF_OPEN when the
    stored state is OPEN and ``clock() >= open_until``.
    """

    def __init__(self, clock: Callable[[], float], threshold: int = THRESHOLD,
                 base_cooldown_s: float = BASE_COOLDOWN_S,
                 max_cooldown_s: float = MAX_COOLDOWN_S) -> None:
        raise NotImplementedError

    @property
    def state(self) -> str:
        """The effective state."""
        raise NotImplementedError

    def admit(self) -> bool:
        """CLOSED: True. HALF_OPEN with no trial in flight: take the trial slot, True.
        Otherwise False."""
        raise NotImplementedError

    def record_success(self) -> None:
        """Back to CLOSED; failures, trips and the reason reset; the trial slot is freed."""
        raise NotImplementedError

    def record_failure(self, reason: str) -> None:
        """Remember the reason, free the trial slot (noting whether one was taken),
        ``failures += 1``. If a trial was in flight or ``failures >= threshold``:
        ``trips += 1``, cooldown ``min(max, base * 2 ** (trips - 1))``, state OPEN until
        ``clock() + cooldown``. Note that ``failures`` is not reset on a trip."""
        raise NotImplementedError

    def release_trial(self) -> None:
        """A trial ended without a verdict (cancelled): free the slot."""
        raise NotImplementedError

    def retry_in_s(self) -> float:
        """``max(0, round(open_until - clock(), 1))``."""
        raise NotImplementedError


@dataclass(frozen=True)
class Outcome:
    ok: bool
    value: Any = None
    reason: str = ""
    state: str = CLOSED


def guard(breaker: Breaker, call: Callable[[], Any],
          valid: Optional[Callable[[Any], bool]] = None) -> Outcome:
    """A synchronous ``guard`` (``external_breaker.py:169``); ``call()`` stands for the
    awaited, timed call.

    * Not admitted: ``Outcome(False, reason=f"open: {last_reason or 'recent failures'}
      (retry in {retry_in_s:.0f}s)", state=OPEN)``; ``call`` is not invoked.
    * ``call()`` raises ``TimeoutError``: record ``"timeout"``, return reason ``"timeout"``.
    * Any other ``Exception``: reason ``f"error: {type(e).__name__}: {e}"[:240]``, recorded.
    * ``valid`` given and it returns False or raises: record ``"malformed"``, return
      ``Outcome(False, value=value, reason="malformed")``.
    * Otherwise record success, ``Outcome(True, value=value, state=CLOSED)``.
    Every failed outcome carries ``state=breaker.state`` read after recording.
    """
    raise NotImplementedError
