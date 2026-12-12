"""Reference solution for Exercise 1.1."""
from __future__ import annotations

import hashlib
import uuid
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

OP_PREFIX = "op-"
ORIGIN_CAUSAL = "cau"
ORIGIN_DEFAULT = "jarvis"

DEDUP_WINDOW_S = 600.0
VOICE_DEDUP_WINDOW_S = 300.0

_MASK48 = (1 << 48) - 1


class Uuid7Generator:
    def __init__(self, clock_ns: Callable[[], int], randbits: Callable[[int], int]) -> None:
        self._clock_ns = clock_ns
        self._randbits = randbits
        self._last_ms: Optional[int] = None

    def uuid7(self) -> uuid.UUID:
        ms = self._clock_ns() // 10**6
        # The clock bump: a millisecond already used (or a clock that went back) is replaced by the
        # next unused one, so ids are strictly increasing even within one millisecond.
        if self._last_ms is not None and ms <= self._last_ms:
            ms = self._last_ms + 1
        self._last_ms = ms
        value = (ms & _MASK48) << 80 | self._randbits(76)
        # What uuid6.UUID(int=..., version=7) does: the variant overwrites two random bits (62-63),
        # the version fills bits 76-79, which are zero here because the random part is 76 bits.
        value &= ~(0xC000 << 48)
        value |= 0x8000 << 48
        value &= ~(0xF000 << 64)
        value |= 7 << 76
        return uuid.UUID(int=value)


def operation_id(gen: Uuid7Generator, origin: str = ORIGIN_DEFAULT) -> str:
    return f"{OP_PREFIX}{gen.uuid7()}-{origin}"


def parse_operation_id(op_id: str) -> Tuple[uuid.UUID, str]:
    if not isinstance(op_id, str) or not op_id.startswith(OP_PREFIX):
        raise ValueError(f"not an op id: {op_id!r}")
    body = op_id[len(OP_PREFIX):]
    text, sep, origin = body[:36], body[36:37], body[37:]
    if sep != "-" or not origin:
        raise ValueError(f"no origin after the uuid: {op_id!r}")
    try:
        u = uuid.UUID(text)
    except ValueError as exc:
        raise ValueError(f"bad uuid in {op_id!r}") from exc
    if str(u) != text.lower() or u.version != 7:
        raise ValueError(f"not a hyphenated UUIDv7: {op_id!r}")
    return u, origin


def timestamp_ms(op_id: str) -> int:
    return parse_operation_id(op_id)[0].int >> 80


def dedup_key(source: str, target_files: Sequence[str], evidence: Dict[str, Any]) -> str:
    sig = evidence.get("signature", "")
    raw = f"{source}|{'|'.join(sorted(target_files))}|{sig}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


class DedupWindow:
    def __init__(self, window_s: float = DEDUP_WINDOW_S, voice_window_s: float = VOICE_DEDUP_WINDOW_S) -> None:
        self._window = window_s
        self._voice_window = voice_window_s
        self._seen: Dict[str, float] = {}

    def register(self, key: str, now: float) -> None:
        self._seen[key] = now

    def is_duplicate(self, key: str, source: str, now: float) -> bool:
        window = self._voice_window if source == "voice_human" else self._window
        if window <= 0.0:
            return False
        last = self._seen.get(key)
        return last is not None and (now - last) < window
