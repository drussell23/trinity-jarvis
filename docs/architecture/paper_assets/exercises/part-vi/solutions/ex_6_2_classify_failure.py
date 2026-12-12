"""Reference solution for Exercise 6.2 — classifying a provider failure (§40.7)."""
from __future__ import annotations

from typing import List, Optional, Set, Tuple

CONTENT_FAILURE_PATTERNS = frozenset({
    "diff_apply_failed", "stale_diff", "schema_invalid", "no_candidates", "validate_diff",
    "StaleDiffError",
})

TRANSIENT_TRANSPORT_NAMES = frozenset({
    "RemoteProtocolError", "ClosedResourceError", "ProtocolError", "LocalProtocolError",
    "IncompleteRead", "StreamConsumed", "StreamClosed", "ResponseNotRead",
})

STREAM_RUPTURE_NAMES = frozenset({"StreamRuptureError", "StreamBudgetTooShortError"})

LOCAL_DEFECT_TYPES: Tuple[type, ...] = (
    TypeError, AttributeError, NameError, ImportError, IndentationError, SyntaxError,
)

MAX_CHAIN_DEPTH = 8

_CONTENT_LOWER = tuple(p.lower() for p in CONTENT_FAILURE_PATTERNS)


def walk_chain(exc: BaseException, max_depth: int = MAX_CHAIN_DEPTH) -> Tuple[BaseException, ...]:
    chain: List[BaseException] = []
    seen: Set[int] = set()          # ids, so unhashable or __eq__-overriding exceptions are fine
    current: Optional[BaseException] = exc
    while current is not None and len(chain) < max_depth:
        if id(current) in seen:     # a cycle (a.__cause__ = b, b.__context__ = a) stops here
            break
        seen.add(id(current))
        chain.append(current)
        nxt = getattr(current, "__cause__", None)
        current = nxt if nxt is not None else getattr(current, "__context__", None)
    return tuple(chain)


def classify_single(exc: BaseException) -> str:
    name = type(exc).__name__
    msg = str(exc).lower()
    if name == "TemporalBudgetShedError" or "temporal_load_shed" in msg:
        return "TEMPORAL_SHED"
    if name == "DoublewordInfraError":
        status = getattr(exc, "status_code", 0)
        if status == 429:
            return "RATE_LIMITED"
        if status in (500, 502, 503):
            return "SERVER_ERROR"
    if name == "CircuitBreakerOpen":
        return "RATE_LIMITED"
    # Substring tests, in this order: "rate" also matches "generate", and it runs before the
    # ConnectionError isinstance test, which is why the order is part of the contract.
    if "429" in msg or "rate" in msg or "too many" in msg:
        return "RATE_LIMITED"
    if "tool_loop_budget_exceeded" in msg or "tool_loop_context_overflow" in msg:
        return "CONTEXT_OVERFLOW"      # before "500", because "155000" contains it
    if isinstance(exc, ConnectionError):
        return "CONNECTION_ERROR"
    if any(k in msg for k in ("connection", "refused", "dns", "unreachable")):
        return "CONNECTION_ERROR"
    if name in ("ClientConnectionError", "ServerDisconnectedError", "ClientConnectorError"):
        return "CONNECTION_ERROR"
    if any(code in msg for code in ("500", "502", "503")):
        return "SERVER_ERROR"
    if name == "ClientResponseError":
        status = getattr(exc, "status", 0)
        if status in (500, 502, 503):
            return "SERVER_ERROR"
        if status == 429:
            return "RATE_LIMITED"
    return "TIMEOUT"


def classify(exc: BaseException) -> str:
    outer = str(exc).lower()
    if any(p in outer for p in _CONTENT_LOWER):
        return "CONTENT_FAILURE"
    if type(exc).__name__ in STREAM_RUPTURE_NAMES:
        return "TRANSIENT_TRANSPORT"
    chain = walk_chain(exc)
    # Pass 2: a transport flap anywhere beats everything below it (5 s profile, not 120 s).
    if any(type(layer).__name__ in TRANSIENT_TRANSPORT_NAMES for layer in chain):
        return "TRANSIENT_TRANSPORT"
    # Pass 3: the most specific provider-shaped reading, outermost first.
    for layer in chain:
        mode = classify_single(layer)
        if mode != "TIMEOUT":
            return mode
    # Pass 4: only when every provider-shaped reading declined is it our own bug.
    if any(isinstance(layer, LOCAL_DEFECT_TYPES) for layer in chain):
        return "LOCAL_DEFECT"
    return "TIMEOUT"
