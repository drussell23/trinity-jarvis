"""The ``oracle:`` section of the policy, checked whole. Missing, off or unsound (said once): no code map,
and who asks gets what a plain search of the files finds."""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

from backend.core import policy_file
from backend.core.code_map.refresh import Bounds
from backend.core.code_map.store import Limits
from backend.core.helper_program import Terms

logger = logging.getLogger("JARVIS.CodeMap")
SECTION, PROTOCOL, JUDGE = "oracle", "jarvis-code-map/1", "oracle"
_COUNTS = ("max_response_bytes", "max_nodes_per_query", "max_hops", "sqlite_mmap_bytes", "sqlite_cache_kib",
           "batch_files", "batch_bytes", "max_frame_bytes")
_NUMBERS = ("idle_unload_s", "query_timeout_ms", "max_worker_rss_mb", "list_timeout_s", "start_timeout_s",
            "handshake_timeout_s", "stop_grace_s")
_said = False


@dataclass(frozen=True)
class Policy:
    counts: Dict[str, int]
    numbers: Dict[str, float]
    link: Dict[str, float]          # reconnect_base_s, reconnect_cap_s, heartbeat_s
    restart: Dict[str, float]       # base_s, cap_s, limit, window_s

    @property
    def limits(self) -> Limits:
        return Limits(self.counts["sqlite_mmap_bytes"], self.counts["sqlite_cache_kib"])

    @property
    def bounds(self) -> Bounds:
        return Bounds(self.counts["batch_files"], self.counts["batch_bytes"], self.numbers["max_worker_rss_mb"],
                      self.numbers["list_timeout_s"])

    @property
    def terms(self) -> Terms:
        return Terms(PROTOCOL, JUDGE, self.numbers["idle_unload_s"], self.numbers["handshake_timeout_s"],
                     self.numbers["stop_grace_s"], self.counts["max_frame_bytes"])


def _number(raw: Mapping[str, Any], name: str) -> float:
    value = raw.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a number above zero, not {value!r}")
    return float(value)


def _count(raw: Mapping[str, Any], name: str) -> int:
    value = _number(raw, name)
    if value != int(value):
        raise ValueError(f"{name} must be a whole number, not {value!r}")
    return int(value)


def _group(raw: Mapping[str, Any], name: str, *keys: str) -> Dict[str, float]:
    found = raw.get(name)
    if not isinstance(found, Mapping):
        raise ValueError(f"{name} is not declared")
    return {key: _number(found, key) for key in keys}


def parse(raw: Mapping[str, Any]) -> Policy:
    """*raw* as a Policy; ValueError names the first thing that is wrong."""
    found = Policy({n: _count(raw, n) for n in _COUNTS}, {n: _number(raw, n) for n in _NUMBERS},
                   _group(raw, "link", "reconnect_base_s", "reconnect_cap_s", "heartbeat_s"),
                   _group(raw, "restart", "base_s", "cap_s", "limit", "window_s"))
    if found.counts["max_response_bytes"] >= found.counts["max_frame_bytes"]:
        raise ValueError("max_response_bytes must leave room in a frame of max_frame_bytes")
    return found


def current() -> Optional[Policy]:
    """The policy in force, or None: switched off, or unsound (said once)."""
    global _said
    try:
        raw = policy_file.section(SECTION)
        return parse(raw) if raw.get("enabled") is True else None
    except Exception as exc:  # noqa: BLE001 -- unreadable or unsound: no code map
        if not _said:
            _said = True
            logger.warning("[CodeMap] the policy's %s section is unsound (%s): no code map", SECTION, exc)
        return None
