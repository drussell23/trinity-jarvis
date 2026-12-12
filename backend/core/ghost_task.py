"""
ghost_task - working on JARVIS's display in conversation: consent, progress, plan replay, wait, and hand-back.

The Ghost Workspace (docs/architecture/GHOST_WORKSPACE.md), Part 4: how a
task runs out of the user's sight on JARVIS's virtual display ("JARVIS GHOST")
and comes back when it is done:

* **Consent in conversation** (decision 1): a window on the user's screen
  moves only with consent. ``NAMED`` only when the user's OWN command
  explicitly directs taking or backgrounding that window -- judged by the
  plan auditor (``intent_audit.window_directive``: the brain judges meaning,
  code checks its quote is the user's words and names the app), never by a
  pattern on words and never by the planner. Otherwise a per-step consent
  record goes UNASKED -> AWAITING (the question asked) -> GRANTED | DENIED,
  set ONLY by the user's next words judged a grounded yes / no
  (``intent_audit.consent_reply``, via :func:`record_replies`). "Wait, hold
  on" judged a grounded HOLD moves it to WAIT_HOLD: still open, its window
  begun again from then -- a hold is never a no, and never runs out into
  one sooner than the question itself would. A resumed step proceeds only on
  GRANTED, and consumes it; awaiting, holding, denied, expired or absent
  fails closed.
* **Terminal progress & spoken milestones**: ``console_view.narrate`` shows
  progress in the terminal; ``ghost_mode.say`` speaks start, completion
  ("Done in ... Want to see it?"), and hand-back.
* **Hand-back**: ``show_me`` returns the window via
  ``ghost_placement.hand_back`` (resized in proportion between visible
  frames, then focused) and tells the user what was finished from local
  memory (never by calling a vision model).
* **Cost rules**:
  - The note about active leases travels in per-turn user notes, never in the
    cached system front (``lease_notes``).
  - A repeated identical request replays the plan that worked via
    ``StepPlanCache``, with no planning/brain call.
  - "What did you finish?" and "show me" read local memory (``voice_memory``)
    and the lease record (``ghost_persistence_manager``), never a vision model.
  - "Wait until it's done" waits on evidence from ``ghost_sight``'s motion
    detector and ``desktop_watch`` Accessibility events via ``adaptive_poll``,
    making zero model calls while waiting.

Configuration:
  JARVIS_GHOST_WAIT_QUIET_S   how long the ghost display stays quiet to count as settled (2.0)
  JARVIS_GHOST_WAIT_MAX_S     how long wait_until_done waits at most (300.0)
  JARVIS_CONVERSATION_IDLE_S  how long a consent question stays open (the conversation's own window, 600)

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DONE = "done"
SHOWN = "shown"
TOLD = "told"
NEEDS_CONSENT = "needs_consent"
DECLINED = "declined"
REFUSED = "refused"
FAILED = "failed"
STOPPED = "stopped"
LIMIT = "limit"


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


@dataclass
class TaskOutcome:
    ended: str
    app: str
    goal: str = ""
    summary: str = ""
    steps: List[str] = field(default_factory=list)
    window_id: Optional[int] = None
    frame: Optional[List[int]] = None
    question: str = ""
    plan_cached: bool = False
    elapsed_s: float = 0.0
    #: The hands' own outcome (its replay record), when the hands did it.
    hands: Any = field(default=None, repr=False, compare=False)

    @property
    def ok(self) -> bool:
        return self.ended in (DONE, SHOWN, TOLD)

    def as_result(self) -> Dict[str, Any]:
        """What the task orchestrator reads."""
        result: Dict[str, Any] = {
            "success": self.ok,
            "result": self.summary,
            "app": self.app,
            "ended": self.ended,
            "steps_taken": len(self.steps),
            "steps": list(self.steps),
            "plan_cached": self.plan_cached,
        }
        if self.ended == NEEDS_CONSENT:
            result["needs_consent"] = True
            result["question"] = self.question
        if not self.ok:
            result["error"] = self.summary
        return result


# ---------------------------------------------------------------------------
# Consent in conversation
# ---------------------------------------------------------------------------

# The lifecycle of one step's consent to move a window (decision 1).
UNASKED, AWAITING, GRANTED, DENIED = "unasked", "awaiting_user_reply", "granted", "denied"
#: The user asked JARVIS to wait ("hold on"): open, its window begun again.
WAIT_HOLD = "wait_hold"
#: A question still waiting for the user's answer.
OPEN = (AWAITING, WAIT_HOLD)
#: A question nobody answered within the conversation's window: closed, never granted.
EXPIRED = "expired"


@dataclass
class ConsentRecord:
    step: str                       # the step it belongs to (the task step's id; "direct" outside a plan)
    app: str
    question: str
    state: str = UNASKED
    asked_at: float = field(default_factory=time.monotonic)
    reply: str = ""                 # the user's words that answered (or held it), when they did
    held_at: Optional[float] = None  # when the user last asked JARVIS to wait
    #: The paused work that waits on this answer (a ``voice_deep_brain.DeepTask``).
    #: Kept with the question, not with the conversation's "paused" slot: a turn
    #: about something else in between takes that slot, and the user's later
    #: "yes, move it" must still answer THIS question (2026-11-17 08:22: it had
    #: nothing left to answer, was planned anew, and the window was moved with
    #: raw yabai, outside the Ghost Workspace).
    task: Any = None
    #: How long it stays open, from when it was asked (or last held); None:
    #: the conversation's own window. A confirm-back of a doubtful hearing
    #: (``hearing_confirm``) is short: what it asks about is this moment's.
    lifetime_s: Optional[float] = None
    #: Who was asked (the voice gate's standing of the request): a yes
    #: grants only when the voice that answers stands the same. "" here.
    owner: str = ""
    #: Ends on anything that is not an answer to it: a turn about something
    #: else closes it (a window move's question waits through other turns).
    lapses_on_other: bool = False
    #: The user's whole reply that answered it (``reply`` is the grounded quote in it).
    said: str = ""
    #: DENIED only: what the user said they meant instead (``intent_audit.Reply.instead``).
    instead: str = ""
    #: What exactly a yes grants (``hearing_confirm``): step id -> the content
    #: (``hearing_confirm.digest``) a yes grants that step -- one question may
    #: be about several steps of a plan. A step whose content changed since
    #: is not granted. Empty for a window move.
    members: Dict[str, str] = field(default_factory=dict)
    #: Told once, with the record, when it settles: GRANTED, DENIED or
    #: EXPIRED (``hearing_confirm``: how the hearing it asked about turned out).
    on_settled: Any = None
    told: bool = False


_CONSENTS: Dict[str, ConsentRecord] = {}


@dataclass
class _Finished:
    app: str
    window_id: Optional[int]
    summary: str
    goal: str
    at: float = field(default_factory=time.time)


_LAST_FINISHED: Optional[_Finished] = None


def _consent_key(step: Optional[str], app: str) -> str:
    """One consent per step and app, however the app's name was heard
    ("text edit" and "TextEdit" are one app: ``action_contract.name_key``)."""
    from backend.core.action_contract import name_key
    return f"{step or 'direct'}::{name_key(app)}"


def _settle(record: ConsentRecord, state: str) -> None:
    """*record* is now *state*; a settled one (granted, denied, expired) tells
    its ``on_settled``, once. NEVER raises."""
    record.state = state
    if state in (GRANTED, DENIED, EXPIRED) and record.on_settled is not None and not record.told:
        record.told = True
        try:
            record.on_settled(record)
        except Exception:  # noqa: BLE001 -- what listens never changes the answer
            logger.debug("[GhostTask] a settled consent's listener failed", exc_info=True)


def _expired(record: ConsentRecord) -> bool:
    """Open longer than the conversation's own window, counted from when it
    was asked -- or, held, from the user's last "hold on"."""
    from backend.core.command_identity import conversation_window_s

    since = max(record.asked_at, record.held_at or record.asked_at)
    lifetime = record.lifetime_s if record.lifetime_s is not None else conversation_window_s()
    return time.monotonic() - since > lifetime


def awaiting() -> List[ConsentRecord]:
    """The consent questions waiting for the user's answer -- asked or held
    (expired ones dropped)."""
    for key, record in list(_CONSENTS.items()):
        if record.state in OPEN and _expired(record):
            del _CONSENTS[key]
            _settle(record, EXPIRED)
    return [r for r in _CONSENTS.values() if r.state in OPEN]


def attach_task(task: Any) -> int:
    """*task* has paused on the open questions not yet bound to a task: they
    keep it until answered or expired. How many it was attached to."""
    count = 0
    for record in awaiting():
        if record.task is None:
            record.task = task
            count += 1
    return count


def waiting_task() -> Any:
    """The work waiting on the newest open question that has one, or None."""
    bound = [r for r in awaiting() if r.task is not None]
    return max(bound, key=lambda r: r.asked_at).task if bound else None


async def record_replies(reply: str, *, brain: Any = None) -> List[ConsentRecord]:
    """The user's *reply* (their words this turn) answers every open
    question it can: a grounded yes -> GRANTED, a grounded no -> DENIED, a
    grounded hold -> WAIT_HOLD (its window begun again); anything else
    leaves it as it was (nothing is granted on doubt). The records the reply
    changed."""
    from backend.core import intent_audit

    changed = []
    for record in awaiting():
        verdict = await intent_audit.consent_reply(record.question, reply, brain=brain)
        record.said = reply
        if verdict.answer in (intent_audit.YES, intent_audit.NO):
            record.reply, record.instead = verdict.quote, verdict.instead
            _settle(record, GRANTED if verdict.answer == intent_audit.YES else DENIED)
            changed.append(record)
            continue
        elif verdict.answer == intent_audit.HOLD:
            record.state, record.held_at = WAIT_HOLD, time.monotonic()
        else:
            if record.lapses_on_other:
                # Not an answer: the turn is about something else, and what
                # was asked is no longer this moment's -- it ends unanswered
                # (never a yes), and the turn goes to the brains.
                for key in [k for k, r in _CONSENTS.items() if r is record]:
                    del _CONSENTS[key]
                _settle(record, EXPIRED)
            continue
        record.reply = verdict.quote
        changed.append(record)
    return changed


def ask(key: str, record: ConsentRecord) -> ConsentRecord:
    """*record* is the open question under *key* (asked now), replacing any
    earlier one there. NEVER raises."""
    record.state, record.asked_at, record.held_at = AWAITING, time.monotonic(), None
    _CONSENTS[key] = record
    return record


def answer_at(key: str) -> Optional[ConsentRecord]:
    """The record under *key*, as it stands now: an expired one is removed
    and returned EXPIRED; a granted or denied one is removed (an answer is
    used once). None when nothing was asked there."""
    record = _CONSENTS.get(key)
    if record is None:
        return None
    if record.state in OPEN and _expired(record):
        del _CONSENTS[key]
        _settle(record, EXPIRED)
    elif record.state in (GRANTED, DENIED):
        del _CONSENTS[key]
    return record


async def _consent(app: str, step: Optional[str], words: Optional[str],
                   brain: Any = None) -> Tuple[Optional[str], Optional[ConsentRecord]]:
    """The consent this step has to move *app*'s window: from its record
    (GRANTED -> ASKED, consumed; DENIED -> refused, consumed; awaiting or
    expired -> fail closed), else NAMED when the user's own command directs
    it (judged), else None (ask). ``(consent, the record it came from)``."""
    from backend.core import ghost_placement, intent_audit

    key = _consent_key(step, app)
    record = _CONSENTS.get(key)
    if record is not None:
        if _expired(record):
            del _CONSENTS[key]
            _settle(record, EXPIRED)
            return None, record
        if record.state == GRANTED:
            del _CONSENTS[key]                           # used once: the next move asks again
            return ghost_placement.ASKED, record
        if record.state == DENIED:
            del _CONSENTS[key]
        return None, record                              # denied / still awaiting: no consent
    directive = await intent_audit.window_directive(app, words, brain=brain)
    return (ghost_placement.NAMED if directive.directs else None), None


# ---------------------------------------------------------------------------
# Acting on JARVIS's display (hands first, sight fallback)
# ---------------------------------------------------------------------------

async def act_on_ghost(
    app: str,
    goal: str,
    *,
    actuator: Any = None,
    gate: Any = None,
    brain: Any = None,
    sight_agent: Any = None,
    replay: Optional[Dict[str, Any]] = None,
    own: Any = None,
) -> TaskOutcome:
    """Carry out *goal* in *app* on JARVIS's own display: Accessibility hands
    first (``app_hands.operate(..., on_ghost=True)``; *replay*: the way that
    worked before, rebound by description; *own*: the task's own windows,
    the only ones the hands work in), falling back to sight on JARVIS's
    display only when the app has no readable controls -- through the sight
    agent's LEASED entry (``_interact_with_app``: one actor on the screen at
    a time)."""
    from backend.core import app_hands

    started = time.monotonic()
    hands = await app_hands.operate(app, goal, actuator=actuator, gate=gate, brain=brain, on_ghost=True,
                                    replay=replay, own=own)
    if hands.ended not in (app_hands.NO_CONTROLS, app_hands.NEEDS_SIGHT):
        out = TaskOutcome(hands.ended, app, goal, hands.summary, list(hands.steps), elapsed_s=hands.elapsed_s)
        out.hands = hands
        return out

    # Hands saw no readable controls: sight on JARVIS's display (only when a vision lane exists)
    if not _vision_fallback_available():
        return TaskOutcome(
            REFUSED, app, goal,
            f"{app} has no readable controls and no vision lane is enabled right now.",
            list(hands.steps), elapsed_s=round(time.monotonic() - started, 3),
        )

    if sight_agent is None:
        from backend.neural_mesh.agents.native_app_control_agent import NativeAppControlAgent
        sight_agent = NativeAppControlAgent()
    res = await sight_agent._interact_with_app({"app_name": app, "goal": goal})
    ok = bool(res.get("success"))
    summary = str(res.get("final_message") or res.get("error") or ("Done by sight." if ok else "Sight failed."))
    steps = list(hands.steps) + [str(a.get("message") or a.get("action_type") or "") for a in res.get("actions") or ()]
    return TaskOutcome(DONE if ok else FAILED, app, goal, summary, steps,
                       elapsed_s=round(time.monotonic() - started, 3))


def _vision_fallback_available() -> bool:
    """Can sight work now? A vision client that can be asked (a declared Mind
    or a named model) AND its paid lane switched on (vision is DoubleWord,
    through the Mind). Unknown, unreadable or off: False -- fail closed."""
    try:
        from backend.vision.local_vision_client import get_local_vision_client
        if not get_local_vision_client().enabled:
            return False
        from backend.core.paid_lanes import paid_lane_switched_on
        return bool(paid_lane_switched_on("doubleword"))
    except Exception:  # noqa: BLE001 -- cannot be told: not available
        return False


# ---------------------------------------------------------------------------
# Running a task in the background (consent -> placement -> cache -> work -> notify)
# ---------------------------------------------------------------------------

async def _remembered_way(goal: str, app: str) -> Optional[Dict[str, Any]]:
    """The hands' way that worked for THIS request (its own keyspace in the
    plan cache, ``AX_REPLAY``: never the sight agent's plans), or None."""
    try:
        from backend.neural_mesh.agents.step_plan_cache import AX_REPLAY, get_step_plan_cache
        stored = await get_step_plan_cache().get_cached_plan(goal, app, keyspace=AX_REPLAY)
        way = json.loads(stored[0]) if stored else None
        return way if isinstance(way, dict) and isinstance(way.get("turns"), list) else None
    except Exception as exc:  # noqa: BLE001 -- unreadable: no replay, the brain chooses
        logger.debug("[GhostTask] no remembered way: %s", exc)
        return None


def _replayed_whole(hands: Any, replayed: Optional[Dict[str, Any]]) -> bool:
    """The hands did ALL of this run from the remembered way: no brain call."""
    turns = len((getattr(hands, "record", None) or {}).get("turns") or [])
    return (replayed is not None and turns > 0 and not getattr(hands, "replay_rejected", "")
            and getattr(hands, "replayed_turns", 0) >= turns)


async def _keep_way(goal: str, app: str, hands: Any, replayed: Optional[Dict[str, Any]]) -> None:
    """After the hands: keep the way that worked (when the brain chose any of
    it), count a remembered way that worked again, forget one that no longer
    works (``StepPlanCache.record_outcome``)."""
    if hands is None:
        return
    try:
        from backend.neural_mesh.agents.step_plan_cache import AX_REPLAY, get_step_plan_cache
        record = getattr(hands, "record", None)
        done = await get_step_plan_cache().record_outcome(
            goal, app, [json.dumps(record, sort_keys=True)] if record else [], keyspace=AX_REPLAY,
            replayed=replayed is not None, replayed_whole=_replayed_whole(hands, replayed),
            worked=bool(hands.ok))
        if done:
            logger.info("[GhostTask] the way for %r in %s: %s", goal[:60], app, done)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[GhostTask] the way was not kept: %s", exc)


async def run_in_background(
    app: str,
    goal: str,
    *,
    step_id: Optional[str] = None,
    words: Optional[str] = None,
    actuator: Any = None,
    gate: Any = None,
    brain: Any = None,
    audit_brain: Any = None,
    sight_agent: Any = None,
    announce: bool = True,
) -> TaskOutcome:
    """Place *app* on JARVIS's display -- with consent (decision 1: see the
    module docstring; *step_id* names the step whose consent record this
    is), launching it in the background when it is not open -- carry out
    *goal* (the hands' remembered way replayed by description when this exact
    request worked before), report progress, ask "Done ... Want to see it?",
    and record the turn in local memory."""
    from backend.core import console_view, ghost_mode, ghost_placement

    global _LAST_FINISHED
    started = time.monotonic()
    app = str(app or "").strip()
    goal = str(goal or "").strip()
    if not app or not goal:
        return TaskOutcome(REFUSED, app, goal, "I need the app and what to do in it.")

    consent, record = await _consent(app, step_id, words, brain=audit_brain)
    if record is not None and consent is None:
        if record.state == DENIED:
            msg = f"Left {app} on your screen, as you said."
            if announce:
                await ghost_mode.say(msg)
            return TaskOutcome(DECLINED, app, goal, msg, elapsed_s=round(time.monotonic() - started, 3))
        # Awaiting (resumed before an answer) or expired: no yes is recorded
        # for this step, so nothing of the user's moves.
        why = "you haven't answered yet" if record.state in OPEN else "that question timed out"
        return TaskOutcome(REFUSED, app, goal, f"I didn't move {app}: {why}. {record.question}",
                           question=record.question, elapsed_s=round(time.monotonic() - started, 3))

    if consent in (ghost_placement.NAMED, ghost_placement.ASKED):
        # The user's own window, because they said so (decision 1).
        placed = await ghost_placement.to_ghost(app, consent=consent, actuator=actuator)
        if placed.ended == ghost_placement.FAILED and placed.window_id is None:
            placed = await ghost_placement.own_window_on_ghost(app, actuator=actuator)
    else:
        # Not told to take one of the user's windows: a window of JARVIS's
        # OWN, the user's left where they are (2026-11-16: their TextEdit was
        # fetched from another Space for a task that made a new document).
        placed = await ghost_placement.own_window_on_ghost(app, actuator=actuator)
        if placed.ended == ghost_placement.NO_OWN_WINDOW:
            # The app makes no second window: its one is the user's -- asked for.
            placed = await ghost_placement.to_ghost(app, consent=None, actuator=actuator)

    if placed.ended == ghost_placement.NEEDS_CONSENT:
        _CONSENTS[_consent_key(step_id, app)] = ConsentRecord(step_id or "direct", app, placed.question, AWAITING)
        if announce:
            await ghost_mode.say(placed.question)
        return TaskOutcome(NEEDS_CONSENT, app, goal, placed.question, window_id=placed.window_id,
                           frame=placed.frame, question=placed.question,
                           elapsed_s=round(time.monotonic() - started, 3))

    if not placed.ok:
        ended_kind = REFUSED if placed.ended == ghost_placement.REFUSED else FAILED
        return TaskOutcome(ended_kind, app, goal, placed.summary, window_id=placed.window_id,
                           frame=placed.frame, elapsed_s=round(time.monotonic() - started, 3))

    console_view.narrate(f"Ghost workspace: {app} — {goal}", "note")
    # Placed with the user's consent (or in a window of JARVIS's own): every
    # gate this step has is passed -- what was said ahead of it is true now.
    from backend.core import action_speech
    await action_speech.cleared()
    if announce:
        await ghost_mode.say(f"Working in {app} on my display.")

    way = await _remembered_way(goal, app)
    # For the whole run: the windows the app makes go to JARVIS's display and
    # become the task's own (``kept_on_ghost``); the hands work only in them.
    own = ghost_mode.OwnWindows(placed.window_id)
    async with ghost_placement.kept_on_ghost(app, placed.pid, own, actuator=actuator):
        outcome = await act_on_ghost(app, goal, actuator=actuator, gate=gate, brain=brain,
                                     sight_agent=sight_agent, replay=way, own=own)
    await _keep_way(goal, app, outcome.hands, way)
    outcome.window_id, outcome.frame = own.current() or placed.window_id, placed.frame
    hands = outcome.hands
    outcome.plan_cached = bool(hands is not None and hands.ok and _replayed_whole(hands, way))
    outcome.elapsed_s = round(time.monotonic() - started, 3)
    for step_line in outcome.steps:
        console_view.narrate(f"{app}: {step_line}", "detail")

    if outcome.ok:
        console_view.narrate(f"Ghost workspace: {app} — {outcome.summary}", "done",
                             suffix=console_view.seconds(outcome.elapsed_s))
        if announce:
            await ghost_mode.say(f"Done in {app}: {outcome.summary} Want to see it?")
        _LAST_FINISHED = _Finished(app=app, window_id=own.current() or placed.window_id, summary=outcome.summary,
                                   goal=goal)
        _remember_task(app, goal, outcome)
    else:
        console_view.narrate(f"Ghost workspace: {app} — {outcome.summary}", "failed",
                             suffix=console_view.seconds(outcome.elapsed_s))
        if announce:
            await ghost_mode.say(f"I couldn't finish {app}: {outcome.summary}")
    return outcome


def _remember_task(app: str, goal: str, outcome: TaskOutcome) -> None:
    try:
        from backend.core.voice_memory import get_voice_memory
        get_voice_memory().record_turn(
            f"work on {app} in the background: {goal}", outcome.summary,
            [{"name": "work_on_ghost", "capability": "work_on_ghost", "app": app, "goal": goal,
              "ended": outcome.ended, "outcome": [outcome.summary], "steps": list(outcome.steps),
              "window_id": outcome.window_id}],
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[GhostTask] task not remembered: %s", exc)


# ---------------------------------------------------------------------------
# Answering from memory ("What did you finish?") & hand-back ("show me")
# ---------------------------------------------------------------------------

async def what_finished(query: str = "", *, app: Optional[str] = None) -> TaskOutcome:
    """Answer "what did you finish?" from local memory (``voice_memory``) and
    the lease record (``ghost_persistence_manager``) -- never by a vision model."""
    from backend.core.action_contract import mentions, names_match

    started = time.monotonic()
    notes: List[str] = []
    try:
        from backend.core.voice_memory import TURN, get_voice_memory
        memories = await get_voice_memory().recall(query or app or "background watch", kinds=(TURN,))
    except Exception:  # noqa: BLE001
        memories = []

    for mem in sorted(memories, key=lambda m: -m.at):
        text = " ".join(mem.text.split())
        if "work_on_ghost" in text or "ghost_watch" in text or "background" in text or "watch" in text:
            if not app or mentions(text, app):
                notes.append(f"{mem.when()}: {text}")

    if _LAST_FINISHED is not None and (not app or names_match(app, _LAST_FINISHED.app)):
        headline = f"{_LAST_FINISHED.app} ({_LAST_FINISHED.goal}): {_LAST_FINISHED.summary}"
        if not any(_LAST_FINISHED.summary in n for n in notes):
            notes.insert(0, headline)

    leased: List[str] = []
    try:
        from backend.vision.ghost_persistence_manager import get_persistence_manager
        states = await get_persistence_manager().get_all_window_states()
        for rec in states.values():
            if not app or names_match(app, rec.app_name):
                leased.append(rec.app_name)
    except Exception:  # noqa: BLE001
        pass

    parts: List[str] = []
    if notes:
        parts.append("Finished: " + "; ".join(notes[:5]))
    if leased:
        parts.append("On my display now: " + ", ".join(dict.fromkeys(leased)) + ".")
    summary = " ".join(parts) if parts else "I don't have any finished background tasks on record."
    target_app = app or (_LAST_FINISHED.app if _LAST_FINISHED else (leased[0] if leased else ""))
    return TaskOutcome(TOLD, target_app, query or "what did you finish?", summary,
                       elapsed_s=round(time.monotonic() - started, 3))


async def show_me(
    app: Optional[str] = None,
    *,
    window_id: Optional[int] = None,
    actuator: Any = None,
    announce: bool = True,
) -> TaskOutcome:
    """Bring the window back to the user's screen (``ghost_placement.hand_back``),
    resized proportionally and focused, and say what was finished from local
    memory -- never by looking at the screen with a vision model."""
    from backend.core import console_view, ghost_mode, ghost_placement
    from backend.core.action_contract import mentions, names_match

    started = time.monotonic()
    target_app = (app or "").strip() or None
    target_wid = window_id
    if target_app is None and target_wid is None:
        if _LAST_FINISHED is not None:
            target_app = _LAST_FINISHED.app
            target_wid = _LAST_FINISHED.window_id
        else:
            try:
                from backend.vision.ghost_persistence_manager import get_persistence_manager
                records = await get_persistence_manager().get_all_window_states()
                if records:
                    latest = max(records.values(), key=lambda r: r.teleported_at)
                    target_app = latest.app_name
                    target_wid = latest.window_id
            except Exception:  # noqa: BLE001
                pass

    if target_app is None and target_wid is None:
        return TaskOutcome(FAILED, "", "show me", "There are no windows on my display to bring back.")

    returned = await ghost_placement.hand_back(target_app, window_id=target_wid, actuator=actuator)
    ok_list = [p for p in returned if p.ok and p.serves is None]
    if not ok_list:
        reason = "; ".join(p.summary for p in returned if p.summary) or (
            f"I don't have {target_app} on my display." if target_app else "No window was on my display."
        )
        console_view.narrate(f"Ghost workspace: {reason}", "failed")
        if announce:
            await ghost_mode.say(reason)
        return TaskOutcome(FAILED, target_app or "", "show me", reason, window_id=target_wid,
                           elapsed_s=round(time.monotonic() - started, 3))

    shown_app = target_app or ok_list[0].app
    done_note = ""
    if _LAST_FINISHED is not None and names_match(shown_app, _LAST_FINISHED.app):
        done_note = _LAST_FINISHED.summary
    else:
        try:
            from backend.core.voice_memory import TURN, get_voice_memory
            memories = await get_voice_memory().recall(shown_app, kinds=(TURN,))
            for mem in sorted(memories, key=lambda m: -m.at):
                if mentions(mem.text, shown_app):
                    done_note = mem.text.splitlines()[-1].replace("JARVIS: ", "").strip()
                    break
        except Exception:  # noqa: BLE001
            pass

    # A dialog that did not come back with its window is said: it may be
    # what the window is waiting on.
    stranded = [p.summary for p in returned if p.serves is not None and not p.ok]
    msg = (f"{shown_app} is back on your screen." + (f" {done_note}" if done_note else "")
           + (f" But {'; '.join(stranded)}." if stranded else ""))
    console_view.narrate(f"Ghost workspace: {msg}", "done")
    if announce:
        await ghost_mode.say(msg)
    return TaskOutcome(SHOWN, shown_app, "show me", msg, window_id=ok_list[0].window_id,
                       frame=ok_list[0].frame, elapsed_s=round(time.monotonic() - started, 3))


# ---------------------------------------------------------------------------
# Waiting on evidence ("Wait until it's done") -- zero model calls
# ---------------------------------------------------------------------------

async def wait_until_done(
    app: str,
    *,
    quiet_s: Optional[float] = None,
    max_s: Optional[float] = None,
    actuator: Any = None,
) -> TaskOutcome:
    """Wait until *app* on JARVIS's display stops changing, reading only the
    stream's motion filter (``ghost_sight``) and Accessibility events
    (``desktop_watch``) -- zero brain or vision model calls."""
    from backend.core import desktop_watch as dw, ghost_mode, ghost_sight

    started = time.monotonic()
    if actuator is None:
        from backend.ghost_hands.silent_actuator import SilentActuator
        actuator = SilentActuator.get_instance()
    workspace = await ghost_mode.workspace_for(actuator, app, require=True)
    if not workspace.ghost:
        return TaskOutcome(REFUSED, app, "wait", f"{app} is not on my display: {workspace.why}.",
                           elapsed_s=round(time.monotonic() - started, 3))

    quiet = float(quiet_s) if quiet_s is not None else _num("JARVIS_GHOST_WAIT_QUIET_S", 2.0, 0.05, 300.0)
    max_wait = float(max_s) if max_s is not None else _num("JARVIS_GHOST_WAIT_MAX_S", 300.0, 0.1, 3600.0)
    deadline = started + max_wait
    last_activity = started

    watch = dw.get_desktop_watch()

    def _on_event(event: Any) -> None:
        nonlocal last_activity
        if event.kind not in (dw.WINDOW_CHANGED, dw.WINDOW_CREATED, dw.WINDOW_MOVED):
            return
        detail_pid = event.detail.get("pid") if isinstance(event.detail, dict) else None
        event_pid = detail_pid if detail_pid is not None else getattr(event.state, "pid", None)
        if workspace.pid is None or event_pid == workspace.pid:
            last_activity = time.monotonic()

    unsubscribe = watch.subscribe(_on_event)
    try:
        async with ghost_sight.watching(workspace.geometry) as eyes:
            first = await eyes.look()
            last_at = first.at
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return TaskOutcome(LIMIT, app, "wait",
                                       f"{app} was still changing after {max_wait:.1f}s.",
                                       elapsed_s=round(time.monotonic() - started, 3))
                before_look = time.monotonic()
                step_budget = min(quiet, remaining)
                sight = await eyes.look(after=last_at, budget_s=step_budget)
                if sight.changed:
                    last_at = sight.at
                    last_activity = time.monotonic()
                    continue
                if last_activity <= before_look or time.monotonic() - last_activity >= quiet:
                    return TaskOutcome(DONE, app, "wait", f"{app} settled on my display.",
                                       elapsed_s=round(time.monotonic() - started, 3))
    except ghost_sight.SightUnavailable as exc:
        return TaskOutcome(FAILED, app, "wait", f"I couldn't see my own display: {exc}.",
                           elapsed_s=round(time.monotonic() - started, 3))
    finally:
        unsubscribe()


# ---------------------------------------------------------------------------
# Per-turn notes (after the cached prompt front)
# ---------------------------------------------------------------------------

_LEASE_NOTE: Dict[str, Any] = {"stamp": None, "text": ""}


def _lease_stamp(manager: Any) -> Any:
    """What the lease record is now, cheaply: its file's mtime and size
    (``ghost_persistence_manager`` writes it atomically on every change)."""
    try:
        st = os.stat(manager.state_file)
        return (st.st_mtime_ns, st.st_size)
    except (OSError, AttributeError, TypeError):
        return None


async def lease_notes() -> str:
    """What windows are leased on JARVIS's display, what is being watched
    and any consent question waiting -- a per-turn note, never in the cached
    prompt front. The lease part is read again only when its file changed
    (mtime-aware); the voice turn bounds the whole (:func:`lease_notes_budget_s`).
    NEVER raises."""
    lines: List[str] = []
    try:
        from backend.vision.ghost_persistence_manager import get_persistence_manager
        manager = get_persistence_manager()
        stamp = _lease_stamp(manager)
        if stamp is None or stamp != _LEASE_NOTE["stamp"]:
            states = await manager.get_all_window_states()
            apps = ", ".join(dict.fromkeys(r.app_name for r in states.values() if r.app_name))
            _LEASE_NOTE["text"] = (
                f"Windows currently leased on JARVIS's virtual display: {apps} "
                "(hand them back to the user's screen with show_me when they say \"show me\" or \"bring back\", "
                "and answer \"what did you finish?\" from local memory)." if apps else "")
            _LEASE_NOTE["stamp"] = stamp
        if _LEASE_NOTE["text"]:
            lines.append(_LEASE_NOTE["text"])
    except Exception:  # noqa: BLE001
        pass
    try:
        from backend.core import ghost_watch
        watching = ghost_watch.running()
        if watching:
            lines.append("Active background watches on JARVIS's display: "
                         + ", ".join(f"{w.app} for {w.condition!r}"
                                     + (f" (paused: {w.status.why})" if w.status.state != ghost_watch.WATCHING else "")
                                     for w in watching) + ".")
    except Exception:  # noqa: BLE001
        pass
    for record in awaiting():
        lines.append(f"Waiting for the user's yes or no to move {record.app} to JARVIS's display: "
                     f"{record.question} (their answer is judged from their own words; nothing moves until "
                     "they say yes).")
    return "\n".join(lines)


def lease_notes_budget_s() -> float:
    """The bound on :func:`lease_notes` in a voice turn: the desktop truth's
    own budget for one read (``JARVIS_YABAI_TIMEOUT_S``), so a turn never
    waits longer on it than on the desktop notes beside it."""
    from backend.core.desktop_truth import query_budget_s
    return query_budget_s()


async def bounded_lease_notes() -> str:
    """Run :func:`lease_notes` under :func:`lease_notes_budget_s`, returning
    ``""`` on timeout.

    Instantiates :func:`lease_notes` ONLY once this coroutine's own task steps
    into its body -- so cancelling an ``ensure_future(bounded_lease_notes())``
    task on the same tick it was scheduled never leaves an inner ``lease_notes``
    coroutine object unawaited."""
    import asyncio
    try:
        return await asyncio.wait_for(lease_notes(), timeout=lease_notes_budget_s())
    except asyncio.TimeoutError:
        return ""


def reset_for_tests() -> None:
    global _LAST_FINISHED
    _CONSENTS.clear()
    _LAST_FINISHED = None
    _LEASE_NOTE.update(stamp=None, text="")


__all__ = [
    "DECLINED", "DONE", "FAILED", "LIMIT", "NEEDS_CONSENT", "REFUSED", "SHOWN", "STOPPED", "TOLD",
    "TaskOutcome", "act_on_ghost", "bounded_lease_notes", "lease_notes", "reset_for_tests", "run_in_background", "show_me",
    "wait_until_done", "what_finished",
    "AWAITING", "ConsentRecord", "DENIED", "EXPIRED", "GRANTED", "UNASKED", "attach_task", "awaiting",
    "lease_notes_budget_s", "waiting_task",
    "OPEN", "WAIT_HOLD", "record_replies", "answer_at", "ask",
]
