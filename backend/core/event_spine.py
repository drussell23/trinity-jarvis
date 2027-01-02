"""event_spine - what the organism did, published once, numbered, and read by everyone at their own pace.

WHY
---
The cockpit, the unified supervisor's log and the backlog each told the story
of a piece of work from their own source, in their own words, with their own
identifiers (operator's screenshot, 2026-12-06: "0 ops" beside a queued goal,
three mode names, a raw op id with no outcome). Nothing could be followed from
the sense that noticed it to the operation that fixed it.

WHAT
----
One stream of typed events, for the kernel and for O+V's engine alike:

* **One publisher path.** :meth:`Spine.publish` costs its caller a dict and
  one ``put_nowait`` -- no file, no lock shared with a writer, nothing raised.
  ONE thread per process writes. A queue that is full costs events, counted
  and said in the stream itself (``spine.dropped``) once room returns; it
  never blocks the caller and never grows without bound.
* **One sequence.** Events are JSON lines in owner-only (0600) segment files
  under ``<data_dir>/event_spine``. A batch is appended under one
  cross-process lock, and each event is numbered there: ``seq`` is contiguous
  and monotonic across both processes. The file is the truth: the next number
  is read from the active segment's last line, never from a second record
  that could disagree with it.
* **Bounded.** Segments roll at ``segment_events``; the oldest are deleted past
  ``max_events`` or ``max_age_s``. The active segment is never deleted, so the
  numbering survives an empty ring.
* **Shared identifiers.** ``f-N`` (finding), ``i-N`` (incident), ``o-N``
  (operation), ``v-N`` (a spoken turn: ``v`` for voice, as ``t-`` already
  names the cockpit's tool bodies and background commands): one counter each, for every process,
  kept in ``ids.json``. A process reserves a block ahead (off the loop), so
  :meth:`Spine.new_id` is a list pop. A caller that may never block (a turn,
  on the kernel's loop) takes with :func:`new_id_now`, which only pops and
  says None when the block is empty -- the writer thread refills it after its
  next write. Numbers are never reused. A block not used up is handed back at a
  clean exit when no other process has reserved since; otherwise it is skipped.
* **Independent readers.** A reader holds a number: "everything after seq N"
  (:func:`read`). Readers share no state with the writer or with each other,
  so a slow, stopped or detached one costs the organism nothing. What a
  reader missed because the ring let it go, even while it was reading, or
  because a line is damaged, is said as a count (``lost``), never passed over
  silently. :class:`Follower` is a reader with a saved
  position (``cursors/<name>.json``) that waits on evidence: woken at once by
  this process's writer, and otherwise polling the file's size at an interval
  that backs off while nothing changes.

This is not ``battle_test.transcript_spine``: that orders what one cockpit
process has rendered, in memory. This is the record of what happened, kept on
disk for every process. The cockpit's ``o-N`` references are taken from here
(``governance.op_events.ref_for``), so both name an operation alike.

Nothing private belongs in an event: no audio, no screen pixels, no secrets.
An event carries derived facts and a one-line sentence (``say``).

Missing or malformed policy (``event_spine``): nothing is published or kept,
said once. Python 3.9+. Cross-platform (the lock is ``cross_process_jsonl``'s).
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import atexit
import json
import logging
import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from backend.core import ref_prefixes

logger = logging.getLogger(__name__)

#: The identifier each family of events carries, by prefix (the letter before
#: its "-"; declared, with every other reference prefix, in
#: ``backend.core.ref_prefixes``). A family not named here carries none. This
#: is the stream's schema, not a setting.
ID_PREFIX: Dict[str, str] = {
    family: prefix.rstrip("-") for family, prefix in (
        ("finding", ref_prefixes.FINDING), ("incident", ref_prefixes.INCIDENT),
        ("op", ref_prefixes.OP), ("turn", ref_prefixes.TURN))
}

#: Event families that carry ANOTHER family's identifier: a plan's wait is
#: its operation's (``o-N``), so ``/replay o-N`` shows it with the rest.
CARRIES: Dict[str, str] = {"plan": "op"}

#: Every kind of event. Closed: a kind is added here, with the code that publishes it.
#: (The finding and incident kinds are the cockpit spec's schema, section 9; the
#: senses publish them from the slice that brings their findings onto this stream,
#: spec section 18.1 step 3.) The turn kinds are a spoken turn's STRUCTURE, said by
#: ``turn_trace`` in the kernel (spec section 18.1): never its words or audio.
#: The plan kinds are a plan's wait for a person (``plan_gate``, via ``op_events``):
#: every ``plan.waiting`` is followed by one ``plan.resolved``.
KINDS: Tuple[str, ...] = (
    "finding.opened", "finding.closed",
    "incident.opened", "incident.closed",
    "op.started", "op.phase", "op.call", "op.answer", "op.completed", "op.cancelled", "op.failed", "op.attachment", "op.tool", "op.diff", "op.undone",
    "plan.waiting", "plan.resolved",
    "backlog.filed", "backlog.taken",
    "turn.opened", "turn.milestone", "turn.look", "turn.act", "turn.settled",
    "sense.turn",
    "sight.stopped", "sight.resumed",          # the operator's "stop looking" / "look again" (core.stop_looking)
    "spine.dropped",
)

DROPPED = "spine.dropped"
_ID = re.compile(r"^([a-z])-([1-9][0-9]*)$")
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_SEGMENT = re.compile(r"^events-([0-9]{12})\.jsonl$")
_STOP = object()


class SpineError(RuntimeError):
    """The ring could not be written or an identifier could not be had."""


# -- policy ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    max_events: int
    max_age_s: float
    segment_events: int
    queue_max: int
    batch_max: int
    lock_timeout_s: float
    say_max_chars: int
    event_max_bytes: int
    id_block: int
    poll_min_s: float
    poll_max_s: float
    read_max: int
    op_refs_max: int
    turn_refs_max: int
    who: Mapping[str, str]
    reserve: Mapping[str, Tuple[str, ...]]


def _whole(value: Any, low: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low:
        raise ValueError(f"a whole number from {low}")
    return value


def _seconds(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError("a number of seconds above 0")
    return float(value)


def _roles(section: Mapping[str, Any]) -> Tuple[Dict[str, str], Dict[str, Tuple[str, ...]]]:
    who, reserve = section["who"], section["reserve"]
    if not isinstance(who, dict) or not isinstance(reserve, dict) or set(reserve) - set(who):
        raise ValueError("who and reserve are maps by role, and every reserving role is named in who")
    for role, label in who.items():
        if not _NAME.match(str(role)) or not isinstance(label, str) or not 0 < len(label.strip()) <= 12:
            raise ValueError("a role is a short name and its label is 1 to 12 characters")
    kinds = {}
    for role, wanted in reserve.items():
        if not isinstance(wanted, list) or set(wanted) - set(ID_PREFIX):
            raise ValueError("reserve lists identifier families")
        kinds[role] = tuple(wanted)
    return {r: label.strip() for r, label in who.items()}, kinds


def _read(section: Any) -> Settings:
    who, reserve = _roles(section)
    low, high = _seconds(section["poll_min_s"]), _seconds(section["poll_max_s"])
    if high < low:
        raise ValueError("poll_max_s is not below poll_min_s")
    return Settings(
        max_events=_whole(section["max_events"], 1), max_age_s=_seconds(section["max_age_s"]),
        segment_events=_whole(section["segment_events"], 1), queue_max=_whole(section["queue_max"], 1),
        batch_max=_whole(section["batch_max"], 1), lock_timeout_s=_seconds(section["lock_timeout_s"]),
        say_max_chars=_whole(section["say_max_chars"], 16), event_max_bytes=_whole(section["event_max_bytes"], 512),
        id_block=_whole(section["id_block"], 2), poll_min_s=low, poll_max_s=high,
        read_max=_whole(section["read_max"], 1), op_refs_max=_whole(section["op_refs_max"], 1),
        turn_refs_max=_whole(section["turn_refs_max"], 1),
        who=who, reserve=reserve)


def parse(section: Any) -> Optional[Settings]:
    """The policy's ``event_spine`` section, validated; None when it is not usable."""
    try:
        return _read(section)
    except (KeyError, TypeError, ValueError):
        return None


_said_missing = False


def settings() -> Optional[Settings]:
    global _said_missing
    found = None
    try:
        from backend.core import policy_file
        found = parse(policy_file.section("event_spine"))
    except Exception as exc:  # noqa: BLE001 -- no policy is no spine
        logger.debug("[event_spine] policy unreadable: %s", exc)
    if found is None and not _said_missing:
        _said_missing = True
        logger.warning("[event_spine] policy event_spine does not hold: nothing is published or kept")
    return found


def directory() -> Path:
    return state_dirs.get().data_dir / "event_spine"


# -- the ring: numbered JSON lines in bounded segment files ------------------------------------------------

@dataclass(frozen=True)
class Batch:
    """What a reader is given: *events* (oldest first), the number to read
    after next (*after*), and how many numbers up to it could not be given
    (*lost*): no longer kept, or on a line that is damaged."""
    events: Tuple[Dict[str, Any], ...]
    lost: int
    after: int


def _segments(folder: Path) -> List[Tuple[int, Path]]:
    """``(first seq, path)`` of every segment, oldest first; none when the folder is absent."""
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    found = [(int(m.group(1)), folder / name) for name in names for m in [_SEGMENT.match(name)] if m]
    return sorted(found)


def _last_line(path: Path) -> Tuple[bytes, int]:
    """The last complete line of *path* and the size the file has up to and
    including it (anything after is an unfinished write)."""
    with open(path, "rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        chunk, got = 4096, b""
        while True:
            start = max(0, size - chunk)
            fh.seek(start)
            got = fh.read(size - start)
            end = got.rfind(b"\n")
            begin = got.rfind(b"\n", 0, end) if end > 0 else -1
            if end < 0 and start > 0 or (end >= 0 and begin < 0 and start > 0):
                chunk *= 2
                continue
            return (b"", 0) if end < 0 else (got[begin + 1:end], start + end + 1)


def _last_seq_of(first: int, path: Path, last_line: bytes) -> int:
    """The newest number in the segment that starts at *first*. Its last line
    says it; a last line that is not an event (damage) is passed over for the
    newest event that is one, so a number is never given out twice."""
    event = _parsed(last_line) if last_line else None
    if event is not None:
        return event["seq"]
    kept = _events_of(path, 0, None)
    return max(first - 1, kept[-1]["seq"]) if kept else first - 1


def _parsed(line: bytes) -> Optional[Dict[str, Any]]:
    try:
        event = json.loads(line)
    except ValueError:
        return None
    seq = event.get("seq") if isinstance(event, dict) else None
    return event if isinstance(seq, int) and not isinstance(seq, bool) and seq > 0 else None


class Ring:
    """The segment files in *folder* (module docstring). ``append`` is the one
    writer, under the cross-process lock; ``read`` takes no lock."""

    def __init__(self, folder: Path, s: Settings, *, clock: Callable[[], float] = time.time) -> None:
        self.folder, self.s, self._clock = Path(folder), s, clock

    # -- writing -----------------------------------------------------------------------------

    def append(self, records: Sequence[Dict[str, Any]]) -> Tuple[int, int]:
        """Number *records* and append them as one write; ``(first, last)`` seq.
        BLOCKS (a lock and a file): never on the event loop. :class:`SpineError`
        when the lock is not had in ``lock_timeout_s``; nothing is then written."""
        from backend.core.ouroboros.governance.cross_process_jsonl import flock_critical_section
        state_dirs.private_dir(self.folder)
        with flock_critical_section(self.folder / "events", timeout_s=self.s.lock_timeout_s) as held:
            if not held:
                raise SpineError("the ring is locked by another writer")
            last, path, kept = self._tail()
            if path is None or kept >= self.s.segment_events:
                path = self.folder / f"events-{last + 1:012d}.jsonl"
            lines = [json.dumps(dict(record, seq=last + n), sort_keys=True, separators=(",", ":"))
                     for n, record in enumerate(records, 1)]
            self._write(path, ("\n".join(lines) + "\n").encode("utf-8"))
            self._retire(last + len(lines))
        return last + 1, last + len(lines)

    @staticmethod
    def _write(path: Path, payload: bytes) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)

    def _tail(self) -> Tuple[int, Optional[Path], int]:
        """``(last seq, the active segment, events in it)``. An unfinished last
        write (a crash mid-append) is cut off first. Lock held."""
        found = _segments(self.folder)
        if not found:
            return 0, None, 0
        first, path = found[-1]
        line, whole = _last_line(path)
        if whole != path.stat().st_size:
            with open(path, "r+b") as fh:
                fh.truncate(whole)
        last = _last_seq_of(first, path, line)
        return last, path, last - first + 1

    def _retire(self, last: int) -> None:
        """Delete the oldest segments past the bounds; never the active one. Lock held."""
        found = _segments(self.folder)
        oldest_kept = self._clock() - self.s.max_age_s
        while len(found) > 1:
            first, path = found[0]
            try:
                too_old = path.stat().st_mtime < oldest_kept
            except OSError:
                too_old = True
            if last - first + 1 <= self.s.max_events and not too_old:
                return
            try:
                path.unlink()
            except OSError:
                return
            found.pop(0)

    # -- reading -----------------------------------------------------------------------------

    def read(self, after: int = 0, limit: Optional[int] = None) -> Batch:
        """Up to *limit* events numbered above *after*. BLOCKS on files; takes
        no lock, so it never waits on a writer and no writer waits on it."""
        limit = self.s.read_max if limit is None else max(1, int(limit))
        found = _segments(self.folder)
        if not found:
            return Batch((), 0, max(0, int(after)))
        after = max(0, int(after))
        start = max(after, found[0][0] - 1)
        events: List[Dict[str, Any]] = []
        for index, (_first, path) in enumerate(found):
            if index + 1 < len(found) and found[index + 1][0] <= start + 1:
                continue
            events.extend(_events_of(path, start, limit - len(events)))
            if len(events) >= limit:
                break
        # Counted from what was given, not from the listing: a segment retired since it was
        # listed, or a damaged line, leaves numbers that are neither.
        reached = events[-1]["seq"] if events else start
        return Batch(tuple(events), max(0, reached - after - len(events)), reached)

    def last_seq(self) -> int:
        """The newest number written; 0 for an empty ring."""
        found = _segments(self.folder)
        if not found:
            return 0
        first, path = found[-1]
        try:
            return _last_seq_of(first, path, _last_line(path)[0])
        except OSError:
            return first - 1

    def size(self) -> int:
        """Bytes in the active segment: what a follower watches for change."""
        found = _segments(self.folder)
        try:
            return found[-1][1].stat().st_size + found[-1][0] if found else 0
        except OSError:
            return 0

    def find(self, ref: str) -> List[Dict[str, Any]]:
        """Every kept event about *ref* (its ``id``, or named in its ``refs``), oldest first."""
        out: List[Dict[str, Any]] = []
        for _first, path in _segments(self.folder):
            out.extend(e for e in _events_of(path, 0, None) if e.get("id") == ref or ref in (e.get("refs") or ()))
        return out

    def highest_id(self, prefix: str) -> int:
        """The largest ``<prefix>-N`` any kept event names; 0 when none does."""
        best = 0
        for _first, path in _segments(self.folder):
            for event in _events_of(path, 0, None):
                for ref in (event.get("id"), *(event.get("refs") or ())):
                    m = _ID.match(ref) if isinstance(ref, str) else None
                    if m and m.group(1) == prefix:
                        best = max(best, int(m.group(2)))
        return best


def _events_of(path: Path, after: int, limit: Optional[int]) -> List[Dict[str, Any]]:
    """The complete, well-formed events of one segment numbered above *after*.
    An unfinished last line is a write in progress: left for the next read."""
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for line in raw[:raw.rfind(b"\n") + 1].splitlines():
        event = _parsed(line)
        if event is not None and event["seq"] > after:
            out.append(event)
            if limit is not None and len(out) >= limit:
                break
    return out


# -- identifiers --------------------------------------------------------------------------------------

def _last_run(numbers: Sequence[int]) -> List[int]:
    """The unbroken run of numbers *numbers* ends with (it is never empty)."""
    start = len(numbers) - 1
    while start > 0 and numbers[start - 1] == numbers[start] - 1:
        start -= 1
    return list(numbers[start:])


class Ids:
    """Blocks of ``<prefix>-N`` reserved from ``ids.json`` (one counter per
    family, for every process). ``take`` pops; ``reserve`` is the file."""

    def __init__(self, ring: Ring, families: Iterable[str]) -> None:
        self._ring, self._lock = ring, threading.Lock()
        self._have: Dict[str, List[int]] = {family: [] for family in families}
        #: Reservations made by a caller of ``take`` because its block was empty.
        self.inline = 0

    def reserve(self, family: str) -> None:
        """Reserve the next block for *family*. BLOCKS: never on the event loop."""
        prefix, block = ID_PREFIX[family], self._ring.s.id_block
        got: List[int] = []

        def change(raw: Any) -> Dict[str, Any]:
            counters = dict(raw) if isinstance(raw, dict) else {}
            start = counters.get(prefix)
            if isinstance(start, bool) or not isinstance(start, int) or start < 1:
                start = self._ring.highest_id(prefix) + 1          # the counter was lost: never reuse a number
            got[:] = range(start, start + block)
            counters[prefix] = start + block
            return counters
        try:
            state_dirs.atomic_update_json(self._ring.folder / "ids.json", change,
                                          timeout_s=self._ring.s.lock_timeout_s)
        except Exception as exc:  # noqa: BLE001
            raise SpineError(f"no {prefix}- identifiers could be reserved: {exc}") from exc
        with self._lock:
            self._have.setdefault(family, []).extend(got)

    def _pop(self, family: str) -> Optional[str]:
        """The next reserved identifier of *family*, or None when its block is empty."""
        if family not in ID_PREFIX:
            raise SpineError(f"{family!r} is not a family with identifiers")
        with self._lock:
            have = self._have.setdefault(family, [])
            return f"{ID_PREFIX[family]}-{have.pop(0)}" if have else None

    def take(self, family: str) -> str:
        """The next identifier of *family*. A pop while the block lasts; an
        emptied block is refilled here, by this caller (bounded by the lock's
        timeout, counted in ``inline``). :class:`SpineError` when it cannot be."""
        popped = self._pop(family)
        if popped is not None:
            return popped
        self.inline += 1
        self.reserve(family)
        with self._lock:
            return f"{ID_PREFIX[family]}-{self._have[family].pop(0)}"

    def take_now(self, family: str) -> Optional[str]:
        """The next identifier of *family* if one is already reserved: a pop
        and nothing else -- never a file, never a wait (None when the block is
        empty: the writer thread refills it). :class:`SpineError` for a family
        with no identifiers."""
        return self._pop(family)

    def release(self) -> None:
        """Hand back what was reserved and not used, for each family whose
        counter no other process has moved since. BLOCKS. NEVER raises."""
        with self._lock:
            unused = {ID_PREFIX[family]: _last_run(have) for family, have in self._have.items() if have}
            for have in self._have.values():
                have.clear()

        def change(raw: Any) -> Dict[str, Any]:
            counters = dict(raw) if isinstance(raw, dict) else {}
            for prefix, numbers in unused.items():
                if counters.get(prefix) == numbers[-1] + 1:
                    counters[prefix] = numbers[0]
            return counters
        try:
            if unused:
                state_dirs.atomic_update_json(self._ring.folder / "ids.json", change,
                                              timeout_s=self._ring.s.lock_timeout_s)
        except Exception as exc:  # noqa: BLE001 -- the numbers are skipped, which is safe
            logger.debug("[event_spine] unused identifiers not handed back: %s", exc)

    def low(self) -> List[str]:
        """The families whose block is at or under half: refilled by the writer thread."""
        with self._lock:
            return [family for family, have in self._have.items() if len(have) <= self._ring.s.id_block // 2]


# -- the publisher --------------------------------------------------------------------------------------

def _one_line(text: Any, limit: int) -> str:
    said = " ".join(str(text).split())
    return said if len(said) <= limit else said[:limit - 1] + "…"


def _checked_id(kind: str, ident: Any) -> Optional[str]:
    """*ident* when it is what *kind*'s family carries (None for a family that
    carries none); :class:`ValueError` otherwise."""
    family = kind.split(".", 1)[0]
    prefix = ID_PREFIX.get(CARRIES.get(family, family))
    if prefix is None:
        if ident is not None:
            raise ValueError(f"{kind} carries no identifier")
        return None
    m = _ID.match(ident) if isinstance(ident, str) else None
    if m is None or m.group(1) != prefix:
        raise ValueError(f"{kind} carries a {prefix}-N identifier, not {ident!r}")
    return ident


def _checked_refs(refs: Any) -> List[str]:
    out = [ref for ref in (refs or ()) if isinstance(ref, str) and _ID.match(ref)]
    if len(out) != len(tuple(refs or ())):
        raise ValueError("refs are identifiers")
    return out


def _fits(event: Mapping[str, Any], max_bytes: int) -> bool:
    """Whether *event* serialises within *max_bytes* (the line as the ring writes it)."""
    try:
        return len(json.dumps(event, sort_keys=True, separators=(",", ":"))) <= max_bytes
    except (TypeError, ValueError):
        return False


class Spine:
    """One process's publisher (module docstring). *role* names the process
    (a key of the policy's ``who``)."""

    def __init__(self, role: str, s: Settings, folder: Path, *, clock: Callable[[], float] = time.time) -> None:
        if role not in s.who:
            raise SpineError(f"{role!r} is not a role the policy names")
        self.role, self.s, self._clock = role, s, clock
        self.ring = Ring(folder, s, clock=clock)
        self.ids = Ids(self.ring, s.reserve.get(role, ()))
        self._queue: "queue.Queue[Any]" = queue.Queue(maxsize=s.queue_max)
        self._state = threading.Condition()
        self._pending = 0
        self._dropped = 0
        self._thread: Optional[threading.Thread] = None
        self.written = 0
        self.refused = 0

    # -- the caller's side: no file, no shared lock, nothing raised ------------------------------

    def publish(self, kind: str, say: str, *, id: Optional[str] = None, who: Optional[str] = None,  # noqa: A002
                refs: Sequence[str] = (), data: Optional[Mapping[str, Any]] = None) -> bool:
        """Queue one event. False when it was refused (not an event of this
        stream's schema) or dropped (the queue is full). NEVER raises."""
        try:
            event = self._event(kind, say, id, who, refs, data)
        except Exception as exc:  # noqa: BLE001 -- a malformed event is refused, never raised into the work
            self.refused += 1
            logger.warning("[event_spine] refused %r: %s", kind, exc)
            return False
        return self._put(event)

    def _event(self, kind: str, say: str, ident: Optional[str], who: Optional[str], refs: Sequence[str],
               data: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        if kind not in KINDS or kind == DROPPED:
            raise ValueError("not a kind of this stream")
        event: Dict[str, Any] = {"at": round(self._clock(), 3), "role": self.role, "kind": kind,
                                 "who": _one_line(who if who else self.s.who[self.role], 12),
                                 "say": _one_line(say, self.s.say_max_chars)}
        if not isinstance(say, str) or not event["say"]:
            raise ValueError("an event says something, in words")
        checked = _checked_id(kind, ident)
        if checked is not None:
            event["id"] = checked
        if refs:
            event["refs"] = _checked_refs(refs)
        if data:
            event["data"] = dict(data)
        return event

    def _put(self, event: Dict[str, Any]) -> bool:
        with self._state:
            self._pending += 1
        try:
            self._queue.put_nowait(event)
            return True
        except queue.Full:
            with self._state:
                self._pending -= 1
                self._dropped += 1
                self._state.notify_all()
            return False

    def new_id(self, family: str) -> str:
        """The next ``f-`` / ``i-`` / ``o-`` / ``v-`` identifier (:meth:`Ids.take`)."""
        return self.ids.take(family)

    def fits(self, kind: str, say: str, *, id: Optional[str] = None,  # noqa: A002
             data: Optional[Mapping[str, Any]] = None) -> bool:
        """Whether this event would be written whole -- its ``data`` kept
        (:meth:`_sized`). A publisher with a large structure trims it until it
        fits rather than lose all of it. False for an event this stream
        refuses. NEVER raises."""
        try:
            return _fits(self._event(kind, say, id, None, (), data), self.s.event_max_bytes)
        except Exception:  # noqa: BLE001
            return False

    # -- the writer thread -----------------------------------------------------------------------

    def start(self) -> None:
        """Reserve this role's identifier blocks and start the writer. BLOCKS
        (a file): at boot, never on a running loop."""
        for family in self.s.reserve.get(self.role, ()):
            try:
                self.ids.reserve(family)
            except SpineError as exc:
                logger.warning("[event_spine] %s: %s", self.role, exc)
        if self._thread is None:
            self._thread = threading.Thread(target=self._serve, name="event-spine", daemon=True)
            self._thread.start()

    def _serve(self) -> None:
        while True:
            batch, stop = self._next_batch()
            if batch:
                self._write(batch)
            self._refill()
            if stop:
                return

    def _next_batch(self) -> Tuple[List[Dict[str, Any]], bool]:
        """Wait for one event, then take what else is queued, up to ``batch_max``."""
        batch: List[Dict[str, Any]] = []
        item = self._queue.get()
        while True:
            if item is _STOP:
                return batch, True
            batch.append(item)
            if len(batch) >= self.s.batch_max:
                return batch, False
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return batch, False

    def _write(self, batch: List[Dict[str, Any]]) -> None:
        with self._state:
            dropped, self._dropped = self._dropped, 0
        records = [self._sized(event) for event in batch]
        if dropped:
            records.insert(0, self._dropped_notice(dropped))
        try:
            self.ring.append(records)
            self.written += len(records)
            _wake_followers()
        except Exception as exc:  # noqa: BLE001 -- the thread outlives a write that failed
            dropped += len(batch)
            logger.warning("[event_spine] %d event(s) not written: %s", len(batch), exc)
            with self._state:
                self._dropped += dropped
        with self._state:
            self._pending -= len(batch)
            self._state.notify_all()

    def _dropped_notice(self, count: int) -> Dict[str, Any]:
        return {"at": round(self._clock(), 3), "role": self.role, "kind": DROPPED, "who": self.s.who[self.role],
                "say": f"{count} event(s) were not kept: the stream could not be written fast enough",
                "data": {"count": count}}

    def _sized(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """*event* as it is written: its ``data`` left out, and said so, when
        it cannot be serialised or makes the line longer than ``event_max_bytes``."""
        if _fits(event, self.s.event_max_bytes):
            return event
        return dict({k: v for k, v in event.items() if k != "data"}, data_left_out=True)

    def _refill(self) -> None:
        for family in self.ids.low():
            try:
                self.ids.reserve(family)
            except SpineError as exc:
                logger.debug("[event_spine] %s", exc)

    # -- ending ------------------------------------------------------------------------------------

    def flush(self, timeout_s: float) -> bool:
        """Wait until every event published before this call is written or
        counted as dropped; False when *timeout_s* passes first."""
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self._state:
            while self._pending > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._state.wait(left)
        return True

    def close(self) -> None:
        """Write what is queued, stop the writer, hand back unused identifiers."""
        thread, self._thread = self._thread, None
        if thread is not None:
            self._queue.put(_STOP)
            thread.join(self.s.lock_timeout_s * 2)
            if not thread.is_alive():
                self.ids.release()

    def stats(self) -> Dict[str, int]:
        with self._state:
            return {"pending": self._pending, "dropped": self._dropped, "written": self.written,
                    "refused": self.refused, "inline_id_reservations": self.ids.inline}


# -- readers ------------------------------------------------------------------------------------------

_wakers_lock = threading.Lock()
_wakers: List[threading.Event] = []


def _wake_followers() -> None:
    with _wakers_lock:
        for waker in _wakers:
            waker.set()


def _cursor_path(folder: Path, name: str) -> Path:
    if not _NAME.match(name):
        raise SpineError(f"{name!r} is not a reader's name")
    return folder / "cursors" / f"{name}.json"


def saved_position(folder: Path, name: str) -> int:
    """The seq the reader *name* has handled through; 0 when it has none."""
    try:
        after = json.loads(_cursor_path(folder, name).read_text(encoding="utf-8"))["after"]
        return after if isinstance(after, int) and not isinstance(after, bool) and after >= 0 else 0
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def has_position(folder: Path, name: str) -> bool:
    """True when the reader *name* has a kept position (it has run here before)."""
    return _cursor_path(folder, name).is_file()


def save_position(folder: Path, name: str, after: int) -> None:
    """Keep the reader *name*'s position. BLOCKS (an atomic 0600 write)."""
    from backend.core.ouroboros.governance import durable_io
    path = _cursor_path(folder, name)
    state_dirs.private_dir(path.parent)
    durable_io.atomic_write_text(path, json.dumps({"after": int(after)}))


class Follower:
    """A reader with a saved position: *handle* is given each :class:`Batch`
    in order, on this follower's own thread. It reads, it never writes to the
    ring, and nothing waits for it (module docstring)."""

    def __init__(self, name: str, handle: Callable[[Batch], None], s: Settings, folder: Path) -> None:
        _cursor_path(folder, name)
        self.name, self._handle, self.s, self.folder = name, handle, s, Path(folder)
        self.ring = Ring(self.folder, s)
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.errors = 0

    def step(self) -> int:
        """Handle what is new; how many events and lost events that was. A
        handler that raises costs that batch its handling (counted, logged):
        the position still moves, so one bad event never stops the reader."""
        after = saved_position(self.folder, self.name)
        batch = self.ring.read(after)
        if not batch.events and not batch.lost:
            return 0
        try:
            self._handle(batch)
        except Exception:  # noqa: BLE001
            self.errors += 1
            logger.warning("[event_spine] reader %s: a batch was not handled", self.name, exc_info=True)
        save_position(self.folder, self.name, batch.after)
        return len(batch.events) + batch.lost

    def _run(self) -> None:
        delay, seen = self.s.poll_min_s, -1
        while not self._stop.is_set():
            size = self.ring.size()
            if size != seen:
                seen, delay = size, self.s.poll_min_s
                try:
                    while self.step():
                        pass
                except Exception:  # noqa: BLE001 -- the reader outlives a file it could not read or keep
                    logger.debug("[event_spine] reader %s: step failed", self.name, exc_info=True)
            else:
                delay = min(self.s.poll_max_s, delay * 2)
            self._wake.wait(delay)
            self._wake.clear()

    def start(self) -> None:
        if self._thread is None:
            with _wakers_lock:
                _wakers.append(self._wake)
            self._thread = threading.Thread(target=self._run, name=f"spine-{self.name}", daemon=True)
            self._thread.start()

    def close(self) -> None:
        thread, self._thread = self._thread, None
        self._stop.set()
        self._wake.set()
        with _wakers_lock:
            if self._wake in _wakers:
                _wakers.remove(self._wake)
        if thread is not None:
            thread.join(self.s.poll_max_s * 2 + 1)


# -- the unified supervisor's log -----------------------------------------------------------------------

LOG_READER = "supervisor_log"
_log = logging.getLogger("jarvis.spine")


def log_line(event: Mapping[str, Any]) -> str:
    """One event as the supervisor's log says it: who, the identifier, the
    sentence, and any identifier it refers to that the sentence did not name
    -- so a search for an identifier finds every line about it."""
    ident, say = event.get("id"), str(event.get("say", ""))
    named = [ref for ref in (event.get("refs") or ()) if isinstance(ref, str) and ref not in say]
    parts = [str(ident)] if ident and str(ident) not in say else []
    parts.append(say)
    if named:
        parts.append("· " + " ".join(named))
    return f"{str(event.get('who', '')):<8}{' '.join(parts)}"


def _into_log(batch: Batch) -> None:
    if batch.lost:
        _log.warning("spine   %d event(s) were not kept before this reader saw them", batch.lost)
    for event in batch.events:
        _log.info(log_line(event))


# -- one per process ------------------------------------------------------------------------------------

_lock = threading.Lock()
_spine: Optional[Spine] = None
_log_follower: Optional[Follower] = None


def attach(role: str) -> Optional[Spine]:
    """This process publishes as *role*. Once per process; the same publisher
    is returned after. None when the policy does not hold. BLOCKS (reserves
    identifiers): at boot, never on a running loop."""
    global _spine
    with _lock:
        if _spine is None:
            s = settings()
            if s is None:
                return None
            created = Spine(role, s, directory())
            created.start()
            atexit.register(created.close)
            _spine = created
        return _spine


def spine() -> Optional[Spine]:
    return _spine


def publish(kind: str, say: str, **fields: Any) -> bool:
    """Publish on this process's spine; False when it has none. NEVER raises."""
    attached = _spine
    return attached.publish(kind, say, **fields) if attached is not None else False


def new_id(family: str) -> Optional[str]:
    """The next identifier of *family*; None when this process has no spine
    or the identifier could not be had (said at warning)."""
    attached = _spine
    if attached is None:
        return None
    try:
        return attached.new_id(family)
    except SpineError as exc:
        logger.warning("[event_spine] %s", exc)
        return None


def new_id_now(family: str) -> Optional[str]:
    """The next identifier of *family* when one is already reserved: never a
    file, never a wait, NEVER raises (None: no spine, no such family, or the
    block is empty until the writer thread refills it). For a caller on a
    loop that must not block -- a spoken turn."""
    attached = _spine
    if attached is None:
        return None
    try:
        return attached.ids.take_now(family)
    except Exception:  # noqa: BLE001
        return None


def fits(kind: str, say: str, **fields: Any) -> bool:
    """Whether this event would be written whole on this process's spine
    (:meth:`Spine.fits`); True when there is no spine (nothing is written,
    so nothing need be trimmed). NEVER raises."""
    attached = _spine
    return attached.fits(kind, say, **fields) if attached is not None else True


def follow_into_log() -> Optional[Follower]:
    """Start writing the stream into this process's log (logger
    ``jarvis.spine``), from where the last run's reader stopped. Once per
    process. The log's own handlers are queued (``log_queue``), so a line
    costs this reader an enqueue. A reader with no kept position starts at
    the ring's end: the log is not filled with everything the ring still
    keeps. BLOCKS (files): at boot, off the loop."""
    global _log_follower
    with _lock:
        if _log_follower is None:
            s = settings()
            if s is None:
                return None
            folder = directory()
            if not has_position(folder, LOG_READER):                # never run here, or its position was lost:
                save_position(folder, LOG_READER, Ring(folder, s).last_seq())  # from now, not the ring's past
            _log_follower = Follower(LOG_READER, _into_log, s, folder)
            _log_follower.start()
            atexit.register(_log_follower.close)
        return _log_follower


def read(after: int = 0, limit: Optional[int] = None) -> Batch:
    """Events after *after* from this machine's ring (:meth:`Ring.read`).
    Starts nothing. An empty batch when the policy does not hold."""
    s = settings()
    return Ring(directory(), s).read(after, limit) if s is not None else Batch((), 0, max(0, int(after)))


def find(ref: str) -> List[Dict[str, Any]]:
    """Every kept event about the identifier *ref*, oldest first. Starts nothing."""
    s = settings()
    return Ring(directory(), s).find(ref) if s is not None and is_id(ref) else []


def is_id(ref: Any) -> bool:
    """True when *ref* is written as an identifier of this stream (``f-N``, ``i-N``, ``o-N``, ``v-N``)."""
    m = _ID.match(ref) if isinstance(ref, str) else None
    return m is not None and m.group(1) in ID_PREFIX.values()


def reset_for_tests() -> None:
    global _spine, _log_follower, _said_missing
    with _lock:
        for held in (_log_follower, _spine):
            if held is not None:
                held.close()
        _spine = _log_follower = None
        _said_missing = False


__all__ = ["Batch", "DROPPED", "Follower", "ID_PREFIX", "Ids", "KINDS", "LOG_READER", "Ring", "Settings", "Spine",
           "SpineError", "attach", "directory", "find", "fits", "follow_into_log", "has_position", "is_id", "log_line", "new_id", "new_id_now", "parse",
           "publish",
           "read", "reset_for_tests", "save_position", "saved_position", "settings", "spine"]
