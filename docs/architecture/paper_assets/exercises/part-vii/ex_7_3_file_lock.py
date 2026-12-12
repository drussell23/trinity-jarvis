"""Exercise 7.3 — the intake file lock: all-or-nothing claims, a liveness-gated TTL, release (§46).

Reimplement the file lock of ``UnifiedIntakeRouter``
(backend/core/ouroboros/governance/intake/unified_intake_router.py, jarvis 9d0399add4):
``claim_files`` (:3308), ``_live_holder_locked`` (:3248), ``_holder_live`` (:3235),
``_file_key`` (:3275), ``_drop_file_claims`` (:3350), the wait lists and ``release_op`` (:3384),
and the re-admission order ``_rearbitration_key`` (:843).

Left out: the async ``ingest`` around it (dedup, WAL, load gates, ``_settle_file_claims``), and the
re-admission itself. Here ``release`` returns the waiters in the order the router would re-ingest them.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_3
Use only the standard library. (No ``from __future__ import annotations`` here: the test loader does not
register the module in ``sys.modules``, which ``dataclass`` needs for string annotations.)
"""

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

# JARVIS_FILE_LOCK_TTL_S default (unified_intake_router.py:1334).
DEFAULT_TTL_S = 300.0

# Source tiers and urgency boosts (unified_intake_router.py, the same tables as Exercise 7.1).
PRIORITY_MAP = {
    "voice_human": 0, "roadmap": 0, "test_failure": 1, "backlog": 2, "swe_bench_pro": 2,
    "ai_miner": 3, "architecture": 3, "exploration": 4, "capability_gap": 5,
    "runtime_health": 6,
}
URGENCY_BOOST = {"critical": 3, "high": 1, "normal": 0, "low": -1}
UNMAPPED_BASE = 99

# The human-primacy predicate (intake/intent_envelope.py:146-170).
SOVEREIGN_SOURCES = frozenset({"voice_human", "cli_emergency", "human_override", "operator_chat"})
OPERATOR_ORIGIN_KEY = "operator_origin"


@dataclass
class Signal:
    """A waiting intake signal: only the fields re-arbitration reads, plus a name for tests."""
    name: str
    source: str = "backlog"
    urgency: str = "normal"
    submitted_at: float = 0.0
    evidence: Optional[Dict[str, Any]] = None


def file_key(path: Any, project_root: Any) -> str:
    """One spelling per file (``_file_key``).

    ``str(path or "").strip()``; empty gives ``""``. A relative path is ``os.path.normpath``-ed
    (``./a.py`` and ``a.py`` are one key). An absolute path is resolved and made relative to the
    resolved ``project_root``; an absolute path outside the root is returned resolved and absolute.
    Never raises (on any error, return ``str(path or "")``).
    """
    raise NotImplementedError


def rearbitration_key(sig: Signal) -> Tuple[int, int, float]:
    """``(human, tier, age)`` for ordering waiters at release (``_rearbitration_key``).

    ``human`` is 0 if the source is in SOVEREIGN_SOURCES or ``evidence`` is a dict whose
    OPERATOR_ORIGIN_KEY is exactly ``True``, else 1. ``tier`` is
    ``PRIORITY_MAP.get(source, 99) - URGENCY_BOOST.get(urgency, 0)``. ``age`` is
    ``float(submitted_at or 0.0)``. Lower sorts first.
    """
    raise NotImplementedError


class FileLockRegistry:
    """The router's lock registry: ``file key -> (op_id, claimed_at)`` plus per-holder wait lists.

    ``is_live(op_id)`` stands for ``GovernedLoopService.op_is_live``; ``None``, or a call that
    raises, reads as "not live". ``clock`` is the monotonic clock. All registry reads and writes
    happen under one ``threading.Lock``, so ``claim`` is atomic across threads.
    """

    def __init__(self, ttl_s: float = DEFAULT_TTL_S,
                 is_live: Optional[Callable[[str], bool]] = None,
                 project_root: Any = ".",
                 clock: Callable[[], float] = time.monotonic) -> None:
        raise NotImplementedError

    def snapshot(self) -> Dict[str, Tuple[str, float]]:
        """A copy of the registry, ``{file key: (op_id, claimed_at)}``."""
        raise NotImplementedError

    def holder(self, path: Any) -> Optional[str]:
        """Who holds *path* now, applying the expiry rule exactly as a claim would.

        No entry: None. An entry whose age (``now - claimed_at``) is STRICTLY greater than the TTL
        and whose holder is not live is deleted (compare-and-delete: re-read the entry and delete
        only if it is still the one judged expired) and the file reads as free (None). Otherwise
        the holder's op id. O(1).
        """
        raise NotImplementedError

    def claim(self, op_id: str, files: Any) -> Optional[str]:
        """All-or-nothing claim (``claim_files``). Returns None on success, else the blocking holder.

        Normalise every path with ``file_key`` and drop empty keys. If ``op_id`` is empty or no key
        is left, return None and write nothing. Read the clock ONCE. Under the lock, walk the keys
        in order; the first key whose holder (expiry rule applied) is neither None nor ``op_id``
        is returned at once, with nothing written. Otherwise write ``(op_id, now)`` for every key:
        a re-claim by the same op extends its set and refreshes every timestamp it names.
        Never raises: an internal error returns None (fail-open). O(len(files)).
        """
        raise NotImplementedError

    def wait_behind(self, holder: str, sig: Signal) -> None:
        """Append *sig* to *holder*'s wait list (``_queued_behind.setdefault(holder, []).append``)."""
        raise NotImplementedError

    def waiters(self, holder: str) -> List[Signal]:
        """A copy of *holder*'s wait list, in arrival order ([] if none)."""
        raise NotImplementedError

    def release(self, op_id: str) -> List[Signal]:
        """The holder's terminal (``release_op``).

        Under the lock, delete every entry whose op id is still ``op_id`` (a file the TTL already
        gave to another op keeps the newer claim). Then pop the wait list in one step (a second
        release of the same op returns []) and return it sorted by ``rearbitration_key``, stable
        for ties. O(n + k log k) for n registry entries and k waiters.
        """
        raise NotImplementedError
