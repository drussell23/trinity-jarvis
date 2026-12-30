"""
shm_frame_reader - the capture streams' shared-memory frame rings, read from Python.

The ring's layout has ONE definition, the native one
(``CSightCapture/shm_frame_bridge.h``), and the native reader built
from it (``fast_capture_stream.RingReader``) is the only code that reads it.
This module spells no offset; it names the rings (:func:`ring_name`) and
gives Python callers the frames.

What a read returns is a COPY of one whole frame: the writer marks each slot
being written (a seqlock), and a frame it was writing while the reader copied
is read again, never returned. The view into a slot this module used to hand
out was overwritten under its holder once the writer came round the ring.
The copy can be RGB, converted as it is made (the one pass both callers used
to make a second copy for).

A reader WAITS on its ring (:meth:`ShmFrameReader.wake_fd`, for
``loop.add_reader``): the writer wakes it once per burst of commits, and
its end of file is the stream ending. :meth:`ShmFrameReader.ack` takes the
wake BEFORE the ring is read, so a frame committed after the read wakes
again. The heartbeat (:meth:`heartbeat_ns`) moves on every delivery from
the capture source, a frame written or not; :meth:`content_seq` only on a
frame whose picture changed.

What CHANGED is read without a pixel (:meth:`ShmFrameReader.changes_since`):
every frame committed after a number, as its slot's metadata says -- the
frame's status, scales and the regions the capture source said changed --
so a reader that only needs to know whether a part of the screen moved (a
window settling: ``window_settle``) never copies a frame to find out. A
frame the ring no longer holds is never guessed: the answer says it lapped.

A ring of another layout (a writer of another version) is refused, not read.
A ring a crashed writer left is reclaimed by the next writer of that name
(``ShmFrameWriter.open``); a reader never unlinks one.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

#: The main display stream's ring. Every other ring is named from it.
SHM_NAME = b"/jarvis_frame_bridge"
_SHM_NAME_MAX = 31          # PSHMNAMLEN on macOS


def ring_name(display_id: int = 0, window_id: int = 0) -> bytes:
    """The shared-memory ring one stream writes: a window's (*window_id*), or
    a whole display's (*display_id*; 0, the main display, keeps the original
    name). One ring per stream, so two streams -- the user's screen and
    JARVIS's ghost display, or a window -- never write into one."""
    if window_id:
        name = SHM_NAME + b".w" + str(int(window_id)).encode()
    else:
        name = SHM_NAME if not display_id else SHM_NAME + b"." + str(int(display_id)).encode()
    if len(name) > _SHM_NAME_MAX:
        raise ValueError(f"shm name {name!r} is longer than {_SHM_NAME_MAX}")
    return name


def _extension() -> Tuple[Optional[Any], str]:
    """The capture extension (its ring reader), or None and why."""
    from backend.vision import capture_extension
    fast_capture_stream, why = capture_extension.load()      # never a build older than its sources
    if fast_capture_stream is None:
        return None, why
    if not hasattr(fast_capture_stream, "RingReader"):
        return None, "the capture extension is older than its sources (no RingReader): rebuild it"
    return fast_capture_stream, ""


_STATE_NAMES: Dict[int, str] = {}


def _state_names(extension: Any) -> Dict[int, str]:
    """state value -> name, from the extension that defines them."""
    if not _STATE_NAMES:
        _STATE_NAMES.update({int(v): str(k) for k, v in extension.ring_layout()["states"].items()})
    return _STATE_NAMES


Rect = Tuple[float, float, float, float]


@dataclass(frozen=True)
class FrameChange:
    """What one committed frame said, without its pixels. *dirty* is in the
    delivered buffer's pixels (*source_size*); *changed* False: a heartbeat
    (the picture did not change)."""

    counter: int
    changed: bool
    dirty_given: bool
    dirty_overflow: bool
    dirty: Tuple[Rect, ...]
    size: Tuple[int, int]
    source_size: Tuple[int, int]
    scale_factor: float = 0.0
    content_scale: float = 0.0
    status_given: bool = False
    status: int = 0

    @property
    def localized(self) -> bool:
        """The source said exactly which regions changed (none overflowed)."""
        return self.dirty_given and not self.dirty_overflow


@dataclass(frozen=True)
class FrameChanges:
    """Every frame committed after a number that the ring still holds, oldest
    first; *counter*: the number to ask after next; *lapped*: some frame
    since is no longer in the ring, so what it changed is not known."""

    counter: int
    lapped: bool
    changes: Tuple[FrameChange, ...]


def _change(raw: Dict[str, Any]) -> FrameChange:
    return FrameChange(counter=int(raw["counter"]), changed=bool(raw["changed"]),
                       dirty_given=bool(raw["dirty_given"]), dirty_overflow=bool(raw["dirty_overflow"]),
                       dirty=tuple(tuple(float(v) for v in r) for r in raw["dirty"]),  # type: ignore[misc]
                       size=(int(raw["size"][0]), int(raw["size"][1])),
                       source_size=(int(raw["source_size"][0]), int(raw["source_size"][1])),
                       scale_factor=float(raw["scale_factor"]), content_scale=float(raw["content_scale"]),
                       status_given=bool(raw["status_given"]), status=int(raw["status"]))


class ShmFrameReader:
    """One ring, read: whole frames only, copied."""

    def __init__(self, name: bytes = SHM_NAME, wake_dir: str = "") -> None:
        """*wake_dir*: the folder of the ring's wake channel when its writer
        is another process (the sight daemon's own folder)."""
        self._name = name
        self._wake_dir = wake_dir
        self._ring: Any = None
        self._last_counter = 0
        self.width = 0
        self.height = 0
        self.channels = 0
        self.frame_size = 0
        #: Why the last open failed ("" when it did not).
        self.last_error = ""
        #: What the last frame read was (counter, capture_ns, slot, status, flags, attempts).
        self.last_info: Dict[str, Any] = {}

    def open(self) -> bool:
        """Map the ring; False (``last_error`` says why) when there is none,
        or it is of another layout."""
        if self._ring is not None:
            return True
        extension, why = _extension()
        if extension is None:
            self.last_error = why
            return False
        ring = extension.RingReader(self._name.decode(), self._wake_dir)
        if not ring.open():
            self.last_error = ring.last_error
            return False
        self._ring = ring
        self.width, self.height = ring.width, ring.height
        self.channels, self.frame_size = ring.channels, ring.frame_size
        self.last_error = ""
        logger.info("[ShmRing] Open %s: %dx%dx%d (writer pid %d)", self._name.decode(),
                    self.width, self.height, self.channels, ring.writer_pid)
        return True

    def read_latest(self, rgb: bool = False) -> Tuple[Optional[np.ndarray], int]:
        """``(frame, counter)``: the newest whole frame committed since the
        last one this reader returned -- BGRA as written, or RGB when *rgb* --
        or ``(None, counter)`` when there is none newer."""
        if self._ring is None:
            return None, 0
        got = self._ring.read_latest(self._last_counter, rgb)
        if got is None:
            return None, int(self._ring.counter())
        frame, info = got
        self._last_counter = int(info["counter"])
        self.last_info = info
        return frame, self._last_counter

    def read_frame(self, rgb: bool = False) -> Tuple[Optional[np.ndarray], int]:
        return self.read_latest(rgb)

    def read_current(self, rgb: bool = False) -> Tuple[Optional[np.ndarray], int]:
        """``(frame, counter)``: the newest whole frame committed, whether or
        not this reader returned it before -- for a caller that wants what the
        screen shows now on a stream that writes only changed pictures."""
        if self._ring is None:
            return None, 0
        got = self._ring.read_latest(0, rgb)
        if got is None:
            return None, int(self._ring.counter())
        frame, info = got
        self._last_counter = max(self._last_counter, int(info["counter"]))
        self.last_info = info
        return frame, int(info["counter"])

    def changes_since(self, after: int) -> Optional[FrameChanges]:
        """What every frame committed after frame *after* said (no pixel is
        copied); None when the ring is not open."""
        if self._ring is None:
            return None
        got = self._ring.changes_since(int(after))
        if got is None:
            return None
        return FrameChanges(int(got["counter"]), bool(got["lapped"]), tuple(_change(c) for c in got["changes"]))

    def has_new_frame(self) -> bool:
        return self._ring is not None and int(self._ring.counter()) > self._last_counter

    def wake_fd(self) -> Optional[int]:
        """The file descriptor that becomes readable when a frame is committed
        (and at end of file when the writer is gone); None, with
        ``last_error``, when there is no channel to the ring's writer."""
        if self._ring is None:
            return None
        fd = int(self._ring.wake_fd())
        if fd < 0:
            self.last_error = self._ring.last_error
            return None
        return fd

    def ack(self) -> bool:
        """Take the wake (before reading the ring). False when the writer is
        gone -- its stream ended -- or there is no channel."""
        return self._ring is not None and int(self._ring.ack_wake()) == 1

    def heartbeat_ns(self) -> int:
        """The writer's last delivery from the capture source, on the ring's
        clock (``fast_capture_stream.ring_clock_ns``); 0 before the first."""
        return int(self._ring.heartbeat_ns()) if self._ring is not None else 0

    def heartbeat_age_s(self) -> Optional[float]:
        """Seconds since the capture source last delivered, read on the same
        clock the writer stamps; None before the first delivery."""
        beat = self.heartbeat_ns()
        extension, _ = _extension()
        if not beat or extension is None:
            return None
        return max(0, int(extension.ring_clock_ns()) - beat) / 1e9

    def content_seq(self) -> int:
        """Frames whose picture changed so far."""
        return int(self._ring.content_seq()) if self._ring is not None else 0

    def beat_count(self) -> int:
        """Deliveries from the capture source so far, a frame written or not."""
        return int(self._ring.beat_count()) if self._ring is not None else 0

    def take_beat_gap_max_s(self) -> float:
        """The longest gap between two deliveries since this was last taken
        (seconds; 0.0: none since). Taking it resets it -- one taker per ring."""
        return int(self._ring.take_beat_gap_max_ns()) / 1e9 if self._ring is not None else 0.0

    def counter(self) -> int:
        """Frames committed so far."""
        return int(self._ring.counter()) if self._ring is not None else 0

    def stream_state(self) -> str:
        """What the stream is doing, by name (the extension's own table:
        ``ring_layout()['states']``); "stopped" when the ring is not open."""
        extension, _ = _extension()
        if self._ring is None or extension is None:
            return "stopped"
        return _state_names(extension).get(int(self._ring.stream_state()), "unknown")

    def last_error_code(self) -> int:
        """The capture source's error code with the last stop (0: none)."""
        return int(self._ring.last_error_code()) if self._ring is not None else 0

    def probe(self) -> bool:
        """Ask to be woken by the next delivery, a frame written or not (an
        on-demand liveness check); False when there is no channel to the writer."""
        return self._ring is not None and bool(self._ring.probe())

    def close(self) -> None:
        if self._ring is not None:
            self._ring.close()
            self._ring = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001 -- at interpreter exit the extension may be gone
            pass


__all__ = ["FrameChange", "FrameChanges", "SHM_NAME", "ShmFrameReader", "ring_name"]
