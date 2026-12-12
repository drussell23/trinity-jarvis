"""Exercise 12.5 — an SSE broker that keeps its promises: drop-oldest, one lag frame that always
arrives, and a Last-Event-ID replay that is neither truncated nor duplicated (§92.2).

The real broker is ``StreamEventBroker``
(backend/core/ouroboros/governance/ide_observability_stream.py, jarvis 9d0399add4): env knobs
(:1761-1823), ``StreamEvent.to_sse_frame`` (:1854-1875), ``_Subscriber.matches`` (:1912-1925),
``publish`` (:2142-2189), ``_deliver`` (:2191-2250), ``subscribe`` and ``_seed_replay``
(:2254-2336) and ``stream_iter`` (:2338-2374). Its documentation promises drop-oldest with one
``stream_lag`` frame per lag window and replay from a 512-event history. Exercise 12.6 shows that
the code delivers neither. Here you build the broker the documentation describes.

Kept from the real code: the defaults, the 12-hex-digit monotonic event ids, the optional
``initial_seq`` seed (:1960-1973), the bounded history, the subscriber cap, the op-id filter
(control frames always pass), the replay markers and their payload fields, and the JSON shape
of a data frame. Changed on purpose, each fixing a defect of Exercise 12.6:

* overflow drops the *oldest* queued event, and the lag notice is synthesised at read time,
  so it needs no queue slot and cannot be lost;
* replay frames are held in their own list, which is not bounded by the live queue (it is
  bounded by the history), and the history snapshot is taken under the same lock that registers
  the subscriber, so nothing published concurrently is replayed twice or missed;
* control frames (heartbeat, stream_lag, replay markers) carry no SSE ``id:`` line, so they never
  overwrite the client's Last-Event-ID.

Left out: asyncio (reads are the non-blocking ``next_frame``), the aiohttp handler, the timestamp
(frames carry the ``timestamp`` string you pass in, default ""), and the full table of ~150 event
types: ``valid_types`` defaults to the seven task-board and plan types below.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xii -k ex_12_5
Use only the standard library.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional

STREAM_SCHEMA_VERSION = "1.0"                 # :104
DEFAULT_MAX_SUBSCRIBERS = 8                   # :1779-1788
DEFAULT_QUEUE_MAXSIZE = 64                    # :1791-1800
DEFAULT_HISTORY_MAXLEN = 512                  # :1803-1811
DEFAULT_HEARTBEAT_S = 15.0                    # :1814-1823

HEARTBEAT, STREAM_LAG, REPLAY_START, REPLAY_END = "heartbeat", "stream_lag", "replay_start", "replay_end"
CONTROL_TYPES: FrozenSet[str] = frozenset({HEARTBEAT, STREAM_LAG, REPLAY_START, REPLAY_END})
DEFAULT_VALID_TYPES: FrozenSet[str] = frozenset({
    "task_created", "task_started", "task_updated", "task_completed", "task_cancelled",
    "board_closed", "plan_generated",
})


@dataclass(frozen=True)
class Frame:
    """One frame on the wire. ``event_id`` is None for control frames."""
    event_id: Optional[str]
    event_type: str
    op_id: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    timestamp: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """``{"schema_version", "event_id", "event_type", "op_id", "timestamp", "payload"}`` in that
        key order (``StreamEvent.to_dict``, :1844-1852); ``event_id`` is None for control frames."""
        raise NotImplementedError

    def to_sse(self) -> bytes:
        """SSE encoding (:1854-1875): ``id: <event_id>`` (omitted when event_id is None),
        ``event: <event_type>``, then ``json.dumps(self.to_dict(), ensure_ascii=False)`` with
        ``\\r\\n`` turned into ``\\n`` and split on ``\\n``, one ``data: `` line per piece; lines
        joined by ``\\n`` and terminated by a blank line (``\\n\\n``). UTF-8 bytes."""
        raise NotImplementedError


class Subscriber:
    """One connected client. Owned and mutated by the broker only.

    Holds: ``sub_id`` (1, 2, ... in subscribe order), ``op_filter`` (None = everything),
    a list of pending replay frames, a FIFO of at most ``maxsize`` live data frames, and the lag
    state: ``dropped_total``, the drops since the last lag frame was read, and the id of the first
    event dropped since then.
    """


class Broker:
    """In-process publish/subscribe with bounded history and bounded per-subscriber queues.

    Every method takes one ``threading.Lock`` for all of its reads and writes of broker or
    subscriber state, so ``publish`` may be called from any thread.
    """

    def __init__(self, *, history_maxlen: int = DEFAULT_HISTORY_MAXLEN,
                 max_subscribers: int = DEFAULT_MAX_SUBSCRIBERS,
                 queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE, initial_seq: int = 0,
                 valid_types: Iterable[str] = DEFAULT_VALID_TYPES) -> None:
        """Sizes below 1 are raised to 1. ``initial_seq`` that is negative or not an int becomes 0;
        the first id minted is ``initial_seq + 1``."""
        raise NotImplementedError

    def publish(self, event_type: str, op_id: Any, payload: Optional[Mapping[str, Any]] = None,
                timestamp: str = "") -> Optional[str]:
        """Publish one data event and return its id, ``format(seq, "012x")``.

        A type not in ``valid_types`` (control types included) returns None and changes nothing.
        A non-str ``op_id`` becomes ``str(op_id or "")``. The payload is copied. The event is
        appended to the history (the oldest is evicted beyond ``history_maxlen``) and delivered to
        every subscriber whose filter matches: if that subscriber's queue is full, remove its
        oldest queued event first, count the drop, and remember that event's id if it is the first
        drop since the subscriber last read a lag frame. O(S) for S subscribers.
        """
        raise NotImplementedError

    def subscribe(self, op_filter: Optional[str] = None,
                  last_event_id: Optional[str] = None) -> Optional[Subscriber]:
        """Register a subscriber, or return None when ``max_subscribers`` are connected.

        An empty ``op_filter`` means None. With a non-empty ``last_event_id``: if it equals the
        id of an event still in the history, the replay is every later history event (``known``
        True); otherwise it is the whole history (``known`` False). Filter the replay by the
        subscriber's op filter, and frame it as ``replay_start`` (payload ``{"last_event_id",
        "known", "replay_count"}``), the events, ``replay_end`` (payload ``{"replayed"}``); both
        markers have ``op_id`` = the filter or "". No ``last_event_id``: no replay frames.
        Registration and the history snapshot happen under one lock acquisition.
        """
        raise NotImplementedError

    def next_frame(self, sub: Subscriber) -> Optional[Frame]:
        """The next frame for ``sub``, or None if it has nothing pending (or is unsubscribed).

        Order: every pending replay frame first; then, if any live event was dropped since the
        last lag frame, one ``stream_lag`` frame with payload ``{"dropped_since_last_ack": k,
        "first_missed_event_id": id, "subscriber_id": sub_id}`` (``op_id`` = filter or ""),
        which resets that window; then the oldest queued live event.
        """
        raise NotImplementedError

    def heartbeat(self, sub: Subscriber) -> Frame:
        """A heartbeat control frame: no id, ``op_id`` = filter or "", payload
        ``{"subscriber_count": n}``."""
        raise NotImplementedError

    def unsubscribe(self, sub: Subscriber) -> None:
        """Remove ``sub`` and discard what it has pending. Idempotent."""
        raise NotImplementedError

    @property
    def subscriber_count(self) -> int:
        raise NotImplementedError

    def history_ids(self) -> List[str]:
        """Ids in the history, oldest first."""
        raise NotImplementedError

    def dropped(self, sub: Subscriber) -> int:
        """Total live events dropped for ``sub`` since it subscribed."""
        raise NotImplementedError
