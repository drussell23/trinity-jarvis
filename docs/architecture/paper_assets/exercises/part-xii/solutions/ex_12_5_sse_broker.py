"""Exercise 12.5 — reference solution. See the starter for the statement."""
from __future__ import annotations

import json
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, FrozenSet, Iterable, List, Mapping, Optional

STREAM_SCHEMA_VERSION = "1.0"
DEFAULT_MAX_SUBSCRIBERS = 8
DEFAULT_QUEUE_MAXSIZE = 64
DEFAULT_HISTORY_MAXLEN = 512
DEFAULT_HEARTBEAT_S = 15.0

HEARTBEAT, STREAM_LAG, REPLAY_START, REPLAY_END = "heartbeat", "stream_lag", "replay_start", "replay_end"
CONTROL_TYPES: FrozenSet[str] = frozenset({HEARTBEAT, STREAM_LAG, REPLAY_START, REPLAY_END})
DEFAULT_VALID_TYPES: FrozenSet[str] = frozenset({
    "task_created", "task_started", "task_updated", "task_completed", "task_cancelled",
    "board_closed", "plan_generated",
})


@dataclass(frozen=True)
class Frame:
    event_id: Optional[str]
    event_type: str
    op_id: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    timestamp: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": STREAM_SCHEMA_VERSION,
            "event_id": self.event_id,
            "event_type": self.event_type,
            "op_id": self.op_id,
            "timestamp": self.timestamp,
            "payload": dict(self.payload),
        }

    def to_sse(self) -> bytes:
        data = json.dumps(self.to_dict(), ensure_ascii=False).replace("\r\n", "\n").split("\n")
        # A control frame has no id line: per the SSE spec an id: field overwrites the client's
        # last-event-id buffer, and a heartbeat id would then be sent back as Last-Event-ID.
        lines = [] if self.event_id is None else ["id: " + self.event_id]
        lines.append("event: " + self.event_type)
        lines.extend("data: " + piece for piece in data)
        return ("\n".join(lines) + "\n\n").encode("utf-8")


class Subscriber:
    def __init__(self, sub_id: int, op_filter: Optional[str], maxsize: int) -> None:
        self.sub_id = sub_id
        self.op_filter = op_filter
        self.maxsize = maxsize
        self.replay: Deque[Frame] = deque()
        self.queue: Deque[Frame] = deque()
        self.dropped_total = 0
        self.lag_count = 0                       # drops since the last lag frame was read
        self.lag_first: Optional[str] = None     # first id dropped since then
        self.closed = False

    def matches(self, f: Frame) -> bool:
        return f.event_type in CONTROL_TYPES or self.op_filter is None or f.op_id == self.op_filter


class Broker:
    def __init__(self, *, history_maxlen: int = DEFAULT_HISTORY_MAXLEN,
                 max_subscribers: int = DEFAULT_MAX_SUBSCRIBERS,
                 queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE, initial_seq: int = 0,
                 valid_types: Iterable[str] = DEFAULT_VALID_TYPES) -> None:
        self._history: Deque[Frame] = deque(maxlen=max(1, history_maxlen))
        self._max_subs = max(1, max_subscribers)
        self._qmax = max(1, queue_maxsize)
        self._seq = initial_seq if isinstance(initial_seq, int) and not isinstance(initial_seq, bool) \
            and initial_seq >= 0 else 0
        self._valid = frozenset(valid_types) - CONTROL_TYPES
        self._subs: Dict[int, Subscriber] = {}
        self._next_sub = 0
        self._lock = threading.Lock()

    def publish(self, event_type: str, op_id: Any, payload: Optional[Mapping[str, Any]] = None,
                timestamp: str = "") -> Optional[str]:
        if event_type not in self._valid:
            return None
        if not isinstance(op_id, str):
            op_id = str(op_id or "")
        with self._lock:
            self._seq += 1
            f = Frame(format(self._seq, "012x"), event_type, op_id, dict(payload or {}), timestamp)
            self._history.append(f)
            for sub in self._subs.values():
                if sub.matches(f):
                    self._deliver(sub, f)
            return f.event_id

    @staticmethod
    def _deliver(sub: Subscriber, f: Frame) -> None:
        if len(sub.queue) >= sub.maxsize:
            lost = sub.queue.popleft()           # drop-OLDEST: the newest event always fits
            sub.dropped_total += 1
            sub.lag_count += 1
            if sub.lag_first is None:
                sub.lag_first = lost.event_id
        sub.queue.append(f)

    def subscribe(self, op_filter: Optional[str] = None,
                  last_event_id: Optional[str] = None) -> Optional[Subscriber]:
        op_filter = op_filter or None
        with self._lock:
            if len(self._subs) >= self._max_subs:
                return None
            self._next_sub += 1
            sub = Subscriber(self._next_sub, op_filter, self._qmax)
            # Snapshot and registration in one critical section: an event published after this
            # point goes to the live queue only, one published before it is in the snapshot only.
            if last_event_id:
                hist = list(self._history)
                idx = next((i for i, e in enumerate(hist) if e.event_id == last_event_id), None)
                tail = hist[idx + 1:] if idx is not None else hist
                events = [e for e in tail if sub.matches(e)]
                tag = op_filter or ""
                sub.replay.append(Frame(None, REPLAY_START, tag, {
                    "last_event_id": last_event_id, "known": idx is not None,
                    "replay_count": len(events)}))
                sub.replay.extend(events)
                sub.replay.append(Frame(None, REPLAY_END, tag, {"replayed": len(events)}))
            self._subs[sub.sub_id] = sub
            return sub

    def next_frame(self, sub: Subscriber) -> Optional[Frame]:
        with self._lock:
            if sub.closed:
                return None
            if sub.replay:
                return sub.replay.popleft()
            if sub.lag_count:
                # Synthesised on read: it needs no queue slot, so it cannot be dropped itself.
                lag = Frame(None, STREAM_LAG, sub.op_filter or "", {
                    "dropped_since_last_ack": sub.lag_count,
                    "first_missed_event_id": sub.lag_first,
                    "subscriber_id": sub.sub_id})
                sub.lag_count, sub.lag_first = 0, None
                return lag
            if sub.queue:
                return sub.queue.popleft()
            return None

    def heartbeat(self, sub: Subscriber) -> Frame:
        with self._lock:
            n = len(self._subs)
        return Frame(None, HEARTBEAT, sub.op_filter or "", {"subscriber_count": n})

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            if sub.closed:
                return
            sub.closed = True
            sub.queue.clear()
            sub.replay.clear()
            self._subs.pop(sub.sub_id, None)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def history_ids(self) -> List[str]:
        with self._lock:
            return [e.event_id for e in self._history]

    def dropped(self, sub: Subscriber) -> int:
        with self._lock:
            return sub.dropped_total
