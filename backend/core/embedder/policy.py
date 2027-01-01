"""The ``embedder:`` section of the policy, checked whole.

A block that is missing or malformed is no embedder at all, said once: callers
then do what they do whenever vectors are not available (words alone).
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

from backend.core import policy_file

logger = logging.getLogger("JARVIS.Embedder")
SECTION = "embedder"
POOLINGS = ("cls", "mean")
_said = False


@dataclass(frozen=True)
class Policy:
    how: Dict[str, Any]     # VectorSpace's fields, but for the weights' digest
    weights_repo: str       # where the model's files were downloaded from: names their folder on disk
    timeout_ms: Dict[str, float]   # by lane
    idle_unload_s: float
    start_timeout_s: float
    handshake_timeout_s: float
    stop_grace_s: float
    link: Dict[str, float]         # reconnect_base_s, reconnect_cap_s, heartbeat_s
    restart: Dict[str, float]      # base_s, cap_s, limit, window_s
    background_slice_ms: float
    terminate_over_ms: float
    max_terminations: int
    max_batch_size: int
    max_batch_tokens: int
    max_frame_bytes: int
    cache_bytes: int


def _mapping(raw: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    found = raw.get(name)
    if not isinstance(found, Mapping):
        raise ValueError(f"{name} is not declared")
    return found


def _number(raw: Mapping[str, Any], name: str, *, zero: bool = False) -> float:
    value = raw.get(name)
    sound = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if not sound or value < 0 or (value == 0 and not zero):
        raise ValueError(f"{name} must be a number {'of zero or more' if zero else 'above zero'}, not {value!r}")
    return float(value)


def _count(raw: Mapping[str, Any], name: str) -> int:
    value = _number(raw, name)
    if value != int(value):
        raise ValueError(f"{name} must be a whole number, not {value!r}")
    return int(value)


def _how(space: Mapping[str, Any]) -> Dict[str, Any]:
    model, pooling, normalized = space.get("model_id"), space.get("pooling"), space.get("normalized")
    if not isinstance(model, str) or not model:
        raise ValueError("model_id must name the model")
    if pooling not in POOLINGS:
        raise ValueError(f"pooling must be one of {POOLINGS}, not {pooling!r}")
    if not isinstance(normalized, bool):
        raise ValueError(f"normalized must be true or false, not {normalized!r}")
    return {"model_id": model, "dim": _count(space, "dim"), "normalized": normalized,
            "max_tokens": _count(space, "max_tokens"), "pooling": pooling}


def _repo(raw: Mapping[str, Any]) -> str:
    value = raw.get("weights_repo")
    if not isinstance(value, str) or "/" not in value:
        raise ValueError(f"weights_repo must be owner/name, not {value!r}")
    return value


def parse(raw: Mapping[str, Any]) -> Policy:
    """*raw* as a Policy; ValueError names the first thing that is wrong."""
    lanes = _mapping(raw, "lanes")
    counts = {n: _count(raw, n) for n in ("max_terminations", "max_batch_size", "max_batch_tokens",
                                          "max_frame_bytes", "cache_bytes")}
    seconds = {n: _number(raw, n) for n in ("idle_unload_s", "start_timeout_s", "handshake_timeout_s",
                                               "stop_grace_s", "background_slice_ms")}
    link, restart = _mapping(raw, "link"), _mapping(raw, "restart")
    found = Policy(how=_how(_mapping(raw, "space")), weights_repo=_repo(raw), **counts, **seconds,
                   timeout_ms={n: _number(_mapping(lanes, n), "timeout_ms") for n in ("interactive", "background")},
                   link={n: _number(link, n) for n in ("reconnect_base_s", "reconnect_cap_s", "heartbeat_s")},
                   restart={**{n: _number(restart, n) for n in ("base_s", "cap_s", "window_s")},
                            "limit": _count(restart, "limit")},
                   terminate_over_ms=_number(raw, "terminate_over_ms", zero=True))
    if found.max_batch_tokens < found.how["max_tokens"]:
        raise ValueError("max_batch_tokens is less than one text of max_tokens")
    return found


def current() -> Optional[Policy]:
    """The policy in force, or None: switched off, or unsound (said once)."""
    global _said
    try:
        raw = policy_file.section(SECTION)
        return parse(raw) if raw.get("enabled") is True else None
    except Exception as exc:  # noqa: BLE001 -- unreadable or unsound: no embedder
        if not _said:
            _said = True
            logger.warning("[Embedder] the policy's %s section is unsound (%s): no embedder", SECTION, exc)
        return None
