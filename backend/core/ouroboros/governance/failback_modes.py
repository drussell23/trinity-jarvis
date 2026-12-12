"""failback_modes - the identities the failover state machine is built on.

``FailbackState`` and ``FailureMode`` used to be defined in
``candidate_generator``. That module is the BEHAVIOR half of the
un-quarantine blueprint (``_governance_state``: "State is persistent,
Behavior is hot"): the ``FailbackStateMachine`` lives across an
``importlib.reload(candidate_generator)`` in the process-lifetime
``GeneratorState`` -- but its enums were reborn on every reload. After one,
a failure classified by the new code (``FailureMode.TRANSIENT_TRANSPORT``,
new class) reached a machine whose ``_RECOVERY_PARAMS`` were keyed by the
old class: the lookup missed and EVERY failure took the TIMEOUT profile
(45 s, not 5 s), and ``mode is FailureMode.X`` was False for equal names
(2026-11-30: "misclassified -- got FailureMode.TRANSIENT_TRANSPORT").

So the identities live here, in a module that is never reloaded
(``module_hot_reloader.DEFAULT_QUARANTINE``), and ``candidate_generator``
imports them: a reload of the behavior finds the same classes.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

from enum import Enum, auto

__all__ = ["FailbackState", "FailureMode"]


class FailbackState(Enum):
    """States in the failover/failback state machine."""

    PRIMARY_READY = auto()
    FALLBACK_ACTIVE = auto()
    PRIMARY_DEGRADED = auto()
    QUEUE_ONLY = auto()


class FailureMode(Enum):
    """Classification of provider failure for recovery prediction.

    Different failure modes have vastly different recovery profiles:
    rate limits clear in seconds, connection errors take minutes to hours.
    The FSM uses this to predict when the primary will be available again,
    minimizing expensive fallback spend (Manifesto §5 — deterministic routing).
    """

    RATE_LIMITED = auto()       # 429, CircuitBreakerOpen — seconds to recover
    TIMEOUT = auto()            # Request/connection timeout — minutes
    SERVER_ERROR = auto()       # 500/502/503 — minutes
    CONNECTION_ERROR = auto()   # Can't reach host — minutes to hours
    CONTENT_FAILURE = auto()    # Bad output, infra healthy — no penalty
    CONTEXT_OVERFLOW = auto()   # Tool loop prompt exceeded char limit — immediate fallback
    TRANSIENT_TRANSPORT = auto()  # HTTP/2 disconnect, premature stream close — seconds
    TEMPORAL_SHED = auto()      # Temporal Veto fast-fail — NOT a DW health fact;
    #                             zero primary penalty, zero retry, immediate cascade.
    #                             The op's budget was too tight for any DW lane; the
    #                             NEXT op with a normal budget must still use DW.
    LOCAL_DEFECT = auto()       # A bug in OUR code on the primary call path —
    #                             TypeError/AttributeError/NameError/ImportError.
    #                             NOT a provider fact at all. Every unrecognised
    #                             exception used to land on the TIMEOUT default,
    #                             so ONE signature drift locked DoubleWord out
    #                             (should_attempt_primary False after a single
    #                             occurrence) and silently billed every
    #                             subsequent op to Claude — with the logs
    #                             blaming an upstream that was never asked.
    #                             Zero primary penalty; still cascades so the
    #                             op is not dropped; logged at ERROR because
    #                             this one is ours to fix.
