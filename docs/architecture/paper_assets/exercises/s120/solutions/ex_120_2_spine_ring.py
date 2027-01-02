"""Exercise 120.2 — the event spine's replay ring (§120.3, §120.19). Reference solution.

The cockpit, the supervisor's log and every other reader follow one numbered stream,
backend/core/event_spine.py at 8204e1fb54. Reimplement it in memory:

* Ring.append (event_spine.py:288-305) numbers a batch from the last number plus one and writes the
  whole batch into the newest segment, unless that segment already holds segment_events events, in
  which case a new segment starts at the batch's first number. A segment can therefore hold more
  than segment_events. Then _retire (:328-344) deletes the oldest segments while more than one
  remains and the events from the oldest segment's first number to the last number exceed
  max_events. The newest segment is never deleted.
* Ring.read (:348-367) returns a Batch (:222-228): the events above *after*, at most *limit*, the
  count of numbers above *after* that are no longer kept (lost), and the number to read after next.
* Spine.publish and _put (:576-617) refuse a kind outside KINDS (:102-112) or the drop notice itself,
  and drop an event when the queue is full. The writer (:648-694) takes up to batch_max queued events
  and, when some were dropped, writes a spine.dropped notice with their count first.

Left out: files, the cross-process lock, the 7-day age limit (max_age_s), damaged or unfinished
lines, identifiers, the writer thread and its waits. Run the tests with
    pytest docs/architecture/paper_assets/exercises/s120 -k ex_120_2
Use only the standard library.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Optional, Sequence, Tuple

#: brain_selection_policy.yaml:4912-4936 at 8204e1fb54 (event_spine section).
MAX_EVENTS = 20000
SEGMENT_EVENTS = 2000
QUEUE_MAX = 4096
BATCH_MAX = 256
READ_MAX = 500

#: event_spine.py:102-112: every kind of event. Closed.
KINDS: Tuple[str, ...] = (
    "finding.opened", "finding.closed",
    "incident.opened", "incident.closed",
    "op.started", "op.phase", "op.completed", "op.cancelled", "op.failed", "op.attachment",
    "op.tool", "op.diff", "op.undone",
    "plan.waiting", "plan.resolved",
    "backlog.filed", "backlog.taken",
    "turn.opened", "turn.milestone", "turn.look", "turn.act", "turn.settled",
    "sense.turn",
    "sight.stopped", "sight.resumed",
    "spine.dropped",
)
DROPPED = "spine.dropped"


@dataclass(frozen=True)
class Batch:
    """What a reader is given: *events* (oldest first, each a dict with an int "seq"), how many
    numbers before them are no longer kept (*lost*), and the number to read after next (*after*)."""
    events: Tuple[Dict[str, Any], ...]
    lost: int
    after: int


class SpineRing:
    """Segments of numbered events, oldest first. Each segment is a list of event dicts."""

    def __init__(self, segment_events: int = SEGMENT_EVENTS, max_events: int = MAX_EVENTS,
                 read_max: int = READ_MAX) -> None:
        self.segment_events, self.max_events, self.read_max = segment_events, max_events, read_max
        self._segments: List[List[Dict[str, Any]]] = []

    def segments(self) -> List[Tuple[int, int]]:
        """``(first seq, events held)`` of every kept segment, oldest first."""
        return [(seg[0]["seq"], len(seg)) for seg in self._segments]

    def last_seq(self) -> int:
        """The newest number written; 0 for a ring that was never written."""
        return self._segments[-1][-1]["seq"] if self._segments else 0

    def append(self, records: Sequence[Dict[str, Any]]) -> Tuple[int, int]:
        """Number copies of *records* and keep them; return ``(first, last)`` seq.

        Each kept event is ``dict(record, seq=n)``; the caller's dicts are not changed. ValueError
        for an empty batch (the real writer never appends one). Then retire, as the module
        docstring says. O(len(records) + segments deleted).
        """
        if not records:
            raise ValueError("an empty batch")
        last = self.last_seq()
        if not self._segments or len(self._segments[-1]) >= self.segment_events:
            self._segments.append([])        # a new segment starts at last + 1
        # The whole batch goes into the newest segment, so a segment may pass segment_events.
        self._segments[-1].extend(dict(r, seq=last + n) for n, r in enumerate(records, 1))
        self._retire(last + len(records))
        return last + 1, last + len(records)

    def _retire(self, last: int) -> None:
        """Drop the oldest segments past max_events; never the newest one."""
        while len(self._segments) > 1 and last - self._segments[0][0]["seq"] + 1 > self.max_events:
            self._segments.pop(0)

    def read(self, after: int = 0, limit: Optional[int] = None) -> Batch:
        """Up to *limit* (default read_max; at least 1) kept events numbered above *after*.

        A negative *after* counts as 0. On a ring never written: ``Batch((), 0, after)``. Otherwise
        start = max(after, first kept number - 1); lost = start - after; events are those above
        start in order; the next *after* is the last event's number, or start when there is none.
        Skip whole segments that end at or before start. O(segments + events returned).
        """
        limit = self.read_max if limit is None else max(1, int(limit))
        after = max(0, int(after))
        if not self._segments:
            return Batch((), 0, after)
        start = max(after, self._segments[0][0]["seq"] - 1)
        events: List[Dict[str, Any]] = []
        for seg in self._segments:
            if seg[-1]["seq"] <= start:      # the whole segment is behind the reader
                continue
            events.extend(e for e in seg if e["seq"] > start)
            if len(events) >= limit:
                break
        events = events[:limit]
        reached = events[-1]["seq"] if events else start
        # Counted from what was given, as the real ring does since #71399. In memory nothing vanishes
        # between the listing and the read, so this always equals start - after.
        return Batch(tuple(events), max(0, reached - after - len(events)), reached)


class Publisher:
    """One process's publisher: a bounded queue in front of a ring."""

    def __init__(self, ring: SpineRing, queue_max: int = QUEUE_MAX, batch_max: int = BATCH_MAX) -> None:
        self.ring, self.queue_max, self.batch_max = ring, queue_max, batch_max
        self._queue: Deque[Dict[str, Any]] = deque()
        self.dropped = 0
        self.refused = 0

    def publish(self, kind: str, say: str) -> bool:
        """Queue ``{"kind": kind, "say": say}``. False, counted in ``refused``, when *kind* is not in
        KINDS or is DROPPED; False, counted in ``dropped``, when queue_max events already wait.
        Never raises. O(1)."""
        if kind not in KINDS or kind == DROPPED:
            self.refused += 1
            return False
        if len(self._queue) >= self.queue_max:
            self.dropped += 1
            return False
        self._queue.append({"kind": kind, "say": say})
        return True

    def drain_once(self) -> int:
        """What the writer does with one batch: take up to batch_max queued events, oldest first.

        When none is queued, write nothing and return 0, even if some were dropped: the notice waits
        for the next event, as the real writer waits on the queue. Otherwise, when ``dropped`` is
        above 0, put ``{"kind": DROPPED, "say": ..., "data": {"count": dropped}}`` first and reset
        ``dropped``. Append the records and return how many were written. O(batch_max).
        """
        if not self._queue:
            return 0
        batch = [self._queue.popleft() for _ in range(min(self.batch_max, len(self._queue)))]
        if self.dropped:
            notice = {"kind": DROPPED, "data": {"count": self.dropped},
                      "say": f"{self.dropped} event(s) were not kept: the stream could not be written fast enough"}
            batch.insert(0, notice)
            self.dropped = 0
        self.ring.append(batch)
        return len(batch)


def follow(ring: SpineRing, after: int, limit: Optional[int] = None) -> Tuple[List[int], int, int]:
    """A reader catching up, as Follower.step does in a loop (event_spine.py:792-806): read from
    *after* until a batch has no events and nothing lost. Returns ``(numbers received, total lost,
    final after)``."""
    got: List[int] = []
    lost = 0
    while True:
        batch = ring.read(after, limit)
        if not batch.events and not batch.lost:
            return got, lost, after
        got.extend(e["seq"] for e in batch.events)
        lost += batch.lost
        after = batch.after
