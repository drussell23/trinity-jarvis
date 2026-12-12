"""Reference solution for Exercise 3.2."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple

HASH_KEY = "context_hash"
PREV_KEY = "previous_hash"


def compute_hash(fields: Mapping[str, Any]) -> str:
    # sort_keys makes the bytes independent of insertion order; default=str covers datetimes etc.
    canonical = json.dumps(dict(fields), sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def hash_of_state(state: Mapping[str, Any]) -> str:
    return compute_hash({k: v for k, v in state.items() if k != HASH_KEY})


def genesis(**fields: Any) -> Dict[str, Any]:
    if HASH_KEY in fields or PREV_KEY in fields:
        raise ValueError("genesis fields may not set the hash keys")
    out: Dict[str, Any] = dict(fields)
    out[PREV_KEY] = None
    out[HASH_KEY] = hash_of_state(out)
    return out


def advance(state: Mapping[str, Any], new_phase: str, table: Mapping[str, Iterable[str]],
            **updates: Any) -> Dict[str, Any]:
    allowed = set(table.get(state["phase"], ()))
    if new_phase not in allowed:
        raise ValueError(
            f"Illegal phase transition: {state['phase']} -> {new_phase}. "
            f"Allowed: {sorted(allowed) if allowed else '(terminal)'}")
    if HASH_KEY in updates or PREV_KEY in updates:
        raise ValueError("an update may not set the hash keys")
    out: Dict[str, Any] = dict(state)          # a copy: the old state stays valid for its holders
    out["phase"] = new_phase
    out[PREV_KEY] = state[HASH_KEY]            # the chain link
    out.update(updates)
    out[HASH_KEY] = ""                         # placeholder, excluded from the hash anyway
    out[HASH_KEY] = hash_of_state(out)
    return out


def verify_chain(states: Sequence[Mapping[str, Any]]) -> Optional[Tuple[int, str]]:
    for i, s in enumerate(states):
        if s.get(HASH_KEY) != hash_of_state(s):
            return i, "hash_mismatch"
        if i > 0 and s.get(PREV_KEY) != states[i - 1].get(HASH_KEY):
            return i, "broken_link"
    return None
