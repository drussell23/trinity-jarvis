"""Exercise 1.1 — operation identity: UUIDv7 op ids and the intake dedup key (§1.4, §1.2).

§1.2 says "every operation has an identifier"; §1.4 shows the id is ``op-<uuidv7>-<origin>``
(``operation_id.py:33-49``) and that the router drops an envelope whose dedup key it saw inside
the dedup window (``intake/intent_envelope.py:372``, ``intake/unified_intake_router.py:3447``).
Rebuild both, with an injectable clock and random source so the behaviour is testable.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-i -k ex_1_1
Use only the standard library.
"""
from __future__ import annotations

import uuid
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

#: The id prefix and the origins the code mints (operation_id.py:33; intent_envelope.py:398-400).
OP_PREFIX = "op-"
ORIGIN_CAUSAL = "cau"      # an intake envelope's causal id, which becomes the op id
ORIGIN_DEFAULT = "jarvis"  # generate_operation_id's default origin

#: Dedup windows of IntakeRouterConfig (unified_intake_router.py:1181-1182), in seconds.
DEDUP_WINDOW_S = 600.0
VOICE_DEDUP_WINDOW_S = 300.0

_MASK48 = (1 << 48) - 1


class Uuid7Generator:
    """UUIDv7 as the ``uuid6`` package (2025.0.1) that jarvis calls builds it.

    ``clock_ns()`` returns Unix time in nanoseconds; ``randbits(k)`` returns a k-bit integer.
    """

    def __init__(self, clock_ns: Callable[[], int], randbits: Callable[[int], int]) -> None:
        raise NotImplementedError

    def uuid7(self) -> uuid.UUID:
        """Return the next UUIDv7.

        Algorithm: ``ms = clock_ns() // 10**6``. If a previous id exists and ``ms`` is not greater
        than the previous id's millisecond value, use previous + 1 instead (the clock is "bumped"
        forward, so a frozen or backwards clock still yields strictly increasing ids). Remember the
        value used. The 128-bit integer is ``(ms & (2**48 - 1)) << 80 | randbits(76)``; then set the
        RFC 4122 variant (bits 62-63 become binary 10) and the version nibble (bits 76-79 become 7),
        exactly as ``uuid6.UUID(int=..., version=7)`` does, and return ``uuid.UUID(int=...)``. (The
        standard library's ``uuid.UUID(version=7)`` refuses version 7 before Python 3.14.) O(1).
        """
        raise NotImplementedError


def operation_id(gen: Uuid7Generator, origin: str = ORIGIN_DEFAULT) -> str:
    """``op-<uuidv7>-<origin>``, the format of ``generate_operation_id``. O(1)."""
    raise NotImplementedError


def parse_operation_id(op_id: str) -> Tuple[uuid.UUID, str]:
    """Split an op id into (uuid, origin).

    The id is ``"op-"``, then a 36-character hyphenated UUID, then ``"-"``, then a non-empty origin
    (the origin may itself contain hyphens). Raise ``ValueError`` for anything else, including a
    UUID whose version is not 7.
    """
    raise NotImplementedError


def timestamp_ms(op_id: str) -> int:
    """The Unix millisecond value stored in the id's top 48 bits. Raises ``ValueError`` like
    :func:`parse_operation_id`."""
    raise NotImplementedError


def dedup_key(source: str, target_files: Sequence[str], evidence: Dict[str, Any]) -> str:
    """The router's dedup key (``intent_envelope.py:372-375``).

    SHA-256 of ``f"{source}|{'|'.join(sorted(target_files))}|{sig}"`` (UTF-8), where ``sig`` is
    ``evidence.get("signature", "")``; return the first 32 hex characters. File order must not matter.
    """
    raise NotImplementedError


class DedupWindow:
    """The router's in-memory dedup registry (``_is_duplicate`` / ``_register_dedup``).

    ``register(key, now)`` records ``now`` for ``key``. ``is_duplicate(key, source, now)`` is True iff
    the key was registered at time t with ``now - t < window``, where the window is
    ``VOICE_DEDUP_WINDOW_S`` for source ``"voice_human"`` and ``DEDUP_WINDOW_S`` otherwise. A window of
    0 or less disables dedup (never a duplicate). Both are O(1).
    """

    def __init__(self, window_s: float = DEDUP_WINDOW_S, voice_window_s: float = VOICE_DEDUP_WINDOW_S) -> None:
        raise NotImplementedError

    def register(self, key: str, now: float) -> None:
        raise NotImplementedError

    def is_duplicate(self, key: str, source: str, now: float) -> bool:
        raise NotImplementedError
