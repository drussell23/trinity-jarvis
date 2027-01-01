"""Exercise 12.7 — monotonic refs over drop-oldest rings, the op-block lifecycle, and /expand (§92.5).

Three cockpit stores share one design: a bounded FIFO keyed by a ref ``<prefix><N>`` whose
counter never goes back. Reimplement it once and build the stores on it. The lines are at
jarvis 8204e1fb54:

* ``BoundedBodyStore`` (backend/core/ouroboros/battle_test/tool_render_store.py:210-353), refs
  ``t-N``, capacity from ``JARVIS_TOOL_RENDER_STORE_SIZE`` (:75-81, parsed at :160-185);
* ``OpBlockBuffer`` (battle_test/op_block_buffer.py:395-985), the three-state
  lifecycle ``OpBlockState`` (:109-135), ``start_op`` / ``append`` / ``commit`` /
  ``mark_expanded`` / ``discard_active`` (:582-732), ``find_by_op_id`` (:748-757) and the
  eviction that prunes the active index (:974-985), capacity ``JARVIS_OP_BLOCK_BUFFER_SIZE``
  (:93-101, :304-316);
  Its blocks are named by ``_next_ref`` (:555-580) with the event spine's ``o-N``, or with the
  operation's own id when no number can be had;
* ``DiffArchive`` (battle_test/diff_archive.py:378-692), refs ``d-N``, with the frozen-once-terminal
  ``mark_applied`` (:517-564) over ``DiffOutcome`` (:97-130), capacity ``JARVIS_DIFF_ARCHIVE_SIZE``
  (:81-89, :321-337);
* and the prefix router of the ``/expand`` REPL verb (battle_test/serpent_flow.py:8568-8636,
  op-id fallback :8917-8930).

Left out: the fan-out fields and ``register_parent`` of the op buffer, the transcript spine each
store notifies, summaries, lexers, timestamps, verify outcomes and the review branch of a diff,
and the five other ref families ``/expand`` routes (``n-``, ``p-``, ``q-``, ``b-``, ``a-``).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xii -k ex_12_7
Use only the standard library.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

TOOL_PREFIX, DIFF_PREFIX, OP_PREFIX = "t-", "d-", "o-"
# (default, min, max) capacity of each store.
TOOL_SIZE = (50, 1, 10_000)
DIFF_SIZE = (30, 1, 1_000)
OP_SIZE = (50, 1, 5_000)

BUFFERING, COMMITTED, EXPANDED = "buffering", "committed", "expanded"
DIFF_OUTCOMES = ("pending", "applied", "rejected", "superseded", "failed")
OTHER_PREFIXES = ("n-", "p-", "q-", "b-", "a-")


def capacity_from_env(raw: Optional[str], default: int, lo: int, hi: int) -> int:
    """Parse a capacity env value as the three stores do.

    ``None`` or blank (after ``strip``) -> ``default``; not an ``int`` literal (``"3.5"``,
    ``"abc"``) -> ``default``; below ``lo`` -> ``lo``; above ``hi`` -> ``hi``; else the int.
    """
    raise NotImplementedError


class RefRing:
    """A bounded FIFO of values keyed by monotonic refs ``f"{prefix}{n}"``, n = 1, 2, ...

    ``capacity`` below 1 is raised to 1. ``on_evict(ref, value)``, if given, is called for each
    entry evicted for capacity (not for ``pop`` or ``clear``). The counter is never reset, not even
    by ``clear``, so a ref that ``add`` issued names its original entry or nothing.
    """

    def __init__(self, prefix: str, capacity: int,
                 on_evict: Optional[Callable[[str, Any], None]] = None) -> None:
        raise NotImplementedError

    def add(self, value: Any) -> str:
        """``put`` the value under a fresh ref and return the ref. O(1) amortised."""
        raise NotImplementedError

    def put(self, ref: str, value: Any) -> str:
        """Insert at the newest end under a name the caller chose, then evict oldest entries until the
        size is at most ``capacity`` (so the new value always survives). An entry already under that
        name is removed first, without ``on_evict``. The counter does not move. Return ``ref``.
        O(1) amortised."""
        raise NotImplementedError

    def get(self, ref: Any) -> Any:
        """The value under ``ref``, or None (unknown, evicted, removed, or not a str). O(1)."""
        raise NotImplementedError

    def replace(self, ref: str, value: Any) -> bool:
        """Replace the value of a resident ref in place, keeping its position in eviction order.
        False if the ref is not resident. O(1)."""
        raise NotImplementedError

    def pop(self, ref: str) -> Any:
        """Remove and return the value of a resident ref, or None. O(1)."""
        raise NotImplementedError

    def clear(self) -> None:
        raise NotImplementedError

    def refs(self) -> Tuple[str, ...]:
        """Resident refs, oldest first."""
        raise NotImplementedError

    @property
    def next_seq(self) -> int:
        """The number the next ``add`` will use."""
        raise NotImplementedError

    def __len__(self) -> int:
        raise NotImplementedError


class OpNumbers:
    """The event spine's ``o-`` numbers as the op buffer sees them: ``op_events.ref_for``
    (governance/op_events.py:85) over ``event_spine.new_id``. One counter, never reset. An op keeps the
    number it was first given, for the newest ``remember`` ops (the one numbered first is forgotten first).
    """

    def __init__(self, remember: int = 512) -> None:
        raise NotImplementedError

    def new(self) -> str:
        """The next ``o-N``. O(1)."""
        raise NotImplementedError

    def ref_for(self, op_id: str) -> Optional[str]:
        """The op's ``o-N``, given on first asking; None for an empty id. O(1)."""
        raise NotImplementedError


class OpBlocks:
    """``OpBlockBuffer`` on a RefRing whose refs come from ``numbers`` (None: this process has no spine).

    A block is the dict ``{"ref", "op_id", "lines": tuple, "summary": str, "state": str}``.
    The active index maps an op id to the ref of its BUFFERING block. Blocks are immutable to
    callers: return copies (or treat the dicts as frozen) and update by ``replace``.
    """

    def __init__(self, capacity: int = OP_SIZE[0], numbers: Optional[OpNumbers] = None) -> None:
        raise NotImplementedError

    def start(self, op_id: Any) -> Optional[str]:
        """Begin buffering. The op id is ``str(op_id)`` (None -> ""); an empty one -> None.
        Every method of this class converts op ids the same way. If the op already has a BUFFERING
        block, return its ref (idempotent). Otherwise add a new BUFFERING block, index it, and
        return its ref. Its ref is the op's ``numbers.ref_for``; if a block is still resident under that,
        ``numbers.new()``. With no numbers, or when that name is taken too, it is the op id itself, and an
        earlier block of that name is replaced. Never invent an ``o-N`` here. Evicting a BUFFERING block whose op still indexes *that* ref removes
        the op from the active index (its later ``append`` returns False)."""
        raise NotImplementedError

    def append(self, op_id: Any, line: Any) -> bool:
        """Append ``str(line)`` (None -> "") to the op's BUFFERING block; False if none."""
        raise NotImplementedError

    def commit(self, op_id: Any, summary: Any) -> Optional[Dict[str, Any]]:
        """Remove the op from the active index and make its block COMMITTED with ``summary``;
        return the block, or None if the op was not active. A later ``start`` opens a new block."""
        raise NotImplementedError

    def discard(self, op_id: Any) -> Optional[Dict[str, Any]]:
        """Drop a BUFFERING block from the index and the ring; return it, or None."""
        raise NotImplementedError

    def mark_expanded(self, ref: Any) -> Optional[Dict[str, Any]]:
        """COMMITTED -> EXPANDED; any other state is returned unchanged; None if not resident."""
        raise NotImplementedError

    def lookup(self, ref: Any) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def find_by_op(self, op_id: Any) -> Tuple[Dict[str, Any], ...]:
        """Every resident block of ``op_id``, oldest first (an op started twice has two)."""
        raise NotImplementedError

    def active(self) -> Tuple[str, ...]:
        """Active op ids, in the order they were (last) indexed."""
        raise NotImplementedError

    def refs(self) -> Tuple[str, ...]:
        raise NotImplementedError


class Diffs:
    """``DiffArchive`` reduced to its apply outcome, on a RefRing with prefix ``d-``."""

    def __init__(self, capacity: int = DIFF_SIZE[0]) -> None:
        raise NotImplementedError

    def add(self, op_id: str) -> str:
        """Archive a diff for ``op_id`` with outcome "pending"; return its ref."""
        raise NotImplementedError

    def mark_applied(self, ref: Any, outcome: Any) -> Optional[str]:
        """Move the outcome and return the outcome now stored, or None if ``ref`` is not resident.

        ``outcome`` is coerced: a str equal (after ``strip().lower()``) to one of DIFF_OUTCOMES
        is that outcome, anything else is "pending". Every outcome except "pending" is terminal,
        "superseded" included. Once terminal the outcome is frozen: later calls change nothing.
        """
        raise NotImplementedError

    def outcome(self, ref: Any) -> Optional[str]:
        raise NotImplementedError

    def refs(self) -> Tuple[str, ...]:
        raise NotImplementedError


def expand(arg: str, tools: RefRing, diffs: Diffs, ops: OpBlocks) -> Tuple[str, Any]:
    """Route ``/expand <arg>`` by prefix.

    ``arg`` is stripped first. "" -> ("summary", None). ``t-`` -> ("tool", tools.get(arg)).
    ``d-`` -> ("diff", diffs.outcome(arg)). ``o-`` -> ("op", block) where the block is looked up
    and, if resident, passed through ``mark_expanded``; ("op", None) otherwise. A prefix in
    OTHER_PREFIXES -> ("other", None). Anything else is an op id: ("op", block) for the newest
    resident block whose op id equals it exactly (marked expanded as above), or ("op", None).
    """
    raise NotImplementedError
