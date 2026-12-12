"""Exercise 6.2 — classifying a provider failure by walking the exception chain (§40.7).

Reimplement ``FailbackStateMachine.classify_exception`` and ``_walk_exception_chain``
(backend/core/ouroboros/governance/candidate_generator.py:2580, :2666, :2191). Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-vi -k ex_6_2
Use only the standard library.

Simplifications: modes are returned as strings; ``StreamRuptureError`` and
``StreamBudgetTooShortError`` are recognised by class NAME (the real code uses ``isinstance``
against its own classes); the ``JARVIS_LOCAL_DEFECT_CLASSIFICATION_ENABLED`` flag is assumed on
(its default).
"""
from __future__ import annotations

from typing import Tuple

# candidate_generator.py:1820-1827, compared case-insensitively against str(outermost).
CONTENT_FAILURE_PATTERNS = frozenset({
    "diff_apply_failed", "stale_diff", "schema_invalid", "no_candidates", "validate_diff",
    "StaleDiffError",
})

# Class names of transport flaps (:2150-2159).
TRANSIENT_TRANSPORT_NAMES = frozenset({
    "RemoteProtocolError", "ClosedResourceError", "ProtocolError", "LocalProtocolError",
    "IncompleteRead", "StreamConsumed", "StreamClosed", "ResponseNotRead",
})

STREAM_RUPTURE_NAMES = frozenset({"StreamRuptureError", "StreamBudgetTooShortError"})

# Types that can only be a bug in O+V itself (:2126-2133). Matched with isinstance.
LOCAL_DEFECT_TYPES: Tuple[type, ...] = (
    TypeError, AttributeError, NameError, ImportError, IndentationError, SyntaxError,
)

MAX_CHAIN_DEPTH = 8


def walk_chain(exc: BaseException, max_depth: int = MAX_CHAIN_DEPTH) -> Tuple[BaseException, ...]:
    """The exception chain, outermost first.

    From each exception follow ``__cause__`` if it is set, otherwise ``__context__`` (even when
    ``__suppress_context__`` is True: the real walker ignores that flag). Stop at None, after
    ``max_depth`` exceptions, or when an exception already in the chain comes round again
    (compare by identity). O(max_depth) time and space.
    """
    raise NotImplementedError


def classify_single(exc: BaseException) -> str:
    """Classify ONE exception, no chain walking. With ``name = type(exc).__name__`` and
    ``msg = str(exc).lower()``, the first rule that fires wins:

    1. name == "TemporalBudgetShedError" or "temporal_load_shed" in msg -> TEMPORAL_SHED
    2. name == "DoublewordInfraError": its ``status_code`` (default 0) 429 -> RATE_LIMITED,
       500/502/503 -> SERVER_ERROR, anything else falls through to rule 3
    3. name == "CircuitBreakerOpen" -> RATE_LIMITED
    4. "429", "rate" or "too many" in msg -> RATE_LIMITED
    5. "tool_loop_budget_exceeded" or "tool_loop_context_overflow" in msg -> CONTEXT_OVERFLOW
    6. isinstance(exc, ConnectionError) -> CONNECTION_ERROR
    7. "connection", "refused", "dns" or "unreachable" in msg -> CONNECTION_ERROR
    8. name in {ClientConnectionError, ServerDisconnectedError, ClientConnectorError}
       -> CONNECTION_ERROR
    9. "500", "502" or "503" in msg -> SERVER_ERROR
    10. name == "ClientResponseError": its ``status`` (default 0) 500/502/503 -> SERVER_ERROR,
        429 -> RATE_LIMITED
    11. otherwise TIMEOUT (the real code lists three explicit timeout tests first; they also
        return TIMEOUT, so they change nothing)
    """
    raise NotImplementedError


def classify(exc: BaseException) -> str:
    """The failure mode of ``exc``, in four passes:

    1. a content-failure pattern in str(exc) of the OUTERMOST exception -> CONTENT_FAILURE;
       then a class name in STREAM_RUPTURE_NAMES (outermost only) -> TRANSIENT_TRANSPORT
    2. any layer of walk_chain(exc) whose class name is in TRANSIENT_TRANSPORT_NAMES
       -> TRANSIENT_TRANSPORT
    3. the first layer, outermost first, whose classify_single is not TIMEOUT -> that mode
    4. any layer that is an instance of LOCAL_DEFECT_TYPES -> LOCAL_DEFECT; otherwise TIMEOUT
    """
    raise NotImplementedError
