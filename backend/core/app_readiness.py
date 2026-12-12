"""
app_readiness - when an app that was opened is ready to be worked in, and what it is showing.

WHY
---
2026-11-23 09:57, "open TextEdit and type live text one": the hands asked for
TextEdit, and ten seconds passed before they looked at it. An open waited for
"a window with a known frame" (``desktop_open``), bounded by
``JARVIS_OPEN_WINDOW_WAIT_S`` -- and TextEdit came up with NO window. Nothing
could tell "its window is not there yet" from "it has none", so the whole
budget was spent, every time, on every app that starts without a document:
TextEdit, Preview, Pages, a Safari whose windows are all closed.

WHAT
----
Readiness is two questions, each with an answer the system gives:

1. **Has it launched?** The system says the app finished launching
   (``NSRunningApplication.isFinishedLaunching``) and the app answers an
   Accessibility request (it is serving its event loop). Until the first,
   it is LAUNCHING; finished but not answering, it is NOT_ANSWERING (busy,
   hung, or not an app a person works in) -- both are waited for on
   evidence (``adaptive_poll``), bounded by the launch budget, and said as
   what they are: a slow launch is real, and so is an app that stopped
   answering long after it launched.
2. **What is it showing?** Asked directly (the hands' worker,
   ``ax_windows.app_state``), and answered as one of FOUR typed states:

   * ``ready_with_window`` -- a window a person can work in, here, with a frame;
   * ``ready_with_open_panel`` -- the system's Open dialog (a window of its
     own, as TextEdit shows with iCloud on, or a sheet): a "New Document"
     button or a dismissal away from a document;
   * ``ready_minimized_or_other_space`` -- it has windows, none here: in the
     Dock, hidden, or on another Space. Bringing the app forward shows them;
   * ``ready_windowless`` -- launched, answering, and no window anywhere.

   Every one of them is READY: whoever opened the app acts on the state at
   once -- nothing is waited for that the app has already said it does not
   have.

A state with a window in it is final the moment it is seen. An app that was
launched just now and shows none gets one short, LEARNED settle
(:func:`settle_s`): how long this app's first window has taken to appear
after it finished launching, as observed here (Jacobson/Karels: mean + 4
deviations), never less than ``JARVIS_APP_SETTLE_S`` and never more than
``JARVIS_APP_SETTLE_MAX_S`` -- asked on evidence, ended the moment a window
shows. An app that was already running has nothing to settle.

The facts come from one read (``app_state``); :func:`classify` is pure.
NEVER raises: what cannot be told is ``unknown``, and the caller falls back
to what it did before.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

READY_WITH_WINDOW = "ready_with_window"
READY_WINDOWLESS = "ready_windowless"
READY_WITH_OPEN_PANEL = "ready_with_open_panel"
READY_MINIMIZED_OR_OTHER_SPACE = "ready_minimized_or_other_space"
NOT_RUNNING = "not_running"
LAUNCHING = "launching"
#: Finished launching, but not answering Accessibility: busy, hung, or not an
#: app a person works in -- never "still launching" (2026-11-25: an extension
#: that had finished launching hours before was "still launching" for good).
NOT_ANSWERING = "not_answering"
UNKNOWN = "unknown"

READY = frozenset({READY_WITH_WINDOW, READY_WINDOWLESS, READY_WITH_OPEN_PANEL, READY_MINIMIZED_OR_OTHER_SPACE})
#: States with a window in them: final when seen.
SHOWING = frozenset({READY_WITH_WINDOW, READY_WITH_OPEN_PANEL})


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(max(float(os.environ.get(name, "") or default), lo), hi)
    except ValueError:
        return default


def launch_budget_s() -> float:
    """The most an app may take to finish launching and answer
    (``JARVIS_OPEN_WINDOW_WAIT_S``: the budget an open always had)."""
    return _num("JARVIS_OPEN_WINDOW_WAIT_S", 10.0, 0.1, 120.0)


def first_ask_s() -> float:
    return _num("JARVIS_APP_READY_FIRST_ASK_S", 0.02, 0.001, 1.0)


@dataclass(frozen=True)
class Readiness:
    """One app, as it stands now."""

    state: str
    pid: Optional[int] = None
    #: The window a person would work in (``ready_with_window``, ``ready_with_open_panel``).
    window: str = ""
    window_id: Optional[int] = None
    frame: Optional[Tuple[int, int, int, int]] = None
    #: A sheet (not the Open dialog) is on that window: something is being asked.
    sheet: bool = False
    minimized: int = 0
    elsewhere: int = 0
    #: The app is the one in front; it is hidden (Cmd-H).
    front: bool = False
    hidden: bool = False
    #: ``ok`` | ``no_answer`` | ``untrusted`` (no Accessibility permission).
    accessibility: str = "ok"
    #: How long it was waited for: to launch, then to settle.
    waited_ms: float = 0.0
    settled_ms: float = 0.0

    @property
    def ready(self) -> bool:
        return self.state in READY

    def said(self, app: str) -> str:
        """The state in a sentence: for a log, a reply, the hands' own notes."""
        if self.state == READY_WITH_WINDOW:
            named = f' "{self.window}"' if self.window else ""
            return f"{app} is open with its window{named}" + (" (a sheet is showing on it)" if self.sheet else "")
        if self.state == READY_WITH_OPEN_PANEL:
            return (f"{app} is open and showing the system's Open dialog, with no document window yet: "
                    "its New Document button makes one, and Cancel dismisses it")
        if self.state == READY_MINIMIZED_OR_OTHER_SPACE:
            where = []
            if self.hidden:
                where.append("it is hidden")
            if self.minimized:
                where.append(f"{self.minimized} minimised")
            if self.elsewhere:
                where.append(f"{self.elsewhere} on another Space")
            return f"{app} is running with no window here ({', '.join(where) or 'its windows are elsewhere'})"
        if self.state == READY_WINDOWLESS:
            return f"{app} is running and has no window open: a new document or window has to be made first"
        if self.state == LAUNCHING:
            return f"{app} is still launching"
        if self.state == NOT_ANSWERING:
            return f"{app} is running but not answering (it may be busy or stuck)"
        if self.state == NOT_RUNNING:
            return f"{app} is not running"
        return f"what {app} is showing could not be told"


def classify(facts: Optional[Mapping[str, Any]]) -> Readiness:
    """*facts* (one ``app_state`` answer) as a :class:`Readiness`. Pure."""
    if not isinstance(facts, Mapping) or facts.get("ok") is False:
        return Readiness(UNKNOWN)
    pid = facts.get("pid")
    ax = str(facts.get("ax") or "no_answer")
    common: Dict[str, Any] = {"pid": int(pid) if pid is not None else None, "front": bool(facts.get("active")),
                              "hidden": bool(facts.get("hidden")), "accessibility": ax}
    if not facts.get("running"):
        return Readiness(NOT_RUNNING, **common)
    # "Launching" is the system's own word: it has not finished launching.
    # Finished, and still not answering, is another thing.
    if not facts.get("finished_launching"):
        return Readiness(LAUNCHING, **common)
    if ax == "no_answer":
        return Readiness(NOT_ANSWERING, **common)
    windows = [w for w in (facts.get("windows") or ()) if isinstance(w, Mapping)]
    here = [w for w in windows if not w.get("minimized")]
    minimized = sum(1 for w in windows if w.get("minimized"))
    elsewhere = max(0, int(facts.get("elsewhere") or 0))
    common.update(minimized=minimized, elsewhere=elsewhere)

    def shown(w: Mapping[str, Any]) -> Dict[str, Any]:
        box = w.get("frame")
        return {"window": str(w.get("window") or ""), "window_id": w.get("window_id"),
                "frame": tuple(int(v) for v in box) if box else None}

    if common["hidden"] and windows:
        return Readiness(READY_MINIMIZED_OR_OTHER_SPACE, **common)      # Cmd-H: its windows exist, none is shown
    panel = next((w for w in here if w.get("panel") == "open"), None)
    if panel is not None:
        return Readiness(READY_WITH_OPEN_PANEL, **shown(panel), **common)
    framed = [w for w in here if w.get("frame")]
    if framed:
        # The window a person works in: a standard one before a dialog or a palette.
        best = next((w for w in framed if w.get("subrole") == "AXStandardWindow"), framed[0])
        return Readiness(READY_WITH_WINDOW, sheet=best.get("panel") == "sheet", **shown(best), **common)
    if minimized or elsewhere:
        return Readiness(READY_MINIMIZED_OR_OTHER_SPACE, **common)
    return Readiness(READY_WINDOWLESS, **common)


#: What the hands can do next in each ready state, as data: the next step is
#: decided on these fields, never on a sentence about a dialog.
_LOCAL_ACTIONS: Dict[str, Tuple[str, ...]] = {
    READY_WITH_WINDOW: ("work_in_window",),
    READY_WITH_OPEN_PANEL: ("press_new_document", "choose_a_file", "cancel_dialog"),
    READY_WINDOWLESS: ("make_new_document_or_window",),
    READY_MINIMIZED_OR_OTHER_SPACE: ("bring_forward",),
}


def handoff(state: str) -> Dict[str, Any]:
    """The readiness of an opened app as a typed contract for whatever step
    comes next: ``readiness_state``, ``hands_can_proceed`` and
    ``available_local_actions``. Every ready state lets the hands proceed --
    an Open dialog or no window is where work in a document app STARTS.

    2026-11-23 12:31, live: the open said in a sentence that TextEdit was
    "showing its Open dialog, with no document window yet"; the model
    deciding the next step read that as "no document to type into", skipped
    the typing, and the task was planned again. {} for a state that was not
    asked ("")."""
    if not state:
        return {}
    return {"readiness_state": state, "hands_can_proceed": state in READY,
            "available_local_actions": list(_LOCAL_ACTIONS.get(state, ()))}


# -- how long THIS app's first window takes, learned -------------------------------------------

from backend.core.adaptive_poll import Learned as _Seen  # noqa: E402 -- the one learned bound


_FIRST_WINDOW: Dict[str, _Seen] = {}


def _key(app: str) -> str:
    return " ".join(str(app or "").lower().split())


def settle_s(app: str) -> float:
    """How long *app*, launched just now and showing no window, is given for
    one to appear: what its first window has taken here before (mean + 4
    deviations), at least ``JARVIS_APP_SETTLE_S``, at most
    ``JARVIS_APP_SETTLE_MAX_S``."""
    floor = _num("JARVIS_APP_SETTLE_S", 0.75, 0.0, 30.0)
    ceiling = max(floor, _num("JARVIS_APP_SETTLE_MAX_S", 3.0, 0.0, 60.0))
    seen = _FIRST_WINDOW.get(_key(app))
    return min(max(floor, seen.bound() if seen is not None else 0.0), ceiling)


def learn_first_window(app: str, seconds: float) -> None:
    """*app*'s first window appeared *seconds* after it had finished launching."""
    if seconds >= 0:
        _FIRST_WINDOW.setdefault(_key(app), _Seen()).observe(float(seconds))


# -- the read, and the two waits ----------------------------------------------------------------

async def observe(app: str = "", *, pid: Optional[int] = None, actuator: Any = None) -> Readiness:
    """What *app* (or *pid*) is showing NOW: one read through the hands'
    worker, classified. ``unknown`` when it cannot be asked. NEVER raises."""
    try:
        if actuator is None:
            from backend.ghost_hands.silent_actuator import SilentActuator
            actuator = SilentActuator.get_instance()
        command: Dict[str, Any] = {"cmd": "app_state"}
        if pid is not None:
            command["pid"] = int(pid)
        else:
            command["app"] = app
        return classify(await actuator.request(command))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 -- not told
        logger.debug("[AppReadiness] %s could not be asked", app or pid, exc_info=True)
        return Readiness(UNKNOWN)


async def settle(app: str, *, pid: Optional[int] = None, actuator: Any = None,
                 launched: Optional[bool] = None) -> Readiness:
    """*app* once it is ready to be worked in, as one of the four ready
    states -- or ``launching`` / ``not_running`` when the launch budget ran
    out first, or ``unknown`` when it could not be asked at all.

    *launched*: the caller knows the app was started just now (True) or was
    already running (False); None: read from the first look (an app not yet
    running, or still launching, was started just now).

    Two stages of the current turn's trace: ``app.wait_ready`` (the launch)
    and ``app.classify_state`` (what it shows, and the settle of an app
    launched just now that shows no window)."""
    from backend.core import turn_trace
    from backend.core.adaptive_poll import until

    loop = asyncio.get_running_loop()
    began = loop.time()
    first: Dict[str, Readiness] = {}
    last: Dict[str, Readiness] = {}

    async def look() -> Readiness:
        seen = await observe(app, pid=pid, actuator=actuator)
        first.setdefault("seen", seen)
        last["seen"] = seen
        return seen

    async def launched_and_answering() -> Optional[Readiness]:
        seen = await look()
        return seen if seen.state in READY or seen.state == UNKNOWN else None

    async with turn_trace.span("app.wait_ready", app=app) as stage:
        ready = await until(launched_and_answering, budget_s=launch_budget_s(), first_pause_s=first_ask_s())
        waited_ms = (loop.time() - began) * 1000.0
        if ready is None:
            ready = last.get("seen") or Readiness(UNKNOWN)
            logger.info("[AppReadiness] %s did not finish launching within %.0fs (%s)", app, launch_budget_s(),
                        ready.state)
        turn_trace.annotate(stage, state=ready.state, waited_ms=round(waited_ms, 1))
    if not ready.ready:
        return _with(ready, waited_ms=waited_ms)

    fresh = launched if launched is not None else first["seen"].state in (NOT_RUNNING, LAUNCHING, NOT_ANSWERING)
    settled_ms = 0.0
    async with turn_trace.span("app.classify_state", app=app) as stage:
        if fresh and ready.state not in SHOWING:
            # Launched just now and showing nothing: one learned settle, ended
            # the moment a window is there.
            answered = loop.time()

            async def showing() -> Optional[Readiness]:
                seen = await look()
                return seen if seen.state in SHOWING else None

            shown = await until(showing, budget_s=settle_s(app), first_pause_s=first_ask_s())
            settled_ms = (loop.time() - answered) * 1000.0
            if shown is not None:
                learn_first_window(app, settled_ms / 1000.0)
                ready = shown
            elif last.get("seen") is not None and last["seen"].ready:
                ready = last["seen"]
        elif fresh and ready.state in SHOWING:
            learn_first_window(app, 0.0)                     # its window was there by the time it answered
        turn_trace.annotate(stage, state=ready.state, launched_now=fresh, settled_ms=round(settled_ms, 1),
                            minimized=ready.minimized, elsewhere=ready.elsewhere)
    result = _with(ready, waited_ms=waited_ms, settled_ms=settled_ms)
    logger.info("[AppReadiness] %s: %s (launch %.0f ms, settle %.0f ms%s)", app, result.state, waited_ms, settled_ms,
                ", launched now" if fresh else "")
    return result


def _with(readiness: Readiness, **changes: Any) -> Readiness:
    from dataclasses import replace
    return replace(readiness, **changes)


def reset_for_tests() -> None:
    _FIRST_WINDOW.clear()


__all__ = ["LAUNCHING", "NOT_ANSWERING", "NOT_RUNNING", "READY", "READY_MINIMIZED_OR_OTHER_SPACE", "READY_WINDOWLESS",
           "READY_WITH_OPEN_PANEL", "READY_WITH_WINDOW", "SHOWING", "UNKNOWN", "Readiness", "classify",
           "handoff", "launch_budget_s", "learn_first_window", "observe", "settle", "settle_s"]
