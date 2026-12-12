"""Exercise 3.2 — the hash-chained OperationContext (§8.3).

Every ``OperationContext`` carries ``context_hash``, the SHA-256 of all its other fields, and
``previous_hash``, the hash of the state it was advanced from. ``advance`` (op_context.py:1582)
is the only legal way to change phase; ``_compute_hash`` (op_context.py:842) is
``sha256(json.dumps(d, sort_keys=True, default=str))``. Here a state is a plain dict of
JSON-friendly values plus the two hash keys.

Left out: the real ``advance`` also stamps ``phase_entered_at`` with the clock, turns enums
into their names (``_context_to_hash_dict``, op_context.py:2191) and notifies observers. Pass a
timestamp in ``updates`` if you want one.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_2
Use only the standard library.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple

HASH_KEY = "context_hash"
PREV_KEY = "previous_hash"


def compute_hash(fields: Mapping[str, Any]) -> str:
    """The 64-character lowercase hex SHA-256 of ``json.dumps(fields, sort_keys=True,
    default=str)`` encoded as UTF-8: exactly ``_compute_hash``. Key insertion order must not
    matter; values JSON cannot encode are turned into ``str``."""
    raise NotImplementedError


def hash_of_state(state: Mapping[str, Any]) -> str:
    """The hash a state SHOULD carry: ``compute_hash`` of every key except ``context_hash``
    (``previous_hash`` is included, so the hash commits to the predecessor too)."""
    raise NotImplementedError


def genesis(**fields: Any) -> Dict[str, Any]:
    """A first state: ``fields`` plus ``previous_hash=None`` and a correct ``context_hash``.
    Raise ``ValueError`` if ``fields`` contains either hash key."""
    raise NotImplementedError


def advance(state: Mapping[str, Any], new_phase: str, table: Mapping[str, Iterable[str]],
            **updates: Any) -> Dict[str, Any]:
    """Return a NEW state in ``new_phase``; never modify ``state``.

    Raise ``ValueError`` whose message starts with ``"Illegal phase transition"`` unless
    ``new_phase in table.get(state["phase"], ())``. The new state has every field of the old,
    then ``phase=new_phase``, ``previous_hash=state["context_hash"]``, then ``updates`` applied
    (an update may not set either hash key: ``ValueError``), and a recomputed ``context_hash``.
    """
    raise NotImplementedError


def verify_chain(states: Sequence[Mapping[str, Any]]) -> Optional[Tuple[int, str]]:
    """Check a sequence of states that claims to be consecutive links of one chain.

    For each index i in order: first, if ``states[i]["context_hash"] != hash_of_state(states[i])``
    return ``(i, "hash_mismatch")``; then, for i > 0, if ``states[i]["previous_hash"] !=
    states[i-1]["context_hash"]`` return ``(i, "broken_link")``. The first state's
    ``previous_hash`` is not checked, so any suffix of a chain verifies. Return None when every
    check passes (an empty sequence verifies). O(total size of the states).
    """
    raise NotImplementedError
