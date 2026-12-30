"""
ghost_watch - "watch X for Y" on JARVIS's own display: free eyes first, paid eyes only when they must.

The Ghost Workspace, Part 3c (docs/architecture/GHOST_WORKSPACE.md): the
watcher (VMSI, "watch Terminal for 'build passed'") rebuilt on the parts the
workspace already has, so nothing is duplicated:

* the window goes to JARVIS's display through ``ghost_placement.to_ghost``
  -- the command names the app, so its consent is NAMED (decision 1); the
  lease is written first; nothing of the user's moves with it;
* it is watched through ``ghost_sight`` -- the one shared stream of that
  display (the Ferrari engine) -- and only the app's own window is read
  (``ghost_geometry.box_in_capture``);
* what JARVIS says goes through ``ghost_mode.say``; what was watched and
  how it ended goes into local memory (``voice_memory.record_turn``), the
  store the brains recall from -- so JARVIS knows what the user watches.

Detection is a COST LADDER, each rung asked only when the one below cannot
settle it (Ferrari PR2-7; what every watch shares is ``ghost_watch_ladder``):

0. A settled change, or no work at all: the stream sends only frames that
   differ, a window already judged for this condition (by any watch) is
   answered from memory, and a look waits until the window has stopped
   changing -- a half-drawn window is never looked at.
1. The window's own text (its controls, read once per frame for every watch
   of it), free.
2. Local OCR (``VisualEventDetector.detect_text``), free, once per frame of
   the window for every watch of it.
3. A LOOK by the Mind's vision model for looking (``local_vision_client``,
   role LOOK) -- never with the paid lane off, within the watch's own cap,
   its app's learned interval, and its fair share of the process's one look
   budget (a watch over its share is deferred, ``look_budget_deferred``, and
   the free rungs go on).

Before any rung reads a frame, the one screen gate (``frame_gate``, caller
``ghost_watch``: the policy's strict profile) refuses it -- a password field,
secure entry, a sensitive app, an unreadable window, a frame that changed
while it was checked -- and nothing of it is read.

Which rungs a condition climbs is evidence, never a word list
(``ghost_watch_ladder.route``): a quoted literal reads text; the planner's
hint (``observable_via``) may say text first or visual first; and what was
LEARNED for this app and condition (its canonical key: numbers, times and
paths made general, scrubbed) says ``text_settleable`` or
``visual_required`` once the evidence has built up. An unknown condition
tries the free rungs first -- so a watch still works with the paid lane off
-- and is looked at only on a settled change they could not settle.

The rungs complement each other: a watch that will ACT on what it sees needs
two independent signals to agree (OCR and a look, or two looks on different
frames); a watch that only tells needs one strong one.

A watched window that cannot be SEEN is not judged (window_presence: the
app's own answer and the window server's record, never pixels): minimised,
its app hidden, or on another Space, the watch PAUSES -- said once, no frame
read, no OCR, no look -- and resumes on the desktop's word that it is back
(desktop_watch: the watched app's windows minimised / restored / closed /
moved, the Space, the displays, the screens' sleep). Closed, or its app
quit: the watch ends CLOSED. A blank crop or a window not where it was only
prompts the question; with no evidence either way the watch goes on.

And it LEARNS (``Learned``, in JARVIS's data folder, 0600): per app, whether
OCR reads it; per app and condition, whether the free rungs or only a look
settled it; per app, the look interval it taught. Evidence, never a guess:
counts of what actually settled each watch, re-checked when stale.

Configuration: the policy's ``ghost_watch`` section
(``brain_selection_policy.yaml``); nothing is read from the environment.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import window_presence as _presence
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import window_presence as _presence  # type: ignore[no-redef]
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import hashlib
import json
import logging
import os
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SEEN = "seen"
STOPPED = "stopped"
LIMIT = "limit"
REFUSED = "refused"
FAILED = "failed"
#: The window (every one watched) was closed, or its app quit.
CLOSED = "closed"

#: What a running watch is doing (``RunningWatch.status``).
WATCHING = "watching"
PAUSED_MINIMIZED = "paused_minimized"
PAUSED_HIDDEN = "paused_hidden"
PAUSED_OFF_SPACE = "paused_off_space"

OCR = "ocr"
LOOK = "look"
MEMO = "memo"


@dataclass
class WatchOutcome:
    ended: str
    app: str
    condition: str
    summary: str
    evidence: List[str] = field(default_factory=list)   # what settled it: "ocr: ...", "look: ..."
    looks: int = 0
    ocr_reads: int = 0
    frames: int = 0
    cost_usd: Optional[float] = 0.0                      # None when a model's price is not known
    seconds: float = 0.0
    window_id: Optional[int] = None
    window: str = ""
    windows_watched: int = 1
    acted: Optional[str] = None
    pauses: int = 0                                      # times it waited for its window to be seeable again
    paused_s: float = 0.0
    ax_reads: int = 0                                    # rung 1: the window's own text, read
    gated: int = 0                                       # frames the screen gate refused (never read)
    deferred_looks: int = 0                              # looks the shared budget deferred (look_budget_deferred)
    route: str = ""                                      # which rungs the condition climbed, and why

    @property
    def ok(self) -> bool:
        return self.ended == SEEN


# ---------------------------------------------------------------------------
# Memory: windows already judged, and what each app taught
# ---------------------------------------------------------------------------

class _Memo:
    """Windows already judged for a condition, by every watch of the process:
    the same window, the same condition, the same answer -- no second look
    (bounded by the policy's ``memo_max``, oldest out)."""

    def __init__(self) -> None:
        self._seen: "OrderedDict[Tuple[str, str], Tuple[bool, str]]" = OrderedDict()

    @staticmethod
    def digest(pixels: Any) -> str:
        import numpy as np
        small = np.ascontiguousarray(pixels[::8, ::8])           # coarse: a cursor blink is not a new screen
        return hashlib.blake2b(small.tobytes(), digest_size=16).hexdigest()

    def get(self, key: Tuple[str, str]) -> Optional[Tuple[bool, str]]:
        hit = self._seen.get(key)
        if hit is not None:
            self._seen.move_to_end(key)
        return hit

    def put(self, key: Tuple[str, str], verdict: Tuple[bool, str], limit: int) -> None:
        self._seen[key] = verdict
        self._seen.move_to_end(key)
        while len(self._seen) > max(1, limit):
            self._seen.popitem(last=False)


#: Every watch's one memory of windows judged.
_JUDGED = _Memo()


def _state_path() -> Path:
    return _state_dirs().data_dir / "ghost_watch" / "learned.json"


class Learned:
    """What watching taught, persisted (atomic, 0600); unreadable -> nothing
    learned:

    * per app: how often OCR settled a watch, and how often it missed what a
      look then found (``ocr_reads_this_app``);
    * per app and condition (its :func:`ghost_watch_ladder.canonical_key`):
      how often the free rungs settled it and how often only a look did --
      :meth:`modality` says ``text_settleable`` / ``visual_required`` once
      one side has ``promote_after`` and more than the other, and only while
      fresh (``stale_after_s``: an app's interface changes);
    * per app: the look interval it taught (:class:`ghost_watch_ladder.LookBudget`).
    """

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or _state_path()
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        if "apps" not in data:                                  # the file as it was before conditions were kept
            data = {"apps": {k: v for k, v in data.items() if isinstance(v, dict)}}
        self._data: Dict[str, Any] = {"apps": dict(data.get("apps") or {}),
                                      "conditions": dict(data.get("conditions") or {}),
                                      "intervals": dict(data.get("intervals") or {})}

    @staticmethod
    def _key(app: str) -> str:
        return re.sub(r"\s+", " ", (app or "").strip().lower())

    def counts(self, app: str) -> Dict[str, int]:
        return dict(self._data["apps"].get(self._key(app), {}))

    def note(self, app: str, what: str) -> None:
        row = self._data["apps"].setdefault(self._key(app), {})
        row[what] = int(row.get(what, 0)) + 1

    def ocr_reads_this_app(self, app: str) -> bool:
        """Does OCR read this app well enough to settle a text condition
        alone? Until there is evidence either way: yes (it is free)."""
        c = self.counts(app)
        return c.get("ocr_settled", 0) >= c.get("ocr_missed", 0)

    def modality(self, app: str, condition_key: str, policy: Any, *, now: Optional[float] = None) -> Optional[str]:
        from backend.core import ghost_watch_ladder as ladder
        row = (self._data["conditions"].get(self._key(app)) or {}).get(condition_key)
        if not isinstance(row, dict):
            return None
        now = time.time() if now is None else now
        if now - float(row.get("at", 0.0)) > policy.stale_after_s:
            return None                                          # stale: checked again
        text, visual = int(row.get("text", 0)), int(row.get("visual", 0))
        if text >= policy.promote_after and text > visual:
            return ladder.TEXT_SETTLEABLE
        if visual >= policy.promote_after and visual > text:
            return ladder.VISUAL_REQUIRED
        return None

    def observe(self, app: str, condition_key: str, settled_by: str, *, now: Optional[float] = None) -> None:
        """*settled_by*: ``text`` (a free rung settled it) or ``visual`` (only a
        look did)."""
        rows = self._data["conditions"].setdefault(self._key(app), {})
        row = rows.setdefault(condition_key, {})
        row[settled_by] = int(row.get(settled_by, 0)) + 1
        row["at"] = time.time() if now is None else now

    def intervals(self) -> Dict[str, float]:
        return dict(self._data["intervals"])

    def keep_intervals(self, intervals: Dict[str, float]) -> None:
        self._data["intervals"].update(intervals)

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=1, sort_keys=True))
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)
        except OSError as exc:
            logger.debug("[GhostWatch] what was learned could not be kept: %s", exc)


# ---------------------------------------------------------------------------
# The rungs
# ---------------------------------------------------------------------------

async def _ocr(pixels: Any, target: str, detector: Any) -> Tuple[bool, float, str]:
    found = await detector.detect_text(pixels, target, fuzzy=True)
    return bool(found.detected), float(found.confidence or 0.0), str(found.text_found or "")


_LOOK_PROMPT = ('This is a window of {app}. Does it show this: "{condition}"? Answer ONLY with JSON '
                '{{"seen": true or false, "evidence": "<the words or element that shows it, or what shows instead>"}}.')


async def _look(picture: bytes, app: str, condition: str, client: Any) -> Tuple[Optional[bool], str, Any]:
    """A paid look (role LOOK). (seen, evidence, the answer) -- seen None when
    the answer could not be read."""
    from backend.vision.local_vision_client import LOOK as ROLE_LOOK

    answer = await client.describe(picture, _LOOK_PROMPT.format(app=app, condition=condition), max_tokens=120,
                                   role=ROLE_LOOK)
    if not answer.ok:
        return None, str(answer.error or "no answer"), answer
    text = answer.text
    start, end = text.find("{"), text.rfind("}") + 1
    try:
        data = json.loads(text[start:end]) if start >= 0 and end > start else {}
    except ValueError:
        data = {}
    seen = data.get("seen")
    if not isinstance(seen, bool):
        word = re.search(r"\b(yes|no|true|false)\b", text.lower())
        seen = None if word is None else word.group(1) in ("yes", "true")
    return seen, str(data.get("evidence") or text)[:200], answer


def _price(answer: Any) -> Optional[float]:
    """What a look cost, from its token usage and the model's catalogue price
    (the cached catalogue, ``dw_catalog_file``); None when the price is unknown."""
    usage = getattr(answer, "usage", None) or {}
    from backend.core import dw_catalog_file

    pin, pout = dw_catalog_file.model_prices(str(getattr(answer, "model", "") or ""))
    if pin is None or pout is None:
        return None
    return (int(usage.get("prompt_tokens") or 0) * pin + int(usage.get("completion_tokens") or 0) * pout) / 1e6


def _paid_looks_allowed() -> bool:
    try:
        from backend.core.paid_lanes import paid_lane_switched_on
        return bool(paid_lane_switched_on("doubleword"))
    except Exception:  # noqa: BLE001 -- unreadable: no spending
        return False


def _window_text(view: Any) -> str:
    """The window's own text (its controls' labels and values), never a secure field's."""
    from backend.vision.ghost_observation import _control_text
    return _control_text(view)


AX = "ax"


class _Judge:
    """One watch's judgement of a window's frames, up the cost ladder (see the
    module docstring): the shared memo, the window's own text, OCR, a paid
    look -- and the agreement an acting watch needs. True from :meth:`frame`
    when the condition is seen."""

    def __init__(self, app: str, condition: str, *, acts: bool, learned: "Learned", client: Any, detector: Any,
                 out: WatchOutcome, route: Any, policy: Any, watch_id: Any, app_key: str, condition_key: str) -> None:
        self.app, self.condition, self.acts = app, condition, acts
        self.learned, self.client, self.detector, self.out = learned, client, detector, out
        self.route, self.policy, self.watch_id = route, policy, watch_id
        self.app_key, self.condition_key = app_key, condition_key
        self.target = route.target
        self.signals: List[str] = []            # agreeing sightings of the same moment: "ocr: ..." / "look: ..."
        self.paid = _paid_looks_allowed()
        #: A look held back for the current frame (its memo key, free-rung result,
        #: settle check, picture to send), and when it may be taken.
        self._pending: Optional[Tuple[Any, Any, Optional[bool], Any]] = None
        self._retry_at = 0.0
        if not self.paid:
            logger.info("[GhostWatch] the paid lane is off: watching %s on the free rungs alone", app)

    def _agreed(self) -> bool:
        """Enough to act on: two kinds of signal, or two looks, or -- with no
        paid look possible -- a free rung on two different frames."""
        kinds = [s.split(":", 1)[0] for s in self.signals]
        if not self.acts:
            return bool(kinds)
        free = kinds.count(OCR) + kinds.count(AX)
        return len(set(kinds)) >= 2 or kinds.count(LOOK) >= 2 or (not self.paid and free >= 2)

    def _settled_by_text(self) -> bool:
        self.learned.note(self.app, "ocr_settled")
        self.learned.observe(self.app_key, self.condition_key, "text")
        return True

    async def frame(self, pixels: Any, *, frame: Dict[Any, Any], window_text: str,
                    settled: "Any", to_send: "Any") -> bool:
        """Judge one crop of the window. *frame*: the shared memo of this frame
        of this window (every watch of it reads OCR from it once).
        *window_text*: the window's own text. *settled*: awaitable factory --
        whether the window has stopped changing (asked only before a look).
        *to_send*: awaitable factory -- the window as a model may be shown it
        (``GhostEyes.to_send``); *pixels* never leave this Mac."""
        from backend.core import ghost_watch_ladder as ladder

        self._pending = None                     # a newer frame: any look owed to the last is void
        key = (_Memo.digest(pixels), self.condition_key)
        remembered = _JUDGED.get(key)
        if remembered is not None and remembered[0] is False:
            return False                         # this very window was judged: not shown
        free_hit: Optional[bool] = None
        if self.target is not None and not self.route.looks_first:
            # Rung 1: the window's own text.
            self.out.ax_reads += 1
            if self.target.lower() in (window_text or "").lower():
                self.signals.append(f"{AX}: {self.target[:80]!r}")
                free_hit = True
                if self._agreed():
                    return self._settled_by_text()
            # Rung 2: OCR -- once per frame of this window, for every watch of it.
            if not free_hit:
                cache = ("ocr", self.target)
                if cache not in frame:
                    self.out.ocr_reads += 1
                    frame[cache] = await _ocr(pixels, self.target, self.detector)
                hit, confidence, text = frame[cache]
                free_hit = hit and confidence >= self.policy.ocr_confidence
                if free_hit:
                    self.signals.append(f"{OCR}: {text[:80]!r} ({confidence:.2f})")
                    if self._agreed():
                        return self._settled_by_text()
        if free_hit is False and not self.route.may_look:
            # A text condition the free rungs read well: not shown -- no look bought to say so.
            self.signals.clear()
            _JUDGED.put(key, (False, "free rungs: not there"), self.policy.memo_max)
            return False
        return await self._look_step(key, free_hit, settled, to_send)

    async def _look_step(self, key: Any, free_hit: Optional[bool], settled: "Any", to_send: "Any") -> bool:
        """The paid rung for a frame the free rungs judged (*free_hit*): one
        look, if the route, the cap, the window's settling and the shared
        budget allow it."""
        from backend.core import ghost_watch_ladder as ladder

        self._pending = None
        # A watch that will ACT on a free rung's sighting buys one look to confirm it.
        may_look = self.route.may_look or (self.acts and bool(free_hit))
        if not (self.paid and may_look) or self.out.looks >= self.policy.looks_per_watch:
            return False                         # judged on a later frame (or the free rungs alone)
        if not await settled():
            return False                         # still changing: a half-drawn window is never looked at
        why_not = ladder.BUDGET.take(self.watch_id, self.policy)
        if why_not is not None:
            if why_not != "interval":
                self.out.deferred_looks += 1     # look_budget_deferred: the free rungs go on
            # The look is owed to THIS frame: if the window then stays as it
            # is, the watch comes back to it once a look is possible -- never
            # only on a newer frame (a result shown and left still was never
            # looked at until the watch's limit).
            self._pending = (key, free_hit, settled, to_send)
            self._retry_at = time.monotonic() + ladder.BUDGET.ready_in(self.watch_id, self.policy)
            return False
        picture = await self._shown(to_send)
        if picture is None:
            return False                         # what stays home is judged on the free rungs alone
        self.out.looks += 1
        seen, evidence, answer = await _look(picture, self.app, self.condition, self.client)
        cost = _price(answer)
        self.out.cost_usd = None if cost is None or self.out.cost_usd is None else self.out.cost_usd + cost
        if seen is None:
            return False                         # an answer that could not be read is no evidence
        ladder.BUDGET.learn(self.app_key, bool(seen), self.policy)
        return self._looked(key, free_hit, bool(seen), evidence)

    def _looked(self, key: Any, free_hit: Optional[bool], seen: bool, evidence: str) -> bool:
        """What one look said, kept and learned from; True once the condition is agreed to be met."""
        if not seen:
            self.signals.clear()                 # agreement is about the same moment
            _JUDGED.put(key, (False, f"look: {evidence}"), self.policy.memo_max)
            return False
        if free_hit is False:
            self.learned.note(self.app, "ocr_missed")                         # there, and OCR could not read it here
            self.learned.observe(self.app_key, self.condition_key, "visual")
        elif self.target is None or self.route.looks_first:
            self.learned.observe(self.app_key, self.condition_key, "visual")
        self.signals.append(f"{LOOK}: {evidence}")
        if self._agreed():
            if free_hit:
                self._settled_by_text()
            return True
        return False

    def retry_in(self) -> Optional[float]:
        """Seconds until a look held back for the current frame may be taken
        (0.0: now); None when no look is owed."""
        if self._pending is None:
            return None
        return max(0.0, self._retry_at - time.monotonic())

    async def retry(self) -> bool:
        """The look owed to the current frame, once it may be taken; the free
        rungs are not read again (one frame is one sighting). False when none
        is owed or it is not yet time."""
        due = self.retry_in()
        if due is None or due > 0.0:
            return False
        return await self._look_step(*self._pending)

    async def _shown(self, to_send: "Any") -> Optional[bytes]:
        """The window as the model may be shown it, or None (said)."""
        from backend.core.ghost_sight import SightUnavailable
        try:
            return await to_send()
        except SightUnavailable as exc:
            logger.info("[GhostWatch] no look at %s: %s", self.app, exc)
            return None


# ---------------------------------------------------------------------------
# Is the window there to be watched (window_presence), told by the desktop
# ---------------------------------------------------------------------------

@dataclass
class WatchStatus:
    """What a watch is doing now: WATCHING, or paused (and why)."""
    state: str = WATCHING
    why: str = ""
    since: float = field(default_factory=time.monotonic)


_PAUSE_OF = {_presence.MINIMIZED: PAUSED_MINIMIZED, _presence.HIDDEN: PAUSED_HIDDEN,
             _presence.OFF_SPACE: PAUSED_OFF_SPACE}
_PAUSE_SAID = {PAUSED_MINIMIZED: "{app}'s window was minimised", PAUSED_HIDDEN: "{app} was hidden",
               PAUSED_OFF_SPACE: "{app}'s window went to another Space"}


#: The desktop's word on the watched app (window_presence.DeskEvents: one
#: subscription shared with every other watcher of a window).
_Desk = _presence.DeskEvents


async def _rest(eyes: Any, desk: Any, stop_wait: asyncio.Event, deadline: float) -> None:
    """Paused: until the desktop changes, a stop or *deadline*. The lease on
    the display is kept: a watch that is waiting has not stopped reading."""
    eyes.rest()
    await _first(desk.changed.wait(), stop_wait.wait(), timeout=max(0.0, deadline - time.monotonic()))


async def _first(*waits: "asyncio.Future[Any]", timeout: Optional[float]) -> None:
    """Return when any of *waits* is done or *timeout* passes; the others are
    cancelled (the caller re-reads what it needs)."""
    tasks = [asyncio.ensure_future(w) for w in waits]
    try:
        await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# ---------------------------------------------------------------------------
# A watch
# ---------------------------------------------------------------------------

async def watch(app: str, condition: str, *, acts: bool = False, stop: Optional[asyncio.Event] = None,
                actuator: Any = None, client: Any = None, detector: Any = None,
                learned: Optional[Learned] = None, announce: bool = True,
                max_s: Optional[float] = None, all_windows: bool = False,
                act_goal: Optional[str] = None, hand_back_on_seen: bool = False,
                status: Optional[WatchStatus] = None, observable_via: str = "auto") -> WatchOutcome:
    """Watch *app*'s window(s) on JARVIS's display until one shows *condition*
    (SEEN), the user stops it (*stop* set: STOPPED), the time limit (LIMIT),
    or the window is closed or its app quits (CLOSED). While the window cannot
    be seen -- minimised, its app hidden, on another Space -- the watch
    PAUSES (*status* says so), reads no frame, and resumes on the desktop's
    word that it is back (window_presence; desktop_watch events). *acts* (or
    *act_goal*): what follows a sighting acts on it -- then two independent
    signals must agree. *observable_via*: the planner's hint of how the
    condition shows (``quoted_text`` / ``text_first`` / ``visual_first`` /
    ``auto``). NEVER raises (a stop of the caller does)."""
    from backend.core import ghost_geometry, ghost_mode, ghost_placement, ghost_sight, window_presence
    from backend.core import ghost_watch_ladder as ladder
    from backend.core.async_offload import call_off_loop
    from backend.core.frame_gate import FrameFacts, evaluate_frame_egress
    from backend.core.ghost_geometry import OutsideGhost, box_in_capture

    if act_goal:
        acts = True
    started = time.monotonic()
    out = WatchOutcome(REFUSED, app, condition, "")

    def ended(kind: str, summary: str) -> WatchOutcome:
        out.ended, out.summary, out.seconds = kind, summary, round(time.monotonic() - started, 2)
        logger.info("[GhostWatch] %s for %r: %s (%d looks, %d OCR reads, %d frames, %s)", app, condition, summary,
                    out.looks, out.ocr_reads, out.frames,
                    "cost unknown" if out.cost_usd is None else f"${out.cost_usd:.5f}")
        _remember(out)
        return out

    if not (app or "").strip() or not (condition or "").strip():
        return ended(REFUSED, "I need the app and what to watch for.")
    try:
        policy = ladder.settings()
    except ladder.WatchPolicyUnreadable as exc:
        return ended(FAILED, f"I can't watch {app}: how to watch is not in my policy ({exc}).")
    actuator = actuator or _actuator()
    if all_windows:
        placements = await ghost_placement.all_to_ghost(app, consent=ghost_placement.NAMED, actuator=actuator)
        ok_placements = [p for p in placements if p.ok]
        if not ok_placements:
            kind = REFUSED if any(p.ended == ghost_placement.REFUSED for p in placements) else FAILED
            reason = placements[0].summary if placements else f"{app} has no window I can find"
            return ended(kind, f"I couldn't put {app} on my display to watch it: {reason}.")
    else:
        placed = await ghost_placement.to_ghost(app, consent=ghost_placement.NAMED, actuator=actuator)
        if not placed.ok:
            return ended(REFUSED if placed.ended == ghost_placement.REFUSED else FAILED,
                         f"I couldn't put {app} on my display to watch it: {placed.summary}.")
        ok_placements = [placed]
    out.windows_watched = len(ok_placements)
    workspace = await ghost_mode.workspace_for(actuator, app, require=True)
    if not workspace.ghost and all_windows:
        geom = await ghost_geometry.current()
        if geom is not None and ok_placements[0].frame:
            workspace = ghost_mode.Workspace(True, pid=ok_placements[0].pid,
                                             frame=tuple(ok_placements[0].frame), geometry=geom)
    if not workspace.ghost:
        return ended(FAILED, f"{app} is not on my display: {workspace.why}.")
    learned = learned or Learned()
    pid0 = workspace.pid or ok_placements[0].pid
    bundle = (await call_off_loop(_bundle_of, pid0)) if pid0 else ""
    app_key = bundle or Learned._key(app)
    condition_key = ladder.canonical_key(condition)
    route = ladder.route(condition, hint=observable_via,
                         learned=learned.modality(app_key, condition_key, policy),
                         ocr_misses_here=not learned.ocr_reads_this_app(app), text_words=policy.text_words)
    out.route = route.why
    watch_id = object()
    ladder.BUDGET.remember(learned.intervals())
    ladder.BUDGET.join(watch_id, app_key)
    if client is None:
        from backend.vision.local_vision_client import get_local_vision_client
        client = get_local_vision_client()
    if detector is None:
        from backend.vision.visual_event_detector import create_detector
        detector = create_detector()
    tracked = [(p.window_id if p.window_id is not None else f"w{i}", p) for i, p in enumerate(ok_placements)]
    judges = {key: _Judge(app, condition, acts=acts, learned=learned, client=client, detector=detector, out=out,
                          route=route, policy=policy, watch_id=watch_id, app_key=app_key, condition_key=condition_key)
              for key, _p in tracked}
    deadline = started + (float(max_s) if max_s else policy.max_s)
    idle = policy.idle_s
    last_at: Optional[float] = None
    status = status if status is not None else WatchStatus()
    status.state, status.why, status.since = WATCHING, "", time.monotonic()
    known_boxes: Dict[Any, Any] = {key: p.frame or workspace.frame for key, p in tracked}
    blank_checked: Dict[Any, bool] = {}
    pids = [p.pid for _k, p in tracked if p.pid] or ([workspace.pid] if workspace.pid else [])

    async def shown_in(key: Any, p: Any) -> WatchOutcome:
        """The condition is showing in *p*'s window: said, acted on, handed back."""
        out.window_id = p.window_id
        out.evidence = list(judges[key].signals)
        await ghost_mode.say(f"{app} is showing {condition} now.")
        if act_goal:
            from backend.core import ghost_task
            acted = await ghost_task.act_on_ghost(app, act_goal, actuator=actuator)
            out.acted = acted.summary
        if hand_back_on_seen:
            await ghost_placement.hand_back(app, window_id=p.window_id, actuator=actuator)
        return ended(SEEN, f"{app} showed {condition}.")

    async def presence_of(key: Any, p: Any) -> Any:
        title = (getattr(workspace, "window", "") or "") if len(tracked) == 1 else ""
        return await window_presence.of(actuator, pid=p.pid or workspace.pid, app=app, window_id=p.window_id,
                                        title=title, frame=known_boxes.get(key))

    async def assess(missing: bool, captured: Optional[Tuple[int, int]]) -> Tuple[str, str]:
        """Whether the watch goes on: ("watch", ""), ("pause", state),
        ("closed", why) or ("left", why) -- from each window's presence.
        *missing*: asked because a window was not where it was."""
        verdicts = [(key, p, await presence_of(key, p)) for key, p in tracked]
        if all(v.state == window_presence.CLOSED for _k, _p, v in verdicts):
            return "closed", verdicts[0][2].why
        for key, _p, v in verdicts:
            if v.state == window_presence.PRESENT and v.frame:
                known_boxes[key] = v.frame
        on_ghost = False
        for key, _p, v in verdicts:
            if v.state == window_presence.PRESENT:
                box = v.frame or known_boxes.get(key)
                try:
                    if box and captured:
                        box_in_capture(eyes.geometry, tuple(box), *captured)
                    on_ghost = True
                except (OutsideGhost, TypeError):
                    continue
            elif v.state == window_presence.UNKNOWN and not missing:
                on_ghost = True                              # no evidence of an absence: go on watching
        if on_ghost:
            return "watch", ""
        paused = next((v for _k, _p, v in verdicts if v.state in window_presence.PAUSED), None)
        if paused is not None:
            return "pause", _PAUSE_OF[paused.state]
        return "left", ""

    if announce:
        count_note = f" ({len(ok_placements)} windows)" if len(ok_placements) > 1 else ""
        await ghost_mode.say(f"Watching {app}{count_note} on my display for {condition}.")
    stop_wait = stop if stop is not None else asyncio.Event()
    captured: Optional[Tuple[int, int]] = None
    try:
        async with _Desk(pids) as desk, ghost_sight.watching(workspace.geometry) as eyes:
            check, missing = False, False
            while True:
                if stop_wait.is_set():
                    return ended(STOPPED, f"Stopped watching {app}, as you asked.")
                if time.monotonic() > deadline:
                    return ended(LIMIT, f"I watched {app} for {_spoken_duration(time.monotonic() - started)} "
                                        f"and didn't see {condition}.")
                if check or desk.changed.is_set():
                    desk.changed.clear()
                    decision, why = await assess(missing, captured)
                    check, missing = False, False
                    if decision == "closed":
                        return ended(CLOSED, f"{app} {'quit' if 'quit' in why else 'closed the window'} -- "
                                             f"I stopped watching for {condition}.")
                    if decision == "left":
                        return ended(FAILED, f"{app}'s window left my display while I watched it.")
                    if decision == "pause":
                        if status.state != why:
                            if status.state == WATCHING:
                                out.pauses += 1
                            status.state, status.why, status.since = why, _PAUSE_SAID[why].format(app=app), \
                                time.monotonic()
                            await ghost_mode.say(f"{status.why}; I'll keep watching for {condition} when it's back.")
                        # Paused: no frame is read (there is nothing of the window
                        # to see) -- the next desktop event, a stop or the limit.
                        await _rest(eyes, desk, stop_wait, deadline)
                        check = True
                        continue
                    if status.state != WATCHING:
                        out.paused_s += time.monotonic() - status.since
                        status.state, status.why, status.since = WATCHING, "", time.monotonic()
                        await ghost_mode.say(f"{app} is back -- still watching for {condition}.")
                        last_at = time.time()                     # only what it shows from now on
                # A look owed to the frame on screen wakes the watch when it may
                # be taken, not only a newer frame or the idle bound.
                owed = [due for due in (judge.retry_in() for judge in judges.values()) if due is not None]
                wait_s = idle if last_at is not None else None
                if owed and wait_s is not None:
                    wait_s = min(wait_s, max(min(owed), 0.0))
                look = asyncio.ensure_future(eyes.look(after=last_at, budget_s=wait_s, encode=False))
                await _first(look, desk.changed.wait(), stop_wait.wait(), timeout=None)
                if not look.done() or look.cancelled():
                    continue                                     # the desktop changed (or a stop) first
                sight = look.result()
                captured = tuple(sight.captured)
                if last_at is not None and not sight.changed:
                    # Rung 0: nothing changed -- no work, except a look owed to this frame.
                    for key, p in tracked:
                        if await judges[key].retry():
                            return await shown_in(key, p)
                    continue
                last_at = sight.at
                out.frames += 1
                pid = workspace.pid or ok_placements[0].pid
                if len(tracked) == 1:
                    window = await actuator.request({"cmd": "ax_window", **({"pid": pid} if pid else {"app": app})})
                    found = {tracked[0][0]: window.get("frame") if window.get("ok") else None}
                else:
                    reply = await actuator.request({"cmd": "ax_window", **({"pid": pid} if pid else {"app": app}),
                                                    "all": True})
                    by_id = {w.get("window_id"): w.get("frame")
                             for w in (reply.get("windows") or ())
                             if isinstance(w, dict) and w.get("frame")}
                    found = {key: by_id.get(p.window_id) for key, p in tracked}
                live_boxes: Dict[Any, Any] = {}
                for key, p in tracked:
                    if found.get(key):
                        live_boxes[key] = found[key]
                        continue
                    # Accessibility did not find it where it was: asked why before
                    # its old place is read (minimised, closed, elsewhere -- or no
                    # word at all, when the old place is all there is).
                    verdict = await presence_of(key, p)
                    if verdict.state == window_presence.PRESENT:
                        live_boxes[key] = verdict.frame or known_boxes.get(key)
                    elif verdict.state == window_presence.UNKNOWN:
                        live_boxes[key] = known_boxes.get(key) or p.frame or workspace.frame
                    else:
                        check = True

                on_ghost_count = 0
                for key, p in tracked:
                    box = live_boxes.get(key)
                    if not box:
                        continue
                    try:
                        l, t, r, b = box_in_capture(eyes.geometry, tuple(box), *sight.captured)
                    except (OutsideGhost, TypeError):
                        continue
                    on_ghost_count += 1
                    known_boxes[key] = tuple(box)
                    crop = sight.pixels[t:b, l:r]
                    if window_presence.blank(crop):
                        # No picture where the window is: minimised, on another
                        # Space, closed -- or truly empty. Asked once a stretch;
                        # a blank crop is never sent to OCR or a look unasked.
                        if not blank_checked.get(key):
                            blank_checked[key] = True
                            verdict = await presence_of(key, p)
                            if verdict.state not in (window_presence.PRESENT, window_presence.UNKNOWN):
                                check = True
                                continue
                    else:
                        blank_checked[key] = False
                    # Once per frame of this window, for every watch of it: the
                    # window's controls, the screen gate, the window's own text.
                    mark = (int(sight.generation), int(sight.seq))
                    shared = ladder.MEMO.of((int(eyes.geometry.display_id), key, *mark), policy.memo_max)
                    if "gate" not in shared:
                        shared["gate"], shared["text"] = await _gate(actuator, p.pid or workspace.pid, p.window_id,
                                                                     bundle, mark, eyes, policy, call_off_loop,
                                                                     FrameFacts, evaluate_frame_egress, ladder.CALLER,
                                                                     frame=shared)
                    if not shared["gate"].allowed:
                        out.gated += 1
                        continue                                 # refused: nothing of this frame is read
                    if await judges[key].frame(crop, frame=shared, window_text=shared["text"],
                                               settled=lambda at=float(sight.at): eyes.settled(
                                                   at, quiet_s=policy.settle_quiet_s,
                                                   first_ask_s=policy.settle_first_ask_s),
                                               to_send=lambda at=tuple(box): eyes.to_send(at)):
                        return await shown_in(key, p)
                if on_ghost_count == 0 and not check:
                    check, missing = True, True                  # not where it was: asked why, not assumed gone
    except ghost_sight.SightUnavailable as exc:
        return ended(FAILED, f"I couldn't see my own display to watch {app}: {exc}.")
    finally:
        ladder.BUDGET.leave(watch_id)
        learned.keep_intervals(ladder.BUDGET.intervals())
        learned.save()


def _bundle_of(pid: int) -> str:
    from backend.ghost_hands.running_apps import bundle_of
    try:
        return bundle_of(int(pid))
    except Exception:  # noqa: BLE001 -- unknown: the gate refuses an app it cannot name
        return ""


def _secure_input() -> Any:
    from backend.core import secure_input
    return secure_input.read()


async def _gate(actuator: Any, pid: Optional[int], window_id: Any, bundle: str, mark: Tuple[int, int], eyes: Any,
                policy: Any, call_off_loop: Any, FrameFacts: Any, evaluate: Any, caller: str,
                frame: Optional[Dict[Any, Any]] = None) -> Tuple[Any, str]:
    """The screen gate's verdict on this frame of the watched window, and the
    window's own text: its controls read once (bounded), secure entry, its
    app, and the frame's mark before and after (TOCTOU). *frame*: the frame's
    shared memo (``ghost_watch_ladder.MEMO``), where the window's controls are
    read once for every reader of this frame -- the observation service reads
    the same window for the same frame (``ghost_observation``)."""
    if frame is not None and "ax_view" in frame:
        view = frame["ax_view"]
    else:
        request: Dict[str, Any] = {"cmd": "ax_view", "pid": int(pid)} if pid else {"cmd": "ax_view"}
        if isinstance(window_id, int):
            request["window_id"] = window_id
        try:
            view = await asyncio.wait_for(actuator.request(request), timeout=policy.ax_timeout_s)
        except Exception:  # noqa: BLE001 -- unreadable: the gate refuses (ax_failure_fail_closed)
            view = None
        if frame is not None:
            frame["ax_view"] = view
    secure = await call_off_loop(_secure_input)
    verdict = evaluate(caller, FrameFacts(ax_view=view, secure_input=secure, bundle_id=bundle or None,
                                          mark_before=mark, mark_after=eyes.mark()))
    return verdict, (_window_text(view) if verdict.allowed else "")


@dataclass
class RunningWatch:
    app: str
    condition: str
    task: "asyncio.Task"
    stop: asyncio.Event
    status: WatchStatus = field(default_factory=WatchStatus)


_RUNNING: Dict[str, RunningWatch] = {}


def start(app: str, condition: str, **options: Any) -> RunningWatch:
    """Watch in the background (one watch per app: a new one for the same
    app replaces it). The caller answers at once; the watch says what it
    sees."""
    key = Learned._key(app)
    previous = _RUNNING.get(key)
    if previous is not None and not previous.task.done():
        previous.stop.set()
    stop = asyncio.Event()
    status = WatchStatus()
    task = asyncio.ensure_future(watch(app, condition, stop=stop, status=status, **options))
    running = RunningWatch(app, condition, task, stop, status)
    _RUNNING[key] = running
    task.add_done_callback(lambda _t, k=key, r=running: _RUNNING.pop(k, None) if _RUNNING.get(k) is r else None)
    return running


#: How asking for a watch (:func:`begin`) ends: it is WATCHING, or REFUSED
#: (nothing to watch for), or FAILED (JARVIS's display could not be had, or
#: the watch's policy cannot be read). The one list callers name it by.
BEGUN = (WATCHING, REFUSED, FAILED)


@dataclass(frozen=True)
class Begun:
    """A watch asked for (:func:`begin`): how that ended (one of :data:`BEGUN`),
    the words the user is told, the time limit it runs under, and the watch
    itself when it began."""
    ended: str
    said: str
    max_s: Optional[float] = None
    watch: Optional[RunningWatch] = None

    @property
    def ok(self) -> bool:
        return self.ended == WATCHING


def _spoken_duration(seconds: float) -> str:
    """*seconds* as it is said: "45 seconds", "1 minute", "1 hour and 5 minutes"."""
    def unit(n: int, word: str) -> str:
        return f"{n} {word}" if n == 1 else f"{n} {word}s"

    total = max(0, int(float(seconds) + 0.5))        # halves up: 150 s is "3 minutes"
    if total < 60:
        return unit(total, "second")
    minutes = (total + 30) // 60
    hours, minutes = divmod(minutes, 60)
    if not hours:
        return unit(minutes, "minute")
    return unit(hours, "hour") + (f" and {unit(minutes, 'minute')}" if minutes else "")


def _time_limit(requested: Optional[float], ceiling: float) -> Tuple[float, bool]:
    """The limit a watch runs under: *requested* when it is a usable number of
    seconds within the policy's *ceiling* (``ghost_watch.max_s``: "a watch at
    most"), the ceiling otherwise. Also whether a request was held to it."""
    import math

    try:
        asked = float(requested) if requested is not None else None
    except (TypeError, ValueError):
        asked = None
    if asked is None or not math.isfinite(asked) or asked <= 0:
        return ceiling, False
    return (ceiling, True) if asked > ceiling else (asked, False)


async def begin(app: str, condition: str, *, all_windows: bool = False, max_s: Optional[float] = None,
                announce: bool = False) -> Begun:
    """Watch *app* for *condition* in the background -- the one way a watch is
    asked for (voice, and a planned step). When JARVIS's own display is not
    attached it is attached first, the one way (``phantom_hardware_manager.
    ensure_ghost_display``: single-flight, done only once macOS lists it and
    it is registered); the watch then places the app there, naming it being
    the consent (``ghost_placement.NAMED``). The user's own screens are never
    watched. *max_s* is held to the policy's limit for one watch (a longer
    one is said to be). Returns at once (:func:`start`); the watch says what
    it sees. NEVER raises."""
    from backend.core import ghost_geometry
    from backend.core import ghost_watch_ladder as ladder

    if not (app or "").strip() or not (condition or "").strip():
        return Begun(REFUSED, "I need the app and what to watch for.")
    try:
        ceiling = ladder.settings().max_s
    except ladder.WatchPolicyUnreadable as exc:
        return Begun(FAILED, f"I can't watch {app}: how to watch is not in my policy ({exc}).")
    limit, held = _time_limit(max_s, ceiling)
    try:
        if await ghost_geometry.current() is None:
            from backend.system.phantom_hardware_manager import ensure_ghost_display
            try:
                ready, why = await ensure_ghost_display()
            except Exception as exc:  # noqa: BLE001 -- said, never raised at the user
                ready, why = False, f"{type(exc).__name__}: {exc}"
            if not ready or await ghost_geometry.current() is None:
                logger.warning("[GhostWatch] JARVIS's display could not be attached to watch %s: %s", app, why)
                return Begun(FAILED, f"I can't watch {app} right now: my own display isn't there and I "
                                     f"couldn't bring it up ({why or 'it did not register'}).", limit)
        running = start(app, condition, all_windows=bool(all_windows), announce=announce, max_s=limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[GhostWatch] watch of %s not begun", app, exc_info=True)
        return Begun(FAILED, f"I couldn't start watching {app}: {type(exc).__name__}.", limit)
    scope = f"all {app} windows" if all_windows else app
    cap = f" I'll watch for at most {_spoken_duration(limit)}, my limit for one watch." if held else ""
    return Begun(WATCHING, f"Watching {scope} on my display for {condition}.{cap} I'll tell you when I see it.",
                 limit, running)


def stop_watching(app: Optional[str] = None) -> List[str]:
    """Stop the watch of *app* (every watch when None): the apps stopped."""
    stopped = []
    for key, running in list(_RUNNING.items()):
        if app is None or key == Learned._key(app):
            running.stop.set()
            stopped.append(running.app)
    return stopped


def running() -> List[RunningWatch]:
    return [r for r in _RUNNING.values() if not r.task.done()]


def _remember(out: WatchOutcome) -> None:
    """What was watched and how it ended, into local memory (the store the
    brains recall from): JARVIS learns what the user watches, and for what."""
    try:
        from backend.core.voice_memory import get_voice_memory
        get_voice_memory().record_turn(
            f"watch {out.app} for {out.condition}", out.summary,
            [{"capability": "ghost_watch", "app": out.app, "condition": out.condition, "ended": out.ended,
              "seconds": out.seconds, "looks": out.looks}])
    except Exception as exc:  # noqa: BLE001
        logger.debug("[GhostWatch] not remembered: %s", exc)


def _actuator() -> Any:
    from backend.ghost_hands.silent_actuator import SilentActuator
    return SilentActuator.get_instance()


__all__ = ["CLOSED", "FAILED", "LIMIT", "Learned", "PAUSED_HIDDEN", "PAUSED_MINIMIZED", "PAUSED_OFF_SPACE", "REFUSED",
           "RunningWatch", "SEEN", "STOPPED", "WATCHING", "WatchOutcome", "WatchStatus", "running", "start",
           "stop_watching", "watch"]
