"""loop_timeline -- every stall of an event loop in a measured run, with the line that held it.

``hud.loop_sentinel`` counts stalls and ``hud.stall_sampler`` dumps every
thread's stack for the worst of them, on a budget (whole dumps are large).
Neither gives a full ranking: most stalls of a session have no stack. For a
measured run this keeps one small row for EVERY stall over the policy's bound:

* the loop itself times the gap between two of its own ticks (exact, one
  subtraction and, past the bound, one append);
* a thread looks at where the loop's thread is, repeatedly, once a tick is late
  -- before the bound is reached, so a stall only just over it was still seen --
  and the place seen most often is the stall's.

A place is ``path:line in function``: the innermost code of this repository
(``stall_ledger.own_frame``), and ``at``, the innermost frame whoever's it is.

What a row says when no code of ours was holding the loop (``held``):

* ``idle``: the loop's thread was waiting in its selector and still could not
  tick -- it was not scheduled (paging, a busy machine) or another thread held
  the interpreter;
* ``unseen``: no look got through in time. This thread needs the interpreter
  lock too, so native code that keeps it (a garbage collection, a C extension)
  blinds it -- and so does a machine too busy to run it. A look that came late
  and found the loop idle says only that the stall was over: it is ``unseen``,
  never ``idle``. ``gc-pauses.jsonl`` holds the collections; the report joins them.

Armed for a measured run only (:mod:`measured_run`). NEVER raises into the loop.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

NAME = "loop-stalls"
CODE, IDLE, UNSEEN = "code", "idle", "unseen"
_KEYS = ("heartbeat_interval_ms", "stall_threshold_ms", "sample_interval_ms", "max_pending")


@dataclass(frozen=True)
class Settings:
    beat_s: float
    over_s: float
    look_s: float
    pending: int

    @property
    def suspect_s(self) -> float:
        """A tick this old is looked at: half the bound early, so a stall just over it is still seen."""
        return self.beat_s + self.over_s / 2.0


def parse(raw: Any) -> Settings:
    from backend.core.measured_run import positive

    found = positive(raw, *_KEYS)
    if found["sample_interval_ms"] > found["stall_threshold_ms"] / 2.0:
        raise ValueError("sample_interval_ms must be at most half of stall_threshold_ms, or a short stall is never seen")
    return Settings(found["heartbeat_interval_ms"] / 1000.0, found["stall_threshold_ms"] / 1000.0,
                    found["sample_interval_ms"] / 1000.0, int(found["max_pending"]))


def place_of(frame: Any) -> Tuple[str, str, str]:
    """(held, place, at) of a thread's current *frame* (module docstring)."""
    from backend.core import stall_ledger
    from backend.core.turn_trace import _short

    at = f"{_short(frame.f_code.co_filename)}:{frame.f_lineno} in {frame.f_code.co_name}"
    if frame.f_code.co_filename.endswith("selectors.py") and frame.f_code.co_name == "select":
        return IDLE, "", at
    own = stall_ledger.own_frame(frame)
    if own is None:
        return CODE, "", at
    path, _, function = own[1].partition(" in ")
    return CODE, f"{path}:{own[0].f_lineno} in {function}", at


class LoopTimeline:
    def __init__(self, cfg: Settings, put: Callable[[Dict[str, Any]], None], *, process: str) -> None:
        self.cfg, self._put, self.process = cfg, put, process
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread_id: Optional[int] = None
        self._beat = 0.0
        self._ticks = 0
        #: Where each tick is marked for other processes (``loop_heartbeat.Beat``), or None.
        self.heartbeat: Any = None
        self._closed: Deque[Tuple[float, float, float]] = deque(maxlen=cfg.pending)
        self._seen: Dict[float, "Counter[Tuple[str, str, str]]"] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="loop-timeline", daemon=True)

    # -- on the loop ---------------------------------------------------------------------------

    def start(self) -> None:
        """Begin, on the running loop (its thread calls this)."""
        self._loop, self._thread_id = asyncio.get_running_loop(), threading.get_ident()
        self._beat = time.monotonic()
        self._loop.call_later(self.cfg.beat_s, self._tick)
        self._thread.start()

    def _tick(self) -> None:
        now = time.monotonic()
        lag = now - self._beat - self.cfg.beat_s
        if lag >= self.cfg.over_s:
            self._closed.append((self._beat, lag, time.time()))
        self._ticks += 1
        self._beat = now
        if self.heartbeat is not None:
            self.heartbeat.mark(now, self._ticks)          # a memory store: readable by the guide
        if not self._stop.is_set() and self._loop is not None:
            self._loop.call_later(self.cfg.beat_s, self._tick)

    # -- on the watching thread ----------------------------------------------------------------

    def _pause(self) -> float:
        """Until the tick would be suspect; while it is, the interval between two looks."""
        return max(self.cfg.look_s, self.cfg.suspect_s - (time.monotonic() - self._beat))

    def _run(self) -> None:
        while True:
            pause, asked = self._pause(), time.monotonic()
            if self._stop.wait(pause):
                return
            try:
                self._look(blind_s=time.monotonic() - asked - pause)
                self._settle()
            except Exception:  # noqa: BLE001 -- a witness never dies of a fault
                logger.debug("[LoopTimeline] a look failed", exc_info=True)

    def _look(self, blind_s: float = 0.0) -> None:
        """Where the loop's thread is, if its tick is late. *blind_s*: how much later than asked this look came."""
        beat = self._beat
        if time.monotonic() - beat < self.cfg.suspect_s:
            return
        frame = sys._current_frames().get(self._thread_id or 0)
        if frame is not None and self._beat == beat:       # still the same late tick
            found = place_of(frame)
            if found[0] == IDLE and blind_s >= self.cfg.over_s / 2.0:
                found = (UNSEEN, "", "")
            self._seen.setdefault(beat, Counter())[found] += 1

    def _settle(self) -> None:
        """A row for each stall that ended; the looks at a tick that came just in time are forgotten."""
        while self._closed:
            beat, lag, ended = self._closed.popleft()
            self._put(self._row(beat, lag, ended, self._seen.pop(beat, Counter())))
        for beat in [b for b in self._seen if b < self._beat and not any(b == c[0] for c in list(self._closed))]:
            del self._seen[beat]

    def _row(self, beat: float, lag: float, ended: float, seen: "Counter[Tuple[str, str, str]]") -> Dict[str, Any]:
        from backend.core import host_power

        (held, place, at), hits = seen.most_common(1)[0] if seen else ((UNSEEN, "", ""), 0)
        return {"kind": "stall", "t": round(ended, 3), "process": self.process, "from_mono": round(beat, 4), "ms": round(lag * 1000.0, 1),
                "held": held, "place": place, "at": at, "looks": sum(seen.values()), "hits": hits,
                "waking": host_power.waking() is not None}

    def close(self) -> Dict[str, Any]:
        """Stop, and what the watching itself did (ticks)."""
        self._stop.set()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)            # it may be writing the last row
        self._settle()
        return {"kind": "totals", "process": self.process, "ticks": self._ticks}


_armed: Optional[LoopTimeline] = None


def _heartbeat(process: str) -> Any:
    """The run's heartbeat file for *process*, or None when it cannot be made (the run goes on without)."""
    from backend.core import loop_heartbeat, measured_run

    try:
        folder = measured_run.folder()
        return loop_heartbeat.Beat(loop_heartbeat.path_for(folder, process)) if folder is not None else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("[LoopTimeline] no heartbeat file: %s: %s", type(exc).__name__, exc)
        return None


def start_if_measured(process: str) -> str:
    """Arm it for the running loop when this process is measured, once; what was
    done, in words. NEVER raises."""
    global _armed
    from backend.core import measured_run

    try:
        if measured_run.folder() is None:
            return "off (not a measured run)"
        if _armed is not None:
            return "already armed"
        cfg, rows = parse(measured_run.section("loop")), measured_run.queue(NAME)
        assert rows is not None
        found = LoopTimeline(cfg, rows.put, process=process)
        found.heartbeat = _heartbeat(process)
        found.start()
        _armed = found
        rows.put({"kind": "armed", "process": process, "threshold_ms": cfg.over_s * 1000.0,
                  "heartbeat_ms": cfg.beat_s * 1000.0})
        return f"armed -> {rows.path}"
    except Exception as exc:  # noqa: BLE001 -- the loop goes on unmeasured, and says so
        logger.warning("[LoopTimeline] NOT armed: %s: %s", type(exc).__name__, exc)
        return f"NOT armed: {type(exc).__name__}: {exc}"
