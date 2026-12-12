"""replay_ring - what an attached cockpit missed, said exactly, from one numbered ring.

The attach bridge kept what nobody heard only while NO cockpit was attached
(audit 2026-12-01). A cockpit that detached while another stayed attached
came back to a silent gap: the output was sent to the other one and kept for
no one, and nothing said it was missing. A daemon restart was not told apart
from a quiet stretch.

Every ambient render frame (``replay.kinds``: lines and markup -- history,
not state) is appended here and numbered: ``(daemon_session, seq)``, seq
contiguous from 1 within one run of the organism. A cockpit remembers the
last pair it received and sends it back when it reattaches; it is given
exactly the frames after it, and, when the ring had to let some go (its
bound, ``replay.max_frames``, or their age, ``replay.ttl_s``), exactly how
many. A cockpit that has never seen this run gets what no cockpit heard
(:meth:`ReplayRing.unheard`), as before.

State is not kept here, so it cannot crowd history out: telemetry ticks are
re-sent as they change, live tool blocks are re-sent by the bridge as they
stand, and the operations in flight travel in the hydration
(``active_ops``: :func:`active_ops_snapshot`).

Thread-safe: frames are appended from the publishers' threads and read on
the loop. Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, FrozenSet, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

_said_missing = False


def policy() -> Optional[Dict[str, Any]]:
    """``command_plane.replay``: ``kinds`` (frame types kept), ``max_frames``
    (>= 1), ``ttl_s`` (> 0), ``opening_lines`` (>= 0, how much of each
    running operation a joining cockpit is shown) and ``first_frame_wait_s``
    (> 0, how long a new cockpit's output is held for its resume point). None when it does not
    hold -- nothing is then kept or replayed, said once."""
    global _said_missing
    try:
        from backend.core import policy_file
        found = policy_file.section("command_plane")["replay"]
        kinds = found["kinds"]
        if not isinstance(kinds, list) or not kinds or not all(isinstance(k, str) and k.strip() for k in kinds):
            raise ValueError("replay.kinds is a list of frame types")
        out: Dict[str, Any] = {"kinds": frozenset(k.strip() for k in kinds)}
        for key, low in (("max_frames", 1), ("opening_lines", 0)):
            value = found[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < low:
                raise ValueError(f"replay.{key} is a whole number from {low}")
            out[key] = value
        for key in ("ttl_s", "first_frame_wait_s"):
            seconds = found[key]
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
                raise ValueError(f"replay.{key} is a number of seconds above 0")
            out[key] = float(seconds)
        return out
    except Exception as exc:  # noqa: BLE001
        if not _said_missing:
            _said_missing = True
            logger.warning("[ReplayRing] command_plane.replay does not hold (%s): nothing is kept for a "
                           "returning cockpit", exc)
        return None


@dataclass(frozen=True)
class Catchup:
    """What a cockpit is given on attach: *frames* (oldest first), how many it
    missed that are no longer kept (*lost*), and whether the organism it last
    saw is gone (*reset*: another run)."""

    frames: Tuple[Dict[str, Any], ...]
    lost: int
    reset: bool


class ReplayRing:
    """The numbered ring (module docstring)."""

    def __init__(self, session: str, *, max_frames: int, ttl_s: float,
                 kinds: FrozenSet[str], clock: Any = time.time) -> None:
        self.session = str(session)
        self._max = max_frames
        self._ttl = ttl_s
        self._kinds = kinds
        self._clock = clock
        self._lock = threading.Lock()
        self._frames: Deque[Tuple[int, float, Dict[str, Any]]] = deque()
        self._next = 1
        #: The highest seq written to at least one cockpit.
        self._heard = 0

    def keeps(self, msg: Mapping[str, Any]) -> bool:
        """Is *msg* history this ring keeps (an ambient frame of a kept kind)?"""
        return msg.get("type") in self._kinds and msg.get("addressed") is not True

    def append(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Number and keep *msg* when it is history; the numbered copy
        (``daemon_session``, ``seq``) to send, or None when it is not kept."""
        if not self.keeps(msg):
            return None
        with self._lock:
            now = self._clock()
            numbered = dict(msg, daemon_session=self.session, seq=self._next)
            self._frames.append((self._next, now, numbered))
            self._next += 1
            self._trim(now)
            return numbered

    def heard(self, seq: int) -> None:
        """At least one cockpit was given every frame up to *seq*."""
        with self._lock:
            self._heard = max(self._heard, int(seq))

    def _trim(self, now: float) -> None:
        """Let the oldest go, past the bound or past their age. Lock held."""
        while len(self._frames) > self._max:
            self._frames.popleft()
        while self._frames and now - self._frames[0][1] > self._ttl:
            self._frames.popleft()

    def _after(self, seq: int, before: int) -> Catchup:
        """Frames after *seq* and before *before*, and how many in that span
        are no longer kept. Lock held."""
        self._trim(self._clock())
        oldest = self._frames[0][0] if self._frames else self._next
        lost = max(0, min(oldest, before) - seq - 1)
        # History, said as such: when it HAPPENED (``ts``), replayed
        # (``backlogged``), and ambient -- this ring holds no one's private answer.
        frames = tuple(dict(f, backlogged=True, ts=ts, addressed=False)
                       for s, ts, f in self._frames if seq < s < before)
        return Catchup(frames, lost, False)

    @property
    def next_seq(self) -> int:
        with self._lock:
            return self._next

    def since(self, resume: Any, before: Optional[int] = None) -> Catchup:
        """What a cockpit that last saw *resume* (``{"daemon_session", "seq"}``)
        is given: the frames after it in this run; or, when it last saw
        another run (or nothing), what no cockpit heard, with ``reset`` when it
        had seen another run. Only frames numbered before *before*: from there
        on, the cockpit is already sent them live."""
        session, seq = _resume_point(resume)
        with self._lock:
            end = self._next if before is None else int(before)
            if session == self.session:
                return self._after(seq, end)              # a claim past the end yields nothing
            unheard = self._after(self._heard, end)
            return Catchup(unheard.frames, unheard.lost, session is not None)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {"session": self.session, "kept": len(self._frames), "next_seq": self._next,
                    "heard_through": self._heard}


def _resume_point(resume: Any) -> Tuple[Optional[str], int]:
    """``(daemon_session, seq)`` from a cockpit's resume claim; ``(None, 0)``
    when it makes none, or none of this shape (a cockpit's word is checked,
    never trusted: a seq past the end is read as the end)."""
    try:
        if not isinstance(resume, Mapping):
            return None, 0
        session, seq = resume.get("daemon_session"), resume.get("seq")
        if not isinstance(session, str) or not session.strip() or isinstance(seq, bool) or not isinstance(seq, int):
            return None, 0
        return session, max(0, seq)
    except Exception:  # noqa: BLE001
        return None, 0


def notices(catchup: Catchup) -> List[str]:
    """What a cockpit is told before its catch-up: what is missing, said --
    never a gapped history presented as whole."""
    said = []
    if catchup.reset:
        said.append("[dim]⋯ the organism has restarted since this cockpit last saw it: "
                    "what happened before is not kept[/dim]")
    if catchup.lost:
        said.append(f"[dim]⋯ {catchup.lost} line(s) of output were not kept while this cockpit was away[/dim]")
    return said


def active_ops_snapshot(opening_lines: int) -> List[Dict[str, Any]]:
    """The operations running now, as a cockpit joining mid-way needs them:
    each one's opening lines (how it started), its summary so far and its age
    -- from the op blocks the organism renders (``op_block_buffer``), so a
    joining cockpit sees what an attached one saw. NEVER raises."""
    try:
        from backend.core.ouroboros.battle_test.op_block_buffer import get_default_buffer
        now = time.monotonic()
        out = []
        for block in get_default_buffer().active_blocks():
            out.append({
                "op_id": str(block.op_id), "ref": str(block.ref), "state": str(getattr(block.state, "value", block.state)),
                "age_s": round(max(0.0, now - float(block.started_at or now)), 1),
                "summary": str(block.summary_line or ""),
                "opening": [str(line) for line in block.lines[:opening_lines]],
                "parent_op_id": str(block.parent_op_id or ""),
            })
        return out
    except Exception:  # noqa: BLE001
        logger.debug("[ReplayRing] no snapshot of the running operations", exc_info=True)
        return []


def make(session: str) -> Optional[ReplayRing]:
    """The ring the policy describes, for this run; None when it does not hold."""
    found = policy()
    if found is None:
        return None
    return ReplayRing(session, max_frames=found["max_frames"], ttl_s=found["ttl_s"], kinds=found["kinds"])


def reset_for_tests() -> None:
    global _said_missing
    _said_missing = False


__all__ = ["Catchup", "ReplayRing", "active_ops_snapshot", "make", "notices", "policy", "reset_for_tests"]
