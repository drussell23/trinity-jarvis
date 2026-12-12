"""
ghost_watch_ladder - what every watch of JARVIS's display shares: the policy, the modality it learned, one look budget, one memo.

Ferrari PR2-7 (the operator's design of 2026-11-27). ``ghost_watch`` climbs a
cost ladder for each watch -- 0: a settled change of the window; 1: the
window's own text (Accessibility); 2: local OCR; 3: a look by the Mind's
vision model. This module is what the watches share, so N watches of one
display cost what one does:

* :func:`settings` -- the policy's ``ghost_watch`` section, read whole
  (``policy_file``); nothing from the environment.
* :func:`canonical_key` -- a condition as it is remembered: lower case, its
  volatile literals made general ("build 482 passed" -> "build <num> passed")
  and scrubbed by the redactor, so what was learned carries over between
  runs and never keeps a secret.
* :func:`route` -- which rungs a condition climbs, from evidence, never a
  word list: a quoted literal, the planner's hint (``observable_via``), and
  what was LEARNED for this app and condition (``text_settleable`` /
  ``visual_required``, each kept only while fresh).
* :class:`LookBudget` -- one budget of paid looks for the whole process (a
  sliding window), each running watch's fair share of it, and the look
  interval each app taught (twice as long after a look that saw nothing,
  back to the policy's first after one that saw it). A watch over its share
  is deferred -- the free rungs go on -- and that is counted
  (``look_budget_deferred``).
* :class:`FrameMemo` -- per frame of a window, keyed
  ``(display_id, window_id, stream_generation, content_seq)``: the window's
  controls, the screen gate's verdict and each OCR read, computed once for
  every watch of that window (a restarted stream is a new generation, never
  a stale read).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, Hashable, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

#: Who a watch is to the screen gate (backend.core.frame_gate): the policy names its checks.
CALLER = "ghost_watch"

#: The planner's hint of how a condition shows (a watch request may carry it).
QUOTED_TEXT = "quoted_text"
TEXT_FIRST = "text_first"
VISUAL_FIRST = "visual_first"
AUTO = "auto"
HINTS = (QUOTED_TEXT, TEXT_FIRST, VISUAL_FIRST, AUTO)

#: What was learned of a condition in an app.
TEXT_SETTLEABLE = "text_settleable"
VISUAL_REQUIRED = "visual_required"


@dataclass(frozen=True)
class Settings:
    max_s: float
    idle_s: float
    text_words: int
    ocr_confidence: float
    memo_max: int
    settle_quiet_s: float
    settle_first_ask_s: float
    ax_timeout_s: float
    looks_per_watch: int
    look_interval_s: float
    look_interval_max_s: float
    budget_window_s: float
    budget_looks: int
    promote_after: int
    stale_after_s: float


class WatchPolicyUnreadable(ValueError):
    """The policy does not say how to watch (said why)."""


def _number(section: Mapping[str, Any], key: str, *, zero_ok: bool = False, at_most: Optional[float] = None) -> float:
    value = section.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WatchPolicyUnreadable(f"ghost_watch.{key} is not a number")
    if value < 0 or (value == 0 and not zero_ok) or (at_most is not None and value > at_most):
        raise WatchPolicyUnreadable(f"ghost_watch.{key} is out of range")
    return float(value)


def settings() -> Settings:
    """The policy's ``ghost_watch``, checked whole. Raises
    :class:`WatchPolicyUnreadable` on anything missing or malformed."""
    from backend.core import policy_file

    declared = policy_file.section("ghost_watch")
    if not isinstance(declared, Mapping) or not declared:
        raise WatchPolicyUnreadable("ghost_watch is not in the policy")
    looks, learning = declared.get("looks"), declared.get("learning")
    if not isinstance(looks, Mapping) or not isinstance(learning, Mapping):
        raise WatchPolicyUnreadable("ghost_watch.looks or ghost_watch.learning is not in the policy")
    found = Settings(
        max_s=_number(declared, "max_s"), idle_s=_number(declared, "idle_s"),
        text_words=int(_number(declared, "text_words")),
        ocr_confidence=_number(declared, "ocr_confidence", at_most=1.0),
        memo_max=int(_number(declared, "memo_max")),
        settle_quiet_s=_number(declared, "settle_quiet_s"), settle_first_ask_s=_number(declared, "settle_first_ask_s"),
        ax_timeout_s=_number(declared, "ax_timeout_s"),
        looks_per_watch=int(_number(looks, "per_watch", zero_ok=True)),
        look_interval_s=_number(looks, "interval_s"),
        look_interval_max_s=_number(looks, "interval_max_s"),
        budget_window_s=_number(looks, "window_s"), budget_looks=int(_number(looks, "in_window", zero_ok=True)),
        promote_after=int(_number(learning, "promote_after")), stale_after_s=_number(learning, "stale_after_s"))
    if found.look_interval_max_s < found.look_interval_s:
        raise WatchPolicyUnreadable("ghost_watch.looks.interval_max_s is below interval_s")
    return found


# ------------------------------------------------------------------ the condition, as remembered
_QUOTED = re.compile(r"[\"'“‘]([^\"'”’]{2,})[\"'”’]")
_VOLATILE = (
    (re.compile(r"(?:~|\.{1,2})?/[^\s\"']+|[A-Za-z]:\\[^\s\"']+"), "<path>"),
    (re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?", re.I), "<time>"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?\b"), "<date>"),
    (re.compile(r"\b\d+(?:[.,]\d+)*\b"), "<num>"),
)


def quoted(condition: str) -> Optional[str]:
    """The literal a condition quotes ("watch for 'build passed'"), or None."""
    found = _QUOTED.search(condition or "")
    return found.group(1).strip() if found else None


def canonical_key(condition: str) -> str:
    """*condition* as what was learned is kept under: lower case, single
    spaces, paths / times / dates / numbers made general, and scrubbed by the
    redactor (spoken tier too). Never raises."""
    text = re.sub(r"\s+", " ", (condition or "").strip().lower())
    for pattern, general in _VOLATILE:
        text = pattern.sub(general, text)
    try:
        from backend.core.redaction.egress_redactor import redact_text
        text, _report = redact_text(text, spoken=True)
    except Exception:  # noqa: BLE001 -- a key that cannot be scrubbed is not kept as it was
        return "<unreadable>"
    return text


@dataclass(frozen=True)
class Route:
    """Which rungs a condition climbs: its text to read (None: nothing to
    read), whether a look may follow, and why."""
    target: Optional[str]
    may_look: bool
    looks_first: bool
    why: str


def route(condition: str, *, hint: str, learned: Optional[str], ocr_misses_here: bool,
          text_words: int) -> Route:
    """The rungs for *condition*: from a quoted literal, the planner's *hint*,
    what was *learned* for it in this app (``text_settleable`` /
    ``visual_required``, or None), whether OCR is known to miss in this app,
    and the policy's ``text_words`` (how short a condition is still read as
    text). Evidence first; no word list."""
    literal = quoted(condition)
    words = (condition or "").strip()
    readable = literal or (words if words and len(words.split()) <= text_words else None)
    if hint not in HINTS:
        hint = AUTO
    if learned == VISUAL_REQUIRED or hint == VISUAL_FIRST:
        return Route(None, True, True, "visual: learned" if learned == VISUAL_REQUIRED else "visual: the planner said so")
    if learned == TEXT_SETTLEABLE or hint == QUOTED_TEXT or literal is not None:
        target = literal or words
        # Free rungs only -- unless this app is known to hide its text from OCR.
        return Route(target, ocr_misses_here, False,
                     "text: learned" if learned == TEXT_SETTLEABLE else "text: quoted")
    if hint == TEXT_FIRST:
        return Route(words, True, False, "text first: the planner said so")
    # Unknown: the free rungs first (they work with the paid lane off too),
    # then a look on a settled change they could not settle.
    return Route(readable, True, False, "auto")


# ------------------------------------------------------------------ one budget of looks
class LookBudget:
    """Paid looks for the whole process: at most ``budget_looks`` in any
    ``budget_window_s``, each running watch its fair share of them, each app
    its learned interval. Not thread-safe: the event loop's."""

    def __init__(self) -> None:
        self._taken: Deque[Tuple[float, Hashable]] = deque()
        self._watches: Dict[Hashable, str] = {}
        self._intervals: Dict[str, float] = {}
        self._last: Dict[Hashable, float] = {}
        self.deferred = 0

    def join(self, watch: Hashable, app_key: str) -> None:
        self._watches[watch] = app_key

    def leave(self, watch: Hashable) -> None:
        self._watches.pop(watch, None)
        self._last.pop(watch, None)

    def interval_of(self, app_key: str, policy: Settings) -> float:
        return self._intervals.get(app_key, policy.look_interval_s)

    def learn(self, app_key: str, saw: bool, policy: Settings) -> float:
        """A look of *app_key* saw the condition (*saw*) or not: its interval
        back to the first, or twice as long (at most the policy's)."""
        if saw:
            value = policy.look_interval_s
        else:
            value = min(policy.look_interval_max_s, max(policy.look_interval_s, self.interval_of(app_key, policy) * 2))
        self._intervals[app_key] = value
        return value

    def remember(self, intervals: Mapping[str, float]) -> None:
        for key, value in intervals.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                self._intervals.setdefault(key, float(value))

    def intervals(self) -> Dict[str, float]:
        return dict(self._intervals)

    def take(self, watch: Hashable, policy: Settings, *, now: Optional[float] = None) -> Optional[str]:
        """A look for *watch* now, or why not (``None``: taken). Why-nots:
        ``interval`` (its app's learned interval has not passed), ``share``
        (it has had its fair share of the window), ``budget`` (the process
        has spent the window's looks). Only the last two are deferrals."""
        now = time.monotonic() if now is None else now
        while self._taken and now - self._taken[0][0] > policy.budget_window_s:
            self._taken.popleft()
        app_key = self._watches.get(watch, "")
        if now - self._last.get(watch, float("-inf")) < self.interval_of(app_key, policy):
            return "interval"
        if len(self._taken) >= policy.budget_looks:
            self.deferred += 1
            logger.info("[GhostWatch] look_budget_deferred: the process spent its %d looks", policy.budget_looks)
            return "budget"
        share = max(1, -(-policy.budget_looks // max(1, len(self._watches))))     # ceil
        if sum(1 for _, w in self._taken if w == watch) >= share:
            self.deferred += 1
            logger.info("[GhostWatch] look_budget_deferred: a watch had its share (%d) of the window", share)
            return "share"
        self._taken.append((now, watch))
        self._last[watch] = now
        return None

    def ready_in(self, watch: Hashable, policy: Settings, *, now: Optional[float] = None) -> float:
        """How long until :meth:`take` could give *watch* a look (0.0: now;
        ``inf``: never, a budget of no looks): the longest of what holds it --
        its app's interval, the process's window, its share of the window.
        Read only. A look held back is owed to the frame it was for: the watch
        comes back to that frame when this has passed, not only on a new one."""
        now = time.monotonic() if now is None else now
        taken = [(at, w) for at, w in self._taken if now - at <= policy.budget_window_s]
        if policy.budget_looks <= 0:
            return float("inf")
        waits = [self._last.get(watch, float("-inf")) + self.interval_of(self._watches.get(watch, ""), policy) - now]
        if len(taken) >= policy.budget_looks:
            waits.append(taken[0][0] + policy.budget_window_s - now)
        share = max(1, -(-policy.budget_looks // max(1, len(self._watches))))
        mine = [at for at, w in taken if w == watch]
        if len(mine) >= share:
            waits.append(mine[0] + policy.budget_window_s - now)
        return max(0.0, *waits)


# ------------------------------------------------------------------ one memo of frames
FrameKey = Tuple[int, Hashable, int, int]


class FrameMemo:
    """What one frame of one window showed, computed once for every watch of
    it: its controls, the gate's verdict, each OCR read. Keyed
    ``(display_id, window_id, stream_generation, content_seq)``; bounded,
    oldest out."""

    def __init__(self) -> None:
        self._frames: "OrderedDict[FrameKey, Dict[Hashable, Any]]" = OrderedDict()

    def of(self, key: FrameKey, limit: int) -> Dict[Hashable, Any]:
        found = self._frames.get(key)
        if found is None:
            found = self._frames[key] = {}
            while len(self._frames) > max(1, limit):
                self._frames.popitem(last=False)
        else:
            self._frames.move_to_end(key)
        return found

    def __len__(self) -> int:
        return len(self._frames)


#: The process's one budget and one memo (every watch shares them).
BUDGET = LookBudget()
MEMO = FrameMemo()


def reset_for_tests() -> None:
    global BUDGET, MEMO
    BUDGET, MEMO = LookBudget(), FrameMemo()


__all__ = ["AUTO", "BUDGET", "CALLER", "FrameMemo", "HINTS", "LookBudget", "MEMO", "QUOTED_TEXT", "Route", "Settings",
           "TEXT_FIRST", "TEXT_SETTLEABLE", "VISUAL_FIRST", "VISUAL_REQUIRED", "WatchPolicyUnreadable", "canonical_key",
           "quoted", "reset_for_tests", "route", "settings"]
