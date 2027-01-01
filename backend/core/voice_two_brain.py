"""
voice_two_brain - a spoken turn answered by two brains on DoubleWord.

    the user speaks ──▶ FAST brain (streams; voiced sentence by sentence)
                          │ answers itself, or calls delegate(task, say):
                          │   "say" is voiced at once
                          ▼
                        DEEP brain (voice_deep_brain: a chain of steps through
                          │ the RuntimeTaskOrchestrator, each step voice-gated)
                          │   its thinking and steps ──▶ FAST brain: one short
                          │   progress line at most every JARVIS_VOICE_PROGRESS_INTERVAL_S
                          ▼
                        FAST brain summarises what was done, skipped and why

Entered from ``UnifiedCommandProcessor._execute_command_pipeline`` for a
SPOKEN command when ``JARVIS_VOICE_TWO_BRAIN_ENABLED`` is on (off: the
pipeline is the one it was). :func:`run_voice_turn` returns the command's
result, or None to let the existing local path (J-Prime through PrimeRouter)
answer -- after ONE honest spoken line saying why (the lane switched off,
out of credit, unreachable, a model missing from the catalog, the breaker
open...). A standing reason is said once until it changes; a turn that has
already carried out a step never falls through (the local path would do it
again): it reports what ran instead. Nothing is ever said that did not
happen.

Barge-in (``command_cancel``): both brains' streams are read through
``race_iter`` / ``voice_while_writing``, so a stop closes them where they
wait, no further sentence is voiced, the chain stops at its next safe point,
and the command answers with what was voiced. What the interrupted turn had
delegated and done is kept (:class:`TurnMemory`) so the next turn -- "no,
wait, do X instead" -- is planned knowing it. A chain paused by the voice
check ("say it again") is kept the same way and resumed by the fast brain's
``resume_task`` when the user repeats themselves.
"""
from __future__ import annotations

import asyncio
import json
import os
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Deque, Dict, List, Optional, Sequence, Tuple

from backend.core.module_identity import unify as _unify_module_identity
from backend.core import voice_brain_lane as lane
from backend.core.action_speech import CLEARED, ActionSpeech
from backend.core.action_speech import bound as action_speech_bound

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

DELEGATE = "delegate"
RESUME = "resume_task"
AMEND = "amend_task"
SOURCE = "voice_two_brain"

#: Defaults when the operator sets none.
_PROGRESS_INTERVAL_S = 4.0
_PROGRESS_BACKOFF = 2.0
_PROGRESS_MAX_SILENCE_S = 30.0
_PROGRESS_EVENT_CHARS = 1200


def progress_interval_s() -> float:
    """``JARVIS_VOICE_PROGRESS_INTERVAL_S``: how long nobody must have spoken
    -- neither the user nor JARVIS -- before the first progress line of a
    task is said."""
    return lane.setting_float("JARVIS_VOICE_PROGRESS_INTERVAL_S", _PROGRESS_INTERVAL_S, 0.1)


def progress_backoff() -> float:
    """``JARVIS_VOICE_PROGRESS_BACKOFF``: each further progress line of the
    same task needs this many times the silence the last one needed (at
    least 1: never less patience than before)."""
    return lane.setting_float("JARVIS_VOICE_PROGRESS_BACKOFF", _PROGRESS_BACKOFF, 1.0)


def progress_max_silence_s() -> float:
    """``JARVIS_VOICE_PROGRESS_MAX_SILENCE_S``: the longest silence a progress
    line ever waits for (never below the first one's)."""
    return max(progress_interval_s(),
               lane.setting_float("JARVIS_VOICE_PROGRESS_MAX_SILENCE_S", _PROGRESS_MAX_SILENCE_S, 0.1))


def progress_silence_s(lines_said: int) -> float:
    """How long nobody must have spoken before progress line number
    *lines_said* + 1 of a task: the first silence, times the backoff for every
    line already said, at most the ceiling. The settings are read each time."""
    return min(progress_max_silence_s(), progress_interval_s() * progress_backoff() ** max(0, lines_said))


def continuation_temperature() -> float:
    """``JARVIS_VOICE_CONTINUATION_TEMPERATURE``: the temperature of the one
    call that finishes a reply the user's acknowledgement cut short. Low: it
    is to say what it was already saying, not think of something new."""
    return lane.setting_float("JARVIS_VOICE_CONTINUATION_TEMPERATURE", 0.2, 0.0)


def memory_window_s() -> float:
    """How long an interrupted or paused task stays in mind: the conversation's
    own window (``command_identity.conversation_window_s``)."""
    from backend.core.command_identity import conversation_window_s
    return conversation_window_s()


# ---------------------------------------------------------------------------
# Prompts (copy, not configuration)
# ---------------------------------------------------------------------------

_FAST_SYSTEM = (
    "You are JARVIS, the user's voice assistant. Everything you write is spoken aloud: "
    "one or two short, natural sentences, no markdown, no lists. You can do everything "
    "listed under 'What you can do' by calling 'delegate': it hands the task to your "
    "planning brain, which does it now, on this computer. Call 'delegate' whenever the "
    "request needs any of those -- anything current or on the web, the user's data "
    "(mail, calendar, contacts, files, the screen), opening or using an app or a web page, "
    "or several steps -- with the whole task (every detail the user gave and any the "
    "conversation supplies), and in 'say' a few words to tell them now, in your own voice: "
    "fitted to this request, as someone who knows them would put it, and never worded the "
    "way you worded an earlier one in this conversation; write nothing else. Otherwise "
    "answer yourself. Never tell the "
    "user you cannot do something listed there, or that you can only have it done for "
    "them: you do it. Never say something was done unless you were told it was.\n\n"
    "Besides 'delegate' you may have actions of your own (the other tools). Call one ONLY "
    "when that single action does or answers the WHOLE request -- open this, look at that, "
    "look this up, run this read-only command. When the request needs more than one action, "
    "or anything your own tools do not do, call 'delegate' with the whole request instead: "
    "never do part of it yourself first.\n\n"
    "What you can do:\n")

_PROGRESS_SYSTEM = (
    "You are JARVIS, speaking to the user while a task runs for them, because they have "
    "been waiting in silence. In ONE short sentence (under 15 words) tell them the one "
    "milestone from the events below they would want to know -- something done, or a "
    "part of their request now under way. Never describe your own process (planning, "
    "checking, reading, combining, summarising, trying again), never repeat what they "
    "already heard, and never what it found: results are told once, at the end. Do not "
    "say anything is finished unless an event says so. If nothing below is worth their "
    "attention, write nothing at all. No markdown.")

_SUMMARY_SYSTEM = (
    "You are JARVIS, telling the user aloud how their request went. Use ONLY the facts "
    "below: what was done, what was skipped or not done and why, and anything that is "
    "still waiting -- each ONCE, in its own words, never a list of attempts. Two or three "
    "short, natural sentences, no markdown, no lists. If something did not work or a "
    "limit was reached, say so plainly, with the reason once. Never add a result that "
    "is not in the facts, and do not repeat what they were already told. 'about_jarvis' "
    "says what is JARVIS's own, never the user's.")


_CONTINUE_SYSTEM = (
    "You are JARVIS, speaking aloud. You were answering the user when they said a word that only "
    "showed they were listening, and your voice stopped. Go on: say the sentence you were cut in "
    "again from its start, then finish the answer you were giving -- the same answer, nothing new. "
    "Do not greet them, do not mention being interrupted, do not repeat what they already heard "
    "before that sentence. Short, natural sentences, no markdown, no lists.")

_REFLEX_SYSTEM = (
    "You are JARVIS, telling the user aloud the outcome of the one action you just took for "
    "their request. Use ONLY the result below; if it did not work, say so plainly with the "
    "reason, once. One to three short, natural sentences, no markdown, no lists, and not what "
    "they were already told. 'about_jarvis' says what is JARVIS's own, never the user's.")

COMMAND_TIERS_ENV = "JARVIS_FAST_BRAIN_COMMAND_TIERS"

_ABILITIES: Tuple[int, str] = (0, "")
_REFLEXES: Tuple[Any, Dict[str, Any]] = (None, {})
_DIRECT: Tuple[Any, bool] = (None, False)


async def abilities() -> str:
    """What the planning brain can do now, in each action's declared words
    (``agent_bindings.abilities_text`` over ``plannable_actions``: the same
    declarations the planner plans and dispatch runs from). Rebuilt when
    the bindings are reloaded; computed off the loop (it imports the agents)."""
    global _ABILITIES
    from backend.core import agent_bindings as ab

    bindings = ab.get_agent_bindings()
    if _ABILITIES[0] != id(bindings) or not _ABILITIES[1]:
        text = await asyncio.to_thread(lambda: ab.abilities_text(ab.plannable_actions()))
        _ABILITIES = (id(bindings), text)
    return _ABILITIES[1]


async def reflexes() -> Dict[str, Any]:
    """The actions the fast brain may run itself, by name -> contract
    (``agent_bindings.reflex_actions``: declared ``reflex``, plannable on
    this host). Rebuilt with the bindings; computed off the loop."""
    global _REFLEXES
    from backend.core import agent_bindings as ab

    bindings = ab.get_agent_bindings()
    key = (id(bindings), (os.environ.get(ab.REFLEX_ENV) or "").strip().lower())   # the operator may narrow it
    if _REFLEXES[0] != key:
        found = await asyncio.to_thread(lambda: ab.reflex_actions(ab.plannable_actions()))
        _REFLEXES = (key, found)
    return _REFLEXES[1]


async def direct_app_offered() -> bool:
    """Whether the fast brain is offered ``app_task`` (``core.direct_dispatch``):
    the dispatch is switched on and working inside an app is plannable on
    this host. Rebuilt with the bindings; computed off the loop."""
    global _DIRECT
    from backend.core import agent_bindings as ab, direct_dispatch

    # The operator's narrowing of what the fast brain may run itself
    # (``JARVIS_FAST_BRAIN_ACTIONS``) holds for this too: named, or not offered.
    raw = (os.environ.get(ab.REFLEX_ENV) or "").strip().lower()
    wanted = not raw or direct_dispatch.TOOL in {n.strip() for n in raw.split(",")}
    key = (id(ab.get_agent_bindings()), direct_dispatch.enabled() and wanted)
    if _DIRECT[0] != key:
        offered = key[1] and await asyncio.to_thread(
            lambda: direct_dispatch.CAPABILITY in ab.plannable_actions())
        _DIRECT = (key, bool(offered))
    return _DIRECT[1]


def reflex_tool(name: str, contract: Any) -> Dict[str, Any]:
    """One reflex as a tool: its declared summary and argument schema -- the
    same contract the planner's step and its validation read."""
    return {"type": "function", "function": {
        "name": name, "description": contract.summary, "parameters": contract.schema()}}


def command_tiers() -> Tuple[str, ...]:
    """The command classifier's tiers a command run as a reflex may have
    (``JARVIS_FAST_BRAIN_COMMAND_TIERS``, default green: read-only)."""
    raw = (os.environ.get(COMMAND_TIERS_ENV) or "").strip().lower() or "green"
    return tuple(t.strip() for t in raw.split(",") if t.strip())


def reflex_problem(name: str, args: Dict[str, Any]) -> str:
    """Why this reflex call must be planned instead ("" when it may run as
    one step): a command the classifier does not call read-only. NEVER raises
    (an unclassifiable command is planned)."""
    if name != "run_command":
        return ""
    try:
        from system_control.command_safety import get_command_classifier
        verdict = get_command_classifier().classify(str(args.get("command") or ""))
    except Exception as exc:  # noqa: BLE001
        return f"the command could not be classified ({type(exc).__name__})"
    if verdict.tier.value not in command_tiers() or verdict.is_destructive:
        return f"the command is not read-only ({verdict.tier.value}: {verdict.reasoning})"
    return ""


#: What "say" is, for every hand-over tool. It gives no line to copy: the one it gave as an
#: example was the one the user heard each time (operator, 2026-12-28).
SAY_DESCRIPTION = "What to tell the user now: a few words of your own, fitted to this request."


def _say() -> Dict[str, Any]:
    return {"type": "string", "description": SAY_DESCRIPTION}


def fast_system(can: str) -> str:
    """The fast brain's system prompt: who it is, and what it can do (*can*)."""
    return _FAST_SYSTEM + (can or "- (nothing is loaded on this host right now)")


def delegate_tool(can: str = "") -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": DELEGATE,
        "description": ("Do the user's request now through the planning brain, which carries it "
                        "out on this computer in as many steps as it needs. It can:\n"
                        + (can or "- read the user's data and act on their computer")),
        # "say" FIRST: a model writes arguments in the order given, and what
        # the user hears is spoken as it is written (``fast_text``) -- after
        # the task, it waited for the whole call.
        "parameters": {"type": "object", "properties": {
            "say": _say(),
            "task": {"type": "string", "description": "The whole request, self-contained."},
        }, "required": ["say", "task"]}}}


def amend_tool(task: str) -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": AMEND,
        "description": ("The user interrupted the task you were carrying out, and what they say now changes, "
                        "corrects or adds to THAT task: go on with it, changed as they say -- its steps "
                        "already done are kept, not done again. The task was: " + task + ". Use 'delegate' "
                        "instead when they ask for something else."),
        "parameters": {"type": "object", "properties": {
            "say": _say(),
            "change": {"type": "string", "description": "What changes, in the user's words, self-contained."},
        }, "required": ["say", "change"]}}}


def resume_tool() -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": RESUME,
        "description": "The user repeated the request that is waiting for their voice to be "
                       "checked: go on with it.",
        "parameters": {"type": "object", "properties": {
            "say": _say(),
        }}}}


# ---------------------------------------------------------------------------
# What a turn leaves for the next one
# ---------------------------------------------------------------------------

@dataclass
class _Note:
    task: str
    voiced: str
    facts: List[str]
    at: float = field(default_factory=time.monotonic)
    #: What had been handed to the voice and was not heard; and the same from
    #: the start of the line it was cut in (``command_cancel.Heard``).
    unsaid: str = ""
    resay: str = ""
    #: The interrupted task itself (``voice_deep_brain.DeepTask``), kept so it
    #: can be gone on with -- its plan and every step's outcome -- instead of
    #: planned again from its description. None: the turn had delegated nothing.
    deep: Any = None
    #: The command that was interrupted (its turn trace is linked to).
    turn_id: str = ""
    #: The reply had been written to its end when it was cut (what was left
    #: unsaid is then ALL that was left).
    complete: bool = True


class TurnMemory:
    """The task an interrupted turn had delegated (and what of it ran), and a
    chain waiting on the voice check. One user, one of each; both expire with
    the conversation's window."""

    def __init__(self) -> None:
        self.interrupted: Optional[_Note] = None
        self.paused: Optional[Tuple[Any, float]] = None   # (DeepTask, at)
        self.said_reason: str = ""
        #: How many turns have begun: a turn that is stopped AFTER a later one
        #: began leaves no note (it would be read by the wrong turn).
        self.begun = 0

    def _fresh(self, at: float) -> bool:
        return time.monotonic() - at <= memory_window_s()

    def paused_task(self) -> Any:
        if self.paused is not None and self._fresh(self.paused[1]):
            return self.paused[0]
        self.paused = None
        return None

    def note_interrupted(self, task: str, voiced: str, facts: List[str], *, unsaid: str = "",
                         resay: str = "", deep: Any = None, turn_id: str = "", complete: bool = True) -> None:
        # What is kept of a turn for the next one passes the one scrubber
        # (``voice_memory.scrub``), as what is kept on disk does: these words
        # go into the next turn's prompt. A line that held a secret is not
        # taken up again by a speaker going on (*resay*): said with the
        # secret out, it would be another line.
        from backend.core.voice_memory import scrub, secret_values
        named = secret_values(task, voiced, unsaid, resay, *facts)
        task, voiced, unsaid = scrub(task, named)[0], scrub(voiced, named)[0], scrub(unsaid, named)[0]
        facts = [scrub(str(fact), named)[0] for fact in facts]
        resay = "" if scrub(resay, named)[1] else resay
        self.interrupted = _Note(task=task, voiced=voiced, facts=list(facts), unsaid=unsaid, resay=resay,
                                 deep=deep if deep is not None and getattr(deep, "begun", False) else None,
                                 turn_id=turn_id, complete=complete)

    def interrupted_note(self) -> Optional[_Note]:
        """The interruption the coming turn follows, while it is fresh."""
        note = self.interrupted
        return note if note is not None and self._fresh(note.at) else None

    def context_notes(self) -> str:
        """What the brains must know of the turns before this one."""
        lines: List[str] = []
        note = self.interrupted
        if note is not None and self._fresh(note.at):
            lines.append(
                "The user interrupted JARVIS's previous reply"
                + (f" after hearing: \"{note.voiced}\"" if note.voiced else " before it said anything")
                + (f". It was working on: {note.task}" if note.task else "") + ".")
            if note.unsaid:
                lines.append(f"What it had not yet said when they spoke: \"{note.unsaid}\"")
            if note.facts:
                lines.append("What that task had already done: " + " ".join(note.facts))
            if note.deep is not None and self.paused_task() is None:
                lines.append("That task is kept as it stood. When their new words change, correct or add to it, "
                             "call amend_task: it goes on from where it stopped, changed as they say.")
            lines.append("Their new words may change, replace or cancel that request; nothing "
                         "already done is undone unless they ask.")
        paused = self.paused_task()
        if paused is not None:
            from backend.core.ghost_task import awaiting
            asked = awaiting()
            if asked:
                lines.append(f"A task is waiting for the user's yes or no to move a window to JARVIS's display "
                             f"({asked[0].question}): {paused.task}. Call resume_task when the user answers -- "
                             "their own words decide; nothing moves without a yes.")
            else:
                lines.append(f"A task is waiting for the user to repeat it so their voice can be "
                             f"checked: {paused.task}. Done so far: {' '.join(paused.report.facts())}")
        return "\n".join(lines)

    def turn_began(self) -> None:
        """The interruption note serves exactly the next turn."""
        self.interrupted = None
        self.begun += 1


_MEMORY = TurnMemory()


def turn_memory() -> TurnMemory:
    return _MEMORY


def reset_turn_memory() -> None:
    """Testing seam."""
    global _MEMORY
    _MEMORY = TurnMemory()


# ---------------------------------------------------------------------------
# A turn whose task is running, as a turn that arrives meanwhile sees it
# ---------------------------------------------------------------------------

#: Why a running task stopped when the user's words, said while it ran,
#: asked for it to stop or to change (``_route_mid_task``).
REASON_CANCELLED = "cancelled_by_the_user"
REASON_AMENDED = "amended_by_the_user"
#: A turn still deciding, stopped because the user's next words finish what
#: it was deciding about: that next turn answers both, as one request.
REASON_JOINED = "continued_by_the_user"


@dataclass
class ActiveTurn:
    """A turn whose task is running now. A turn is committed to the
    conversation only when it ends, so one that began while another was
    still working saw nothing of it -- 2026-11-17 08:16, "yeah that sounds
    good", said while the weather was being looked up, was planned as "a
    reply with no prior context" and answered over the task. This is what such
    a turn is shown, and acts on: the goal, what the task is doing now, and
    what the user has HEARD of it (the one ledger, ``_Voice.heard``)."""

    turn: "VoiceTurn"
    request_id: str
    started: float = field(default_factory=time.monotonic)
    #: Set when the task's work has ended -- its task may then be taken up
    #: by another turn (an amendment), never while it still runs.
    done: asyncio.Event = field(default_factory=asyncio.Event)
    #: The task's stop signal (``command_cancel``), from its own context.
    token: Any = None
    #: Its work has begun (``VoiceTurn._work``). Before that the turn is still
    #: DECIDING: nothing has been done for it, and words the user says next
    #: may be the rest of what it is deciding about.
    working: bool = False

    @property
    def deciding(self) -> bool:
        return not self.working and self.turn.deep is None

    @property
    def goal(self) -> str:
        deep = self.turn.deep
        return str(getattr(deep, "task", "") or self.turn.text)

    @property
    def phase(self) -> str:
        if self.deciding:
            return "still understanding the request: nothing has been done for it yet"
        return self.turn.phase

    @property
    def heard(self) -> str:
        return self.turn.voice.heard

    @property
    def stopping(self) -> bool:
        """Already being stopped (a barge-in, a cancellation): the
        interruption's own path answers what follows."""
        return bool(getattr(self.token, "cancelled", False))

    def note(self, *, ended: bool = False) -> str:
        """What the brains of a turn arriving meanwhile must know -- of a task
        still running, or (*ended*) one that ended as these words came."""
        if ended:
            lines = [f"JARVIS has just finished an earlier request of the user's: {self.goal}."]
        else:
            lines = [f"JARVIS is, at the same time, carrying out an earlier request of the user's: {self.goal}.",
                     f"What it is doing now: {self.phase}."]
        if self.heard:
            lines.append(f"What the user has heard JARVIS say about it: \"{self.heard}\"")
        lines.append("The user's new words are a request of their own: answer them, without repeating or "
                     "redoing that task" + ("." if ended else ", and without stopping it."))
        return "\n".join(lines)

    def ask_to_stop(self, reason: str) -> bool:
        """Ask the task to stop (``command_cancel``: cooperatively, at its next
        safe point -- a step under way is never cut off). False when there
        was nothing left to stop. Returns at once: :meth:`stopped` waits."""
        from backend.core.command_cancel import CancelOutcome, cancel_command

        outcome = cancel_command(self.request_id, reason)
        return outcome not in (CancelOutcome.FINISHED, CancelOutcome.INVALID)

    async def stopped(self) -> None:
        """Wait until the task's work has ended."""
        await self.done.wait()

    async def stop(self, reason: str) -> bool:
        """:meth:`ask_to_stop`, then :meth:`stopped`."""
        if not self.ask_to_stop(reason):
            return False
        await self.stopped()
        return True


_ACTIVE: Dict[int, ActiveTurn] = {}


def running_turn(other_than: Any = None) -> Optional[ActiveTurn]:
    """The most recently begun turn whose task is still running, other than
    *other_than*; None when none is, or the one there is being stopped."""
    candidates = [a for a in _ACTIVE.values() if a.turn is not other_than and not a.done.is_set()]
    if not candidates:
        return None
    latest = max(candidates, key=lambda a: a.started)
    return None if latest.stopping else latest


def reset_active_turns() -> None:
    """Testing seam."""
    _ACTIVE.clear()


# ---------------------------------------------------------------------------
# Voicing
# ---------------------------------------------------------------------------

class _Voice:
    """What this turn says, in order. With a client voice each line is said
    as it comes (and recorded as voiced); without one it is collected and the
    transport says the whole reply at the end."""

    def __init__(self) -> None:
        from backend.core.command_identity import command_request_id, command_voice, command_voiced

        self.client = command_voice.get() is not None
        record = command_voiced.get()
        self._record = record
        self._mark = len(record) if record is not None else 0
        #: The command whose voice this is: what was heard of it is looked up
        #: by its id (``command_cancel``'s heard ledger), from any turn.
        self.request_id = command_request_id.get() or ""
        self.parts: List[str] = []
        self.lock = asyncio.Lock()
        #: The turn's echo guard (``conversation_grounding``): a sentence that
        #: only repeats what the user said earlier is not said.
        self.guard: Any = None
        #: A model is still writing what is being said (a stop now cuts the
        #: reply short of its end, not only its voicing).
        self.writing = False

    async def say(self, text: str, *, record: bool = True, status: bool = False) -> None:
        text = (text or "").strip()
        if not text:
            return
        from backend.core import turn_epoch
        if status and turn_epoch.stale(self.request_id):
            # How this command is going, after the user has moved on to a
            # newer turn: not said, and not recorded as said.
            logger.info("[TwoBrain] %s: a status line is not said -- a newer turn has begun: %r",
                        self.request_id, text[:80])
            return
        async with self.lock:
            if self.client:
                from backend.core.command_identity import note_voiced
                from backend.core.supervisor.unified_voice_orchestrator import safe_say, spoken_form
                if await safe_say(spoken_form(text), source=turn_epoch.STATUS if status else SOURCE,
                                  skip_dedup=True) and record:
                    note_voiced(text)
            if record:
                self.parts.append(text)

    async def say_status(self, text: str) -> None:
        """A line about how the command is GOING (an action ahead, the
        watchdog's cue): fenced once a newer turn has begun (``turn_epoch``)."""
        await self.say(text, status=True)

    async def say_now(self, text: str) -> None:
        """A line said before the turn goes to another path: heard at once on
        either voice, and not part of this command's reply record (the local
        path's reply must still read as wholly voiced)."""
        from backend.core.supervisor.unified_voice_orchestrator import safe_say, spoken_form
        await safe_say(spoken_form(text), source=SOURCE, skip_dedup=True)

    async def stream(self, chunks: AsyncIterator[str], source: str) -> str:
        """Voice a model's stream sentence by sentence (speech_segments).
        A reply cut before any sentence of it was complete is the brain's
        failure to answer (:class:`~voice_brain_lane.BrainFault` "unfinished"):
        the caller's own fallback answers, as for any brain that could not."""
        from backend.core.speech_segments import UnfinishedReply, voice_while_writing
        guard = self.guard if self.guard else None
        before = len(guard.withheld) if guard is not None else 0
        async with self.lock:
            self.writing = True
            try:
                text = await voice_while_writing(chunks, source=source,
                                                 revise=guard.revise if guard is not None else None)
            except UnfinishedReply as unfinished:
                self.writing = False
                raise lane.BrainFault("unfinished", str(unfinished)) from unfinished
            except asyncio.CancelledError:
                # Withdrawn before it was said (the narrator's gate: the
                # answer is ready). A stop by the user is CommandInterrupted,
                # which leaves ``writing`` as it was for the interruption note.
                self.writing = False
                raise
            self.writing = False                     # reached only when it was written to its end
        if not text.strip() and guard is not None and len(guard.withheld) > before:
            # Everything written only repeated the user: said plainly instead
            # of silence -- there is nothing new to add.
            await self.say(_NOTHING_NEW)
            return _NOTHING_NEW
        if text.strip():
            self.parts.append(text.strip())
        return text

    def rewind(self) -> None:
        """Forget this turn's lines from the command's voiced record (they were
        heard; the path that answers instead owns the reply)."""
        from backend.core.command_identity import command_voiced
        record = command_voiced.get()
        if record is not None:
            del record[self._mark:]
        self.parts.clear()

    @property
    def reply(self) -> str:
        return " ".join(self.parts)

    @property
    def heard(self) -> str:
        """What the user HEARD of this turn so far -- the one ledger every
        "what were they already told" reads (the narrator, the planner, the
        summary, a task that goes on): word-precise when the voice reported
        it (``command_cancel``'s heard ledger, from a barge-in), else every
        line said to the client voice. Without a client voice nothing is
        said until the end, so what this turn will say is what counts."""
        from backend.core.command_cancel import heard_text

        if not self.client:
            return self.reply
        voiced = " ".join(" ".join((self._record or [])[self._mark:]).split())
        return heard_text(self.request_id, fallback=voiced) if self.request_id else voiced


# ---------------------------------------------------------------------------
# Spoken progress while the deep brain works
# ---------------------------------------------------------------------------

class _Narrator:
    """Turns the deep brain's events into a short spoken line -- written by the
    fast brain -- only to break a silence. Advisory: a line that cannot be
    written is skipped, never a reason for the task to fail.

    WHEN is decided by mutual silence, not a clock: a line waits until
    neither the user nor JARVIS has been audible (``voice_activity.quiet_since``
    -- the user speaking holds it off as JARVIS's own lines do) for
    :func:`progress_silence_s`: the first silence, longer by the backoff for
    each line already said, at most the ceiling. A 30-second task is the
    acknowledgement, a line or two, and the answer -- not a line every few
    seconds (2026-11-17 08:16: three "I'm now ..." lines in a row).

    The gate (:meth:`stop`): the moment the answer is ready, a line still
    waiting or still being written is withdrawn, unsaid -- the answer is never
    held behind one, and never follows a line it makes stale.

    Only what is NEW is narrated, decided by step identity (the event's
    ``key``: the step a retry retries), never by comparing strings: a thing
    starts being worked on once, and is done once. Failures and retries are
    not progress -- each is said once, in the summary -- and the deep brain's
    thinking is narrated only until the first step starts (afterwards the
    steps say what is happening, and the thinking only rehashes them). A
    digest with nothing new speaks nothing."""

    #: Events that are never progress (the summary says them, once).
    _UNSPOKEN = frozenset({"plan", "plan_done", "step_failed", "step_refused", "step_skipped",
                           "paused", "refused"})

    def __init__(self, turn: "VoiceTurn", task: str) -> None:
        self._turn = turn
        self._task = task
        self._events: Deque[str] = deque()
        self._chars = 0
        self._new = asyncio.Event()
        self._stop = asyncio.Event()
        self._last = time.monotonic()
        self._runner: Optional[asyncio.Task] = None
        self.lines = 0
        #: (kind, identity) already put in a digest.
        self._told: set = set()
        self._stepped = False

    #: What JARVIS is about to do -- the planning brain's thinking, a step
    #: starting -- is said only once the turn's gates have cleared it
    #: (``action_speech``); what HAS happened is said whenever it is new.
    _AHEAD = frozenset({"thinking", "step_started"})

    def _is_new(self, kind: str, text: str, key: str) -> bool:
        if kind in self._UNSPOKEN or not text:
            return False
        if kind.startswith("step_"):
            self._stepped = True
        if kind in self._AHEAD and self._turn.speech.state != CLEARED:
            return False
        if kind == "thinking":
            return not self._stepped
        identity = (kind, key or text)
        if identity in self._told:
            return False
        self._told.add(identity)
        return True

    def observe(self, kind: str, text: str, key: str = "") -> None:
        self._turn.note_phase(kind, text)
        if not self._is_new(kind, text, key):
            return
        entry = f"[{kind}] {text}"
        self._events.append(entry)
        self._chars += len(entry)
        limit = lane.setting_int("JARVIS_VOICE_PROGRESS_EVENT_CHARS", _PROGRESS_EVENT_CHARS, 80)
        while self._chars > limit and len(self._events) > 1:
            self._chars -= len(self._events.popleft())
        self._new.set()

    def start(self) -> None:
        if self._turn.voice.client:  # progress is for a voice that speaks as it goes
            self._runner = asyncio.ensure_future(self._run())

    async def stop(self) -> None:
        """The gate: the answer is ready. A line not yet said -- waiting for
        its silence, or still being written -- is withdrawn (its writing
        cancelled, its stream closed); nothing is said after this returns."""
        self._stop.set()
        self._new.set()
        runner, self._runner = self._runner, None
        if runner is None:
            return
        if not runner.done():
            runner.cancel()
        try:
            await runner
        except asyncio.CancelledError:
            if not runner.cancelled():
                raise                                  # this turn itself is being cancelled
            logger.debug("[TwoBrain] a progress line not yet said was withdrawn: the answer is ready")
        except Exception as exc:  # noqa: BLE001 -- includes a stop mid-line
            logger.debug("[TwoBrain] narrator ended: %s", exc)

    def _quiet_from(self) -> Optional[float]:
        """Since when nobody has been audible -- the user, or JARVIS (any line
        of any turn) -- and at the latest this narrator's own last line or its
        start (a voice surface that reports nothing still gets that); None
        while someone is audible."""
        from backend.core import voice_activity

        since = voice_activity.quiet_since()
        return None if since is None else max(since, self._last)

    async def _silence(self) -> bool:
        """Wait until nobody has been audible for this line's silence; False
        when the narrator was stopped first. Every wait is exactly what is
        left of the silence (re-read: the user may have spoken meanwhile)."""
        while not self._stop.is_set():
            needed = progress_silence_s(self.lines)
            since = self._quiet_from()
            left = needed if since is None else since + needed - time.monotonic()
            if left <= 0:
                return True
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=left)
            except asyncio.TimeoutError:
                pass
        return False

    async def _run(self) -> None:
        while not self._stop.is_set():
            await self._new.wait()
            if self._stop.is_set():
                return
            if not await self._silence():
                return  # the task finished first: the answer speaks
            if not self._events:
                self._new.clear()
                continue
            digest = "\n".join(self._events)
            self._events.clear()
            self._chars = 0
            self._new.clear()
            from backend.core import turn_epoch
            command = str(getattr(self._turn.voice, "request_id", "") or "")
            if turn_epoch.stale(command):
                # The user has moved on to a newer turn: how this one is
                # going is no longer theirs to hear (its answer still is).
                logger.info("[TwoBrain] %s: progress not narrated -- a newer turn has begun", command)
                continue
            told = self._turn.voice.heard
            try:
                await self._turn.voice.stream(self._turn.fast_text(
                    [{"role": "system", "content": _PROGRESS_SYSTEM},
                     {"role": "user", "content": f"Task: {self._task}\n"
                                                 + (f"Already told the user: {told}\n" if told else "")
                                                 + f"New events:\n{digest}"}],
                    "progress", max_tokens=lane.setting_int(
                        "JARVIS_VOICE_PROGRESS_MAX_TOKENS", 60)), source="voice_progress")
                if " ".join(self._turn.voice.heard.split()) != " ".join(told.split()):
                    self.lines += 1                  # a line was said: the next needs a longer silence
            except lane.BrainFault as fault:
                logger.info("[TwoBrain] progress line skipped (%s)", fault.kind)
            self._last = time.monotonic()


def _consume_task_result(task: "asyncio.Future[Any]") -> None:
    """Drain exception/cancellation state from a cancelled background task."""
    if task.cancelled():
        return
    try:
        task.exception()
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass


def _cancel_background_tasks(*tasks: "asyncio.Future[Any]") -> None:
    """Cancel unfinished turn-context tasks and consume their terminal state."""
    for task in tasks:
        if task is None:
            continue
        if not task.done():
            task.cancel()
        task.add_done_callback(_consume_task_result)


# ---------------------------------------------------------------------------
# One turn
# ---------------------------------------------------------------------------

class VoiceTurn:
    """One spoken turn through the two brains."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.voice = _Voice()
        #: What this turn says about its actions, held until their gates decide.
        self.speech = ActionSpeech(self.voice.say_status)
        self.decision: Optional[lane.LaneDecision] = None
        self.deep: Any = None
        self.memory = turn_memory()
        self._final: Any = None
        #: One word that the request was heard, if the answer is slow to start
        #: (``micro_ack``); pre-empted by the fast brain's first token.
        from backend.core import progress_feedback
        from backend.core.micro_ack import MicroAck
        #: The turn's one ladder of cues before its answer (``progress_feedback``):
        #: the one bound where the words were accepted, or its own.
        self.feedback = progress_feedback.current() or progress_feedback.Feedback()
        self.feedback.voice(self.voice.say_now)
        fast = lane.brain_config(lane.FAST)
        self.ack = MicroAck(text, lambda line: self.feedback.acknowledge(progress_feedback.ANTICIPATED, line),
                            model=fast.model if fast is not None else "")
        #: What the turns before this one left (read once, at the turn's start).
        self.notes = ""
        #: What stands about the user (memory's standing facts): its own tier
        #: of the prompt, ahead of the notes, because it changes only when a
        #: fact does.
        self.standing = ""
        #: What the planning brain can do now (``abilities``), read once per turn.
        self._abilities = ""
        #: Whether this turn's fast brain is offered ``app_task`` (core.direct_dispatch).
        self._direct = False
        #: The actions the fast brain may run itself this turn (``reflexes``).
        self._reflexes: Dict[str, Any] = {}
        #: The tool call this turn's work ran under, (name, arguments): kept
        #: in the conversation (``_result``'s "actions") so the next turn's
        #: fast brain sees what was CALLED, not only what was said.
        self.acted: Optional[Tuple[str, Dict[str, Any]]] = None
        #: The interruption this turn follows (``TurnMemory.interrupted_note``,
        #: read once at the turn's start): what was heard, what was left
        #: unsaid, and the task that was stopped.
        self.interrupted: Optional[_Note] = None
        #: ``TurnMemory.begun`` as this turn began (None: it has not yet).
        self._generation: Optional[int] = None
        #: What this turn's task is doing now, in words (``ActiveTurn.phase``).
        self.phase = "understanding the request"

    def note_phase(self, kind: str, text: str) -> None:
        """The deep brain reported *kind* (its events: thinking, a step
        starting or done): what the task is doing now, for a turn that
        arrives meanwhile. Never raises."""
        what = " ".join(str(text or "").split())[:160]
        if kind in ("thinking", "plan"):
            self.phase = "planning how to do it"
        elif kind == "paused":
            self.phase = "waiting for the user"
        elif what and kind in ("step_started", "step_done", "step_failed"):
            self.phase = {"step_started": "working on", "step_done": "just did",
                          "step_failed": "it did not work"}[kind] + f": {what}"

    # -- the fast brain's streams ---------------------------------------------
    async def fast_text(self, messages: List[Dict[str, Any]], caller: str, *,
                        tools: Optional[List[Dict[str, Any]]] = None,
                        max_tokens: Optional[int] = None,
                        temperature: Optional[float] = None) -> AsyncIterator[str]:
        """The fast brain's answer text as it streams; its final event (tool
        calls) is kept on ``self._final``.

        The "say" of a hand-over call (delegate / resume) is NOT spoken as it
        is written: it says what JARVIS is about to do, and the plan's gates
        (the audit, the voice check, a window's consent) have not decided
        that yet -- it goes to the turn's action speech (``action_speech``),
        said once they clear it. Spoken as written, it said "Moving TextEdit
        to my display" before JARVIS asked whether it might (2026-11-16).

        The text ends with why the model stopped (``speech_segments.Ended``,
        its finish reason): a reply cut by its token cap closes on its last
        complete sentence instead of saying the one it was writing."""
        from backend.core import progress_feedback
        from backend.core.prime_client import closing_stream
        from backend.core.speech_segments import Ended

        self._final = None
        async with closing_stream(lane.stream(
                lane.FAST, messages, decision=self.decision, caller_id=f"fast-{caller}",
                tools=tools, max_tokens=max_tokens, temperature=temperature)) as events:
            async for event in events:
                if lane.substantive(event):
                    self.ack.answered()                   # it has begun to answer: nothing is anticipated now
                    if getattr(event, "tool_call_fragment", False):
                        # Its first word is a tool call: there IS work. The
                        # turn's ladder may say so (once; "On it.").
                        progress_feedback.work_confirmed()
                if event.final:
                    self._final = event
                    yield Ended(getattr(event, "finish_reason", ""))
                elif event.content:
                    yield event.content

    def _messages(self) -> List[Dict[str, Any]]:
        from backend.core.command_identity import command_conversation
        from backend.core.host_platform import now_display

        from backend.core import prompt_layout

        # Three tiers (core.prompt_layout): who it is and what it can do;
        # what stands about the user; then everything of this moment -- the
        # clock first among it, never ahead of what a cache can hold.
        system = prompt_layout.compose(
            fast_system(self._abilities), self.standing,
            "\n\n".join(part for part in (f"It is now {now_display()}.", self.notes) if part))
        messages: List[Dict[str, Any]] = [{"role": "system", "content": system}]
        for index, turn in enumerate(command_conversation.get() or ()):
            messages.extend(history_messages(turn, index))
        messages.append({"role": "user", "content": self.text})
        return messages

    # -- the turn ----------------------------------------------------------------
    async def heard(self) -> Optional[Dict[str, Any]]:
        """The turn (:meth:`run`), with its acknowledgement armed from the
        moment its words arrive and gone the moment it ends -- however it ends."""
        from backend.core import progress_feedback
        self.ack.arm()
        try:
            with progress_feedback.bound(self.feedback):
                return await self.run()
        finally:
            self.ack.cancel()

    async def run(self) -> Optional[Dict[str, Any]]:
        from backend.core.command_cancel import CommandInterrupted, race

        # What JARVIS remembers that bears on this request (backend.core.
        # voice_memory: earlier conversations and the user's facts), recalled
        # WHILE the lane is checked -- bounded, so it never delays the turn.
        recalled = asyncio.ensure_future(self._recalled())
        # The user's displays, Spaces and windows as they ARE (backend.core.
        # desktop_truth), read alongside -- so neither brain describes a Space
        # it cannot see, nor guesses which Space anything is on.
        from backend.core.desktop_truth import desktop_notes
        desktop = asyncio.ensure_future(desktop_notes())
        from backend.core.ghost_task import bounded_lease_notes
        leases = asyncio.ensure_future(bounded_lease_notes())
        # The user's own names and terms a word of theirs may have been
        # misheard for (spoken_names), found off the loop meanwhile.
        near_names = asyncio.ensure_future(asyncio.to_thread(_heard_note, self.text))
        try:
            from backend.core import turn_trace
            async with turn_trace.span("lane_check"):
                unavailable = await race(self._unavailable())
            if unavailable is not None:
                _cancel_background_tasks(recalled, desktop, leases, near_names)
                return await self._go_local(unavailable)
            async with turn_trace.span("memory_recall"):
                self.standing, remembered = await recalled
            async with turn_trace.span("desktop_truth"):
                where = await desktop
            ghost_notes = await leases
            # The user's own earlier words, tagged as theirs, and the guard
            # that keeps them from being said back as an answer.
            from backend.core.command_identity import command_conversation
            from backend.core.conversation_grounding import EchoGuard, grounding_note, user_claims
            claims = user_claims(command_conversation.get() or (), self.text)
            self.voice.guard = EchoGuard(claims, self.text)
            try:
                misheard = await near_names
            except Exception:  # noqa: BLE001 -- no recovery note is a turn as before
                logger.debug("[TwoBrain] recognition note not built", exc_info=True)
                misheard = ""
            # How these words reached JARVIS -- heard through which microphone,
            # or typed (command_identity.channel_note): a fact of this turn.
            from backend.core.command_identity import channel_note
            self.notes = "\n\n".join(n for n in (channel_note(), self.memory.context_notes(), _ambient_notes(), where,
                                                 ghost_notes, remembered, grounding_note(claims), misheard) if n)
            self.interrupted = self.memory.interrupted_note()
            self.memory.turn_began()
            self._generation = self.memory.begun
            # Seen by a turn that arrives while this one is still deciding:
            # its words may be the rest of these (``_route_mid_task``).
            self._register()
            with action_speech_bound(self.speech):
                routed = await self._route_mid_task()
                if routed is not None:
                    return routed
                went_on = await self._go_on_after_acknowledgement()
                if went_on is not None:
                    return went_on
                return await self._converse("\n\n".join(n for n in (self.standing, self.notes) if n))
        except CommandInterrupted:
            _cancel_background_tasks(recalled, desktop, leases, near_names)
            if self.deep is not None:
                # Stopped: nothing a yes granted it can be used by what goes on
                # after (a confirm-back's grants, a combined question's receipts).
                from backend.voice.hearing_confirm import revoke
                revoke(self.deep)
            from backend.core.command_cancel import current_cancel, heard_record, heard_text
            from backend.core.command_identity import command_request_id, voiced_text
            # The command that was stopped, by the stop's own account of it.
            stopped = getattr(current_cancel(), "request_id", "") or command_request_id.get() or ""
            facts = self.deep.report.facts() if self.deep is not None else []
            # What the user HEARD (word-precise from the Mac daemon's barge-in
            # report), not every sentence that had been handed to the voice --
            # and what was left unsaid, and the task as it stood: the next
            # turn goes on from exactly here (``_amend`` / ``_go_on_after_
            # acknowledgement``) instead of planning the request again.
            heard = heard_text(stopped or None, fallback=voiced_text())
            record = heard_record(stopped or None)
            if self._generation is None or self.memory.begun == self._generation:
                self.memory.note_interrupted(
                    getattr(self.deep, "task", ""), heard, facts,
                    unsaid=record.unsaid if record is not None else "",
                    resay=record.resay if record is not None else "",
                    deep=self.deep, turn_id=stopped, complete=not self.voice.writing)
            else:
                # It took until after the user's next turn began to stop (a
                # step under way is never cut off): that turn is already
                # being answered, and a note left now would be read by the
                # one after it as if it had just been interrupted.
                logger.info("[TwoBrain] stopped after a later turn began: no interruption note is left")
            stopped_as = {"success": False, "interrupted": True, "response": heard,
                          "facts": facts, "command_type": "ACTION" if facts else "CONVERSATION",
                          "source": SOURCE}
            # What it had already done stays on the record, as for a turn
            # that ran to its end (``_result``).
            acted = self._acted()
            if acted:
                stopped_as["actions"] = acted
            return stopped_as
        except lane.BrainFault as fault:
            if self.deep is not None and self.deep.report.any_executed:
                return await self._report_after_fault(fault)
            return await self._go_local(fault)
        finally:
            _cancel_background_tasks(recalled, desktop, leases, near_names)
            self._unregister()

    def _register(self) -> "ActiveTurn":
        """This turn, among the turns under way (``running_turn``): from the
        moment its words are taken, not only once its work begins."""
        from backend.core.command_cancel import current_cancel

        active = _ACTIVE.get(id(self))
        if active is None:
            active = ActiveTurn(self, self.voice.request_id, token=current_cancel())
            _ACTIVE[id(self)] = active
        return active

    def _unregister(self) -> None:
        active = _ACTIVE.pop(id(self), None)
        if active is not None:
            active.done.set()

    async def _recalled(self) -> Tuple[str, str]:
        """Notes from memory for this request, as ``(what stands about the
        user, facts and turns from before the conversation in front of the
        brains)`` -- the command's ONE reading of memory
        (``backend.core.working_context``), which sight and every step of
        this turn read too. Never raises."""
        from backend.core import working_context
        from backend.core.command_identity import command_conversation

        times = [t.get("at") for t in command_conversation.get() or () if isinstance(t.get("at"), (int, float))]
        try:
            return await working_context.memory_parts(self.text, before=min(times) if times else None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("[TwoBrain] memory not recalled: %r", exc)
            return "", ""

    async def _unavailable(self) -> Optional[lane.BrainFault]:
        """Why the two brains cannot take this turn, or None."""
        self.decision = lane.lane_decision()
        if not self.decision.allowed:
            # Observed out of money (the economic ledger) is not "switched off".
            kind = "economic" if "unfunded" in self.decision.reason else "lane_off"
            return lane.BrainFault(kind, self.decision.reason)
        fast, deep = lane.brain_config(lane.FAST), lane.brain_config(lane.DEEP)
        if fast is None or deep is None:
            return lane.BrainFault("not_configured", "voice_fast / voice_deep")
        ok, why = lane.breaker(lane.FAST).can_execute()
        if not ok:
            return lane.BrainFault("breaker_open", why)
        try:
            missing = await lane.missing_models(lane.provider_for(self.decision), self.decision,
                                                [fast.model, deep.model])
        except Exception as exc:  # noqa: BLE001
            return lane.classify(exc)
        if missing:
            return lane.BrainFault("model_missing", missing)
        return None

    async def _go_local(self, fault: lane.BrainFault) -> None:
        """The existing local path answers; the user hears one honest line
        first (a standing reason once, until it changes)."""
        # A standing condition (switched off, out of credit, not configured,
        # breaker open, model missing) is said once until it changes; a
        # passing fault (a stall, a 5xx) every time it costs the user a turn.
        standing = fault.kind in ("lane_off", "economic", "not_configured", "breaker_open",
                                  "model_missing")
        reason = fault.kind
        self.voice.rewind()
        # Only promise the local brain when this host can reach one (the host
        # topology: J-Prime answers here or on the Engine). Otherwise saying
        # "I'll answer with my local one" would be a line about something
        # that cannot happen.
        from backend.core.ouroboros.governance.provider_topology import local_lane_available
        if not local_lane_available():
            logger.info("[TwoBrain] no brain can take the turn: %s (%s); no local lane on this host",
                        fault.kind, fault.detail)
            await self.voice.say_now(fault.spoken_without_local)
            self.memory.said_reason = ""
            return self._result(success=False, command_type="CONVERSATION")
        logger.info("[TwoBrain] turn goes to the local path: %s (%s)", fault.kind, fault.detail)
        if not standing or self.memory.said_reason != reason:
            await self.voice.say_now(fault.spoken)
        self.memory.said_reason = reason if standing else ""
        return None

    async def _converse(self, notes: str) -> Dict[str, Any]:
        paused = self.memory.paused_task()
        from backend.core.ghost_task import waiting_task
        # A question about moving a window keeps the work that asked it, even
        # when a turn about something else has taken the paused slot since:
        # the user's words are judged as its answer first.
        waiting = paused if paused is not None else waiting_task()
        if waiting is not None:
            answered = await self._answer_waiting(waiting)
            if answered is not None:
                return answered
        try:
            from backend.core import turn_trace
            async with turn_trace.span("abilities"):
                self._abilities = await abilities()
        except Exception as exc:  # noqa: BLE001 -- the turn goes on; it says what it cannot list
            logger.warning("[TwoBrain] abilities unavailable: %s: %s", type(exc).__name__, exc)
            self._abilities = ""
        try:
            self._reflexes = await reflexes()
        except Exception as exc:  # noqa: BLE001 -- without its own actions it delegates
            logger.warning("[TwoBrain] reflex actions unavailable: %s: %s", type(exc).__name__, exc)
            self._reflexes = {}
        # The fast brain is offered exactly these: delegate (and resume), and
        # its reflexes. Anything else it names does not run.
        amendable = self.interrupted.deep if self.interrupted is not None and paused is None else None
        # Those every turn offers first; a task to resume or amend (whose own
        # text is in its tool) after them: tools are the first bytes of the
        # prompt a provider caches (core.prompt_layout).
        from backend.core import prompt_layout
        from backend.core import direct_dispatch
        try:
            self._direct = await direct_app_offered()
        except Exception as exc:  # noqa: BLE001 -- not offered: such a task is planned, as before
            logger.warning("[TwoBrain] direct app dispatch unavailable: %s: %s", type(exc).__name__, exc)
            self._direct = False
        tools = prompt_layout.stable_first(
            [delegate_tool(self._abilities)] + ([direct_dispatch.tool()] if self._direct else [])
            + [reflex_tool(n, c) for n, c in sorted(self._reflexes.items())],
            ([resume_tool()] if paused is not None else [])
            + ([amend_tool(amendable.task)] if amendable is not None else []))
        text = await self.voice.stream(self.fast_text(self._messages(), "turn", tools=tools),
                                       source="voice_fast_brain")
        final = self._final
        self.memory.said_reason = ""
        calls = list(getattr(final, "tool_calls", ()) or ())
        if not calls:
            return self._result(success=True, command_type="CONVERSATION")
        handover = [c for c in calls if c.name in (DELEGATE, RESUME, AMEND)]
        if not handover:
            if len(calls) == 1 and calls[0].name in self._reflexes:
                return await self._reflex(calls[0], text, paused, notes)
            if len(calls) == 1 and calls[0].name == direct_dispatch.TOOL and self._direct:
                return await self._direct_app(calls[0], text, paused, notes)
            # Several actions at once (a compound request), or one it was not
            # offered: the WHOLE request is planned, before anything runs.
            logger.info("[TwoBrain] %s from the fast brain: the whole request goes to the planner",
                        f"{len(calls)} actions" if len(calls) > 1 else f"unoffered action {calls[0].name!r}")
            return await self._hand_over(self.text, "", text, paused, notes)
        call = handover[0]
        try:
            args = call.parsed_arguments()
        except ValueError as exc:
            raise lane.BrainFault("invalid_tool_args", str(exc))
        say = str(args.get("say") or "").strip()
        if call.name == RESUME and paused is not None:
            if not text.strip():
                await self.speech.ahead(say)
            # The user's words this turn answer any consent question waiting
            # (judged, grounded): only a yes grants the held step its move.
            from backend.core.ghost_task import record_replies
            await record_replies(self.text)
            self.memory.paused = None
            self.deep = paused
            paused.on_event = None
            self.acted = (DELEGATE, {"task": paused.task})
            return await self._work(resume=True)
        if call.name == AMEND and amendable is not None:
            change = str(args.get("change") or "").strip() or self.text
            if not text.strip():
                await self.speech.ahead(say)
            return await self._go_on(amendable, change, how="redirected by the user's new words")
        if call.name != DELEGATE or not str(args.get("task") or "").strip():
            raise lane.BrainFault("invalid_tool_args", f"{call.name}: {sorted(args)}")
        return await self._hand_over(str(args["task"]).strip(), say, text, paused, notes)

    # -- words said while another turn's task runs ------------------------------
    async def _route_mid_task(self) -> Optional[Dict[str, Any]]:
        """These words came while another turn's task is still running. They
        are judged against that task (``intent_audit.mid_task_intent``: its
        goal, what it is doing now, what the user heard of it), and:

        * a BACKCHANNEL is absorbed -- nothing is said, the task goes on;
        * a CANCEL stops the task (cooperatively) and says how far it got;
        * an AMEND stops it where it is and takes it up here, changed
          (``_go_on``: the existing amend path -- nothing done is redone);
        * anything else is a request of its own, answered with the running
          task in view (``ActiveTurn.note``) -- None: the turn goes on.

        A task already being stopped (a barge-in) is the interruption's to
        answer: None. NEVER decides on a fault: a judgement that cannot be
        made is a request of its own."""
        active = running_turn(other_than=self)
        if active is None:
            return None
        from backend.core import intent_audit, turn_trace

        async with turn_trace.span("mid_task_intent"):
            judged = await intent_audit.mid_task_intent(self.text, goal=active.goal, phase=active.phase,
                                                        heard=active.heard)
        logger.info("[TwoBrain] said while %r ran: %s (%s)", active.goal[:60], judged.kind, judged.reason[:80])
        if judged.kind == intent_audit.BACKCHANNEL:
            from backend.core.console_view import narrate
            narrate(f"heard you following along: “{self.text}”", "heard")
            result = self._result(success=True, command_type="CONVERSATION")
            result["absorbed"] = True
            return result
        if judged.kind == intent_audit.CANCEL:
            deep, told = active.turn.deep, active.heard
            if not active.ask_to_stop(REASON_CANCELLED):
                return self._ended_meanwhile(active)        # it had ended: the words are a request now
            # Said as soon as the stop is asked for: a step under way ends at
            # its next safe point, which may be seconds away (2026-11-25 22:30:
            # "cancel" was answered 9 s later, after an app's cold launch and
            # placement finished). What it got done is said once it has ended.
            await self.voice.say(judged.say or _STOPPING_SAID)
            await active.stopped()
            if deep is None or not deep.report.any_executed:
                return self._result(success=True, command_type="CONVERSATION")
            from backend.core.voice_deep_brain import DeepOutcome
            self.deep = deep
            await self._summarise(DeepOutcome("stopped", detail="the user asked to stop it"),
                                  told=" ".join((told + " " + self.voice.heard).split()))
            return self._result(success=True)
        if judged.kind == intent_audit.AMEND:
            told, turn_id, earlier = active.heard, active.request_id, active.turn.text
            deciding = active.deciding
            if judged.say and not deciding:
                await self.speech.ahead(judged.say)
            if not await active.stop(REASON_JOINED if deciding else REASON_AMENDED):
                return self._ended_meanwhile(active)        # it had ended: the words are a request now
            deep = active.turn.deep                         # (it may have begun its work meanwhile)
            if deep is not None and not getattr(deep, "finished", True):
                return await self._go_on(deep, judged.change or self.text, how="changed by the user while it ran",
                                         heard=told, turn_id=turn_id)
            if deep is None:
                # It was still deciding -- nothing done for it: these words are
                # the rest of it, and this turn answers the whole (the user's
                # own words, both utterances, as said).
                await self._join(earlier, turn_id)
                return None
            return self._ended_meanwhile(active)            # nothing left running to change
        self.notes = "\n\n".join(n for n in (self.notes, active.note()) if n)
        return None

    async def _join(self, earlier: str, turn_id: str) -> None:
        """This turn takes the words of the earlier turn it continues: the
        request is both utterances, said one after the other -- the user
        paused, and the end of their speech was taken for the end of what
        they meant (2026-11-24 22:03: "... work out a hundred and twenty eight
        times" / "four six"). The command's words (``command_words``, which
        every check of what the user said reads) and the guards built from
        them are those of the whole."""
        from backend.core import turn_trace
        from backend.core.command_identity import command_conversation, command_words
        from backend.core.conversation_grounding import EchoGuard, user_claims

        joined = " ".join(f"{earlier} {self.text}".split())
        logger.info("[TwoBrain] %r continues the words of the turn still deciding: %r", self.text, joined)
        self.text = joined
        command_words.set(joined)
        self.voice.guard = EchoGuard(user_claims(command_conversation.get() or (), joined), joined)
        try:
            misheard = await asyncio.to_thread(_heard_note, joined)
        except Exception:  # noqa: BLE001 -- no recovery note is a turn as before
            misheard = ""
        if misheard:
            self.notes = "\n\n".join(n for n in (self.notes, misheard) if n)
        turn_trace.continues(turn_id, how="the rest of the user's words")

    def _ended_meanwhile(self, active: "ActiveTurn") -> None:
        """The task ended before these words could stop or change it: they
        are answered as a request, with it in view. None: the turn goes on."""
        self.notes = "\n\n".join(n for n in (self.notes, active.note(ended=True)) if n)
        return None

    # -- going on from an interruption ------------------------------------------
    async def _go_on(self, deep: Any, change: str, *, how: str, heard: Optional[str] = None,
                     turn_id: Optional[str] = None) -> Dict[str, Any]:
        """The interrupted task goes on in this turn -- its plan and every
        step's outcome as they stood, with the interruption added as what
        happened next (``DeepTask.redirect``). No new plan is made from the
        task's description: the planner changes only what *change* changes.

        *heard* / *turn_id*: what the user had heard of it and the turn it
        ran in, when it is taken over while it ran (``_route_mid_task``);
        by default, the interruption note's."""
        from backend.core import turn_trace

        note = self.interrupted
        deep.redirect(change, heard=heard if heard is not None else (note.voiced if note else ""),
                      unsaid=note.unsaid if note and heard is None else "",
                      told=lambda: self.voice.heard)
        turn_trace.continues(turn_id if turn_id is not None else (note.turn_id if note else ""), how=how)
        logger.info("[TwoBrain] the interrupted task goes on (%s, goal r%d): %s", how, deep.goal.revision,
                    deep.goal.text[-80:])
        self.deep = deep
        deep.prefetch_identity()
        # In the conversation it reads as what it is: the same delegated task, changed.
        self.acted = (DELEGATE, {"task": deep.goal.text})
        return await self._work(resume=False)

    async def _go_on_after_acknowledgement(self) -> Optional[Dict[str, Any]]:
        """This turn's words only acknowledged ("uh-huh") and yet stopped
        JARVIS (the daemon stops him on the signal, before any word exists):
        the user asked for nothing, so JARVIS goes on with what was cut --
        the task carries on from where it stopped, or the rest of the reply
        is said (from the start of the sentence it was cut in). None: this is
        not such a turn, or nothing was left to go on with -- the brains take
        the words as they come."""
        from backend.core import turn_trace
        from backend.core.command_identity import command_utterance

        note = self.interrupted
        stopped = getattr(command_utterance.get(), "acknowledges", "")
        if note is None or not stopped or note.turn_id != stopped:
            return None
        if note.deep is not None and not note.deep.finished:
            return await self._go_on(note.deep, "", how="resumed after an acknowledgement")
        if not note.resay.strip():
            return None
        turn_trace.continues(note.turn_id, how="the rest of the reply, after an acknowledgement")
        if note.complete:
            # Written to its end before it was cut: what was left is said as
            # it was written. No model is asked to write it again.
            await self.voice.say(note.resay)
            return self._result(success=True, command_type="CONVERSATION")
        # Cut while it was still being written: the fast brain finishes it,
        # told what was heard and what it had got to -- at a low temperature,
        # to say what it was saying rather than something new.
        try:
            await self.voice.stream(self.fast_text(
                [{"role": "system", "content": _CONTINUE_SYSTEM},
                 {"role": "user", "content": json.dumps({
                     "they_heard": note.voiced, "you_had_written": note.resay, "they_said": self.text,
                     "you_were_answering": self._asked_before()}, ensure_ascii=False)}],
                "continue", temperature=continuation_temperature()), source="voice_continue")
        except lane.BrainFault as fault:
            logger.info("[TwoBrain] the reply could not be finished by the fast brain (%s); saying what "
                        "was written", fault.kind)
            await self.voice.say(note.resay)
        return self._result(success=True, command_type="CONVERSATION")

    @staticmethod
    def _asked_before() -> str:
        """The user's request the interrupted reply was answering (the last
        thing they said before this turn)."""
        from backend.core.command_identity import command_conversation
        for turn in reversed(list(command_conversation.get() or ())):
            if turn.get("role") == "user" and str(turn.get("content") or "").strip():
                return str(turn["content"]).strip()
        return ""

    async def _answer_waiting(self, paused: Any) -> Optional[Dict[str, Any]]:
        """A task waits on the user's yes or no to move a window: their words
        are judged as the answer FIRST (``ghost_task.record_replies``:
        grounded, quoted) -- before any brain reads them as a new request.
        A yes or no: the task goes on with it (only a yes moves the window).
        A hold ("wait, hold on"): the question stays open, its window begun
        again, and JARVIS says it will wait -- 2026-11-16 08:20, "wait wait
        wait hold on jarvis" was planned as the move again, asked for a code,
        and ran out into a refusal. Anything else: None -- the brains take it."""
        from backend.core.ghost_task import WAIT_HOLD, awaiting, record_replies

        if not awaiting():
            return None
        changed = await record_replies(self.text)
        if not changed:
            return None
        # The work the answered question belongs to (it may not be the one in
        # the paused slot: something else was asked in between).
        paused = next((r.task for r in changed if r.task is not None), paused)
        if all(r.state == WAIT_HOLD for r in changed):
            if self.memory.paused_task() in (None, paused):
                self.memory.paused = (paused, time.monotonic())    # waits on, from now
            await self.voice.say(_HOLD_SAID)
            return self._result(success=False, pending=True)
        if self.memory.paused_task() is paused:
            self.memory.paused = None                           # another paused task stays where it is
        self.deep = paused
        paused.on_event = None
        self.acted = (DELEGATE, {"task": paused.task})          # as a resume_task call records it
        return await self._work(resume=True)

    async def _hand_over(self, task: str, say: str, text: str, paused: Any, notes: str) -> Dict[str, Any]:
        """The planning brain carries out *task*."""
        self.acted = (DELEGATE, {"task": task, **({"say": say} if say else {})})
        if not text.strip():
            await self.speech.ahead(say)
        if paused is not None:  # a new request supersedes the one waiting
            self.memory.paused = None
        from backend.core.voice_deep_brain import DeepTask
        self.deep = DeepTask(task, decision=self.decision, notes=notes, told=lambda: self.voice.heard)
        self.deep.prefetch_identity()
        return await self._work(resume=False)

    async def _reflex(self, call: Any, text: str, paused: Any, notes: str) -> Dict[str, Any]:
        """Run ONE action the fast brain chose itself, then say how it went --
        no planning call. Through the planner's own step pipeline
        (``DeepTask.run_single``): contract, voice check, orchestrator,
        postcondition, report. A call that must be planned instead (a command
        that is not read-only, arguments that do not fit) hands the WHOLE
        request over before anything ran."""
        from backend.core import turn_trace
        from backend.core.voice_deep_brain import DeepTask

        try:
            args = call.parsed_arguments()
        except ValueError as exc:
            raise lane.BrainFault("invalid_tool_args", str(exc))
        problem = reflex_problem(call.name, args)
        if problem:
            logger.info("[TwoBrain] %s planned instead: %s", call.name, problem)
            return await self._hand_over(self.text, "", text, paused, notes)
        if paused is not None:
            self.memory.paused = None
        deep = DeepTask(self.text, decision=self.decision, notes=notes, told=lambda: self.voice.heard)
        deep.prefetch_identity()
        async with turn_trace.span(f"reflex.{call.name}"):
            outcome = await deep.run_single(call.name, args)
        if outcome.status == "rejected":
            logger.info("[TwoBrain] %s did not fit (%s): planned instead", call.name, outcome.detail)
            return await self._hand_over(self.text, "", text, paused, notes)
        self.deep = deep
        self.acted = (call.name, dict(args))
        return await self._tell_single(deep, call.name, outcome)

    async def _direct_app(self, call: Any, text: str, paused: Any, notes: str) -> Dict[str, Any]:
        """Carry out ONE task inside ONE app the fast brain dispatched itself
        (``core.direct_dispatch``) -- no planning call, no judging call --
        through the planner's own step pipeline, held in code to the effect
        it claimed. Planned instead, whole, before anything ran, when the
        dispatch is not exactly its typed shape or claims (or names) anything
        that is judged first; and handed to the planner mid-way, with what
        was done, when the hands stop at such an operation or find the goal
        needs more than this one app."""
        from backend.core import direct_dispatch, turn_trace
        from backend.core.voice_deep_brain import DeepTask

        try:
            dispatch = direct_dispatch.DirectAppDispatch.parse(call.parsed_arguments())
            problem = dispatch.problem(self.text)
        except ValueError as exc:
            dispatch, problem = None, f"it is not a dispatch ({exc})"
        if dispatch is None or problem:
            logger.info("[TwoBrain] an app task is planned instead: %s", problem)
            return await self._hand_over(self.text, dispatch.say if dispatch else "", text, paused, notes)
        if not text.strip():
            await self.speech.ahead(dispatch.say)
        if paused is not None:
            self.memory.paused = None
        with direct_dispatch.scope(dispatch.effect) as bound:
            deep = DeepTask(self.text, decision=self.decision, notes=notes, told=lambda: self.voice.heard)
            deep.prefetch_identity()
            async with turn_trace.span("direct.app_task", effect=dispatch.effect):
                outcome = await deep.run_single(direct_dispatch.CAPABILITY,
                                                {"app_name": dispatch.app_name, "goal": dispatch.goal})
            asked = deep.report.asked_to_be_planned()
            if outcome.status == "rejected" or asked is not None:
                # The planner's now: judged and asked about like any plan (no
                # ceiling), with the ledger of what the hands did -- nothing
                # done for good is done again.
                why = asked.needs_plan if asked is not None else outcome.detail
                bound.lift(why, asked.did if asked is not None else [])
                logger.info("[TwoBrain] the app task goes to the planner (%s): %d operation(s) kept",
                            why, len(bound.done))
                done = ("\n\nAlready done inside " + dispatch.app_name + " for this request (kept: do not do "
                        "it again):\n" + "\n".join(f"- {step}" for step in bound.done)) if bound.done else ""
                return await self._hand_over(self.text, "", self.voice.heard or text, paused, notes + done)
            self.deep = deep
            self.acted = (direct_dispatch.TOOL, {"app_name": dispatch.app_name, "goal": dispatch.goal,
                                                 "effect": dispatch.effect})
            return await self._tell_single(deep, direct_dispatch.CAPABILITY, outcome)

    async def _tell_single(self, deep: Any, action: str, outcome: Any) -> Dict[str, Any]:
        """How the ONE step this turn ran went, said: the step's own words
        when they may be said as they are (``step_speech``: its typed
        contract, scrubbed -- no model asked), else the fast brain's."""
        if outcome.status == "fault":
            raise outcome.fault or lane.BrainFault("unreachable", outcome.detail)
        if outcome.status == "paused":
            self._pause(deep)
            await self.voice.say(outcome.spoken)
            return self._result(success=False, pending=True)
        if outcome.status == "refused":
            return await self._refused(outcome)
        if outcome.status == "done" and await self._say_its_own_words(deep):
            return self._result(success=True)
        from backend.core.own_hardware import own_hardware_notes
        body = {"request": self.text, "action": action, "outcome": outcome.status,
                "result": deep.report.for_model(["s1"]), "about_jarvis": own_hardware_notes()}
        if self.voice.heard:
            body["already_told"] = self.voice.heard
        try:
            await self.voice.stream(self.fast_text(
                [{"role": "system", "content": _REFLEX_SYSTEM},
                 {"role": "user", "content": json.dumps(body, ensure_ascii=False)}], "reflex"),
                source="voice_reflex")
        except lane.BrainFault as fault:
            logger.info("[TwoBrain] reflex answer failed (%s); saying the facts", fault.kind)
            await self.voice.say(" ".join(deep.report.outcome(spoken=True)) or "I couldn't complete that.")
        return self._result(success=outcome.status == "done" and not deep.report.any_failed)

    async def _say_its_own_words(self, deep: Any) -> bool:
        """Say the one step's own words as they are, when they may be
        (``ChainReport.said_by_its_one_step``): True when said -- no model
        is then asked to say it again. Counted with the paid calls not made
        (``spend_ledger.note_local``)."""
        line = deep.report.said_by_its_one_step()        # (one step, done: nothing failed, nothing else to work in)
        if not line:
            return False
        await self.voice.say(line)
        try:
            from backend.core import spend_ledger
            await spend_ledger.note_local("local_tool", f"{lane.FAST}:summary")
        except Exception:  # noqa: BLE001 -- a lost count never costs an answer
            logger.debug("[TwoBrain] a summary not asked for was not counted", exc_info=True)
        return True

    async def _refused(self, outcome: Any) -> Dict[str, Any]:
        """A step was refused by decision (``backend.core.refusal``): the
        refusal's own words are said -- as written, scrubbed, at once, with no
        model in between -- and the turn ends there. Nothing is kept to
        resume: the user's answer is a new request, said whole."""
        logger.info("[TwoBrain] the task ended on a refusal (%s): said, not planned again", outcome.detail)
        await self.voice.say(outcome.spoken)
        return self._result(success=False)

    def _pause(self, deep: Any) -> None:
        """*deep* waits on the user: in the paused slot, and with every
        window-move question it asked (``ghost_task.attach_task``)."""
        from backend.core.ghost_task import attach_task

        self.memory.paused = (deep, time.monotonic())
        attach_task(deep)

    async def _work(self, *, resume: bool) -> Dict[str, Any]:
        ok, why = lane.breaker(lane.DEEP).can_execute()
        if not ok:
            raise lane.BrainFault("breaker_open", why)
        deep = self.deep
        deep.decision = self.decision
        from backend.core.command_cancel import current_cancel

        active = self._register()
        active.working, active.token = True, current_cancel()
        try:
            return await self._work_on(deep, resume=resume)
        finally:
            # Ended -- done, paused, faulted or stopped: a turn waiting to take
            # its task up (an amendment) may now.
            self._unregister()

    async def _work_on(self, deep: Any, *, resume: bool) -> Dict[str, Any]:
        narrator = _Narrator(self, deep.task)
        deep.on_event = narrator.observe
        narrator.start()
        try:
            outcome = await (deep.resume() if resume else deep.run())
        finally:
            await narrator.stop()
            deep.on_event = None
        self.phase = "telling the user how it went"
        if outcome.status == "fault":
            raise outcome.fault or lane.BrainFault("unreachable", outcome.detail)
        if outcome.status == "bound" and not deep.report.any_executed:
            # A limit reached before anything was done: the local path tries.
            raise lane.BrainFault("budget", outcome.detail)
        if outcome.status == "paused":
            self._pause(deep)
            await self.voice.say(outcome.spoken)
            return self._result(success=False, pending=True)
        if outcome.status == "refused":
            return await self._refused(outcome)
        if outcome.status in ("done", "failed") and outcome.answer.strip():
            # The planner's last reply is written to be said (it saw every
            # outcome, and what was already said): said as it is. Rewriting it
            # through the fast brain was a second model call after every
            # task -- and the source of the answer said twice (2026-11-12).
            # A FAILED task too: its planner saw what failed AND what was then
            # done instead. 2026-11-13 10:21, the fast brain rewrote a failed
            # task from the report into "the request was logged as failed even
            # though the search did go through".
            await self.voice.say(outcome.answer)
        else:
            await self._summarise(outcome)
        return self._result(success=outcome.status == "done" and not deep.report.any_failed)

    async def _summarise(self, outcome: Any, *, told: Optional[str] = None) -> None:
        """The fast brain says how it went, from the report alone; if it
        cannot, the report's own facts are said. *told*: what the user has
        already heard of it (default: this turn's ledger, ``_Voice.heard``) --
        said again it is repetition; a fact they did not hear is told."""
        deep = self.deep
        if (outcome.status == "done" and not outcome.answer and not outcome.detail
                and await self._say_its_own_words(deep)):
            return                                       # one verified step, in its own words: no model asked
        # The outcome once per thing attempted (ChainReport.outcome), not the
        # per-attempt record: "Did not work" five times over was the summary's
        # input, and it came back out as a list of retries.
        facts = deep.report.outcome()
        body = {"request": deep.task, "outcome": outcome.status, "facts": facts}
        from backend.core.own_hardware import own_hardware_notes
        about = own_hardware_notes()
        if about:
            body["about_jarvis"] = about
        heard = self.voice.heard if told is None else told
        if heard:
            body["already_told"] = heard
        if outcome.answer:
            body["planner_notes"] = outcome.answer
        if outcome.detail:
            body["limit"] = outcome.detail
        try:
            await self.voice.stream(self.fast_text(
                [{"role": "system", "content": _SUMMARY_SYSTEM},
                 {"role": "user", "content": json.dumps(body, ensure_ascii=False)}],
                "summary"), source="voice_summary")
        except lane.BrainFault as fault:
            logger.info("[TwoBrain] summary by the fast brain failed (%s); saying the facts",
                        fault.kind)
            await self.voice.say(spoken_facts(deep.report.outcome(spoken=True)) or "I couldn't complete that.")

    async def _report_after_fault(self, fault: lane.BrainFault) -> Dict[str, Any]:
        """A brain failed after steps had run: never redone elsewhere -- what
        ran is said, and that the rest could not be finished."""
        facts = spoken_facts(self.deep.report.outcome(spoken=True))
        await self.voice.say(" ".join(f for f in (facts, "I couldn't finish the rest: my cloud brain "
                                                         "stopped responding.") if f))
        return self._result(success=False)

    def _result(self, *, success: bool, command_type: str = "", pending: bool = False) -> Dict[str, Any]:
        # What this turn adds: a step an earlier turn of the task reported is not reported again.
        facts = self.deep.report.turn_facts() if self.deep is not None else []
        acted = self.deep is not None and self.deep.report.any_executed
        result = {"success": success, "response": self.voice.reply, "facts": facts,
                  "command_type": command_type or ("ACTION" if acted else "QUERY"),
                  "source": SOURCE}
        acted = self._acted(pending=pending)
        if acted:
            result["actions"] = acted
        if pending:
            result["pending"] = True
        return result

    def _acted(self, *, pending: bool = False) -> List[Dict[str, Any]]:
        """The call this turn ran under and what it returned -- as the turn
        record keeps it, whether the turn ended or was stopped."""
        if self.acted is None:
            return []
        name, arguments = self.acted
        outcome = self.deep.report.outcome() if self.deep is not None else []
        return [{"name": name, "arguments": arguments,
                 "outcome": outcome or (["Waiting: " + _PENDING_NOTE] if pending else ["Nothing ran."])}]


_PENDING_NOTE = "the task is paused until the user answers"
#: Said when everything the fast brain wrote only repeated the user's own words.
_NOTHING_NEW = "I don't have anything to add beyond what you've already said."
#: Said when the user asks JARVIS to wait on a question it asked.
_HOLD_SAID = "Okay, I'll wait. Tell me yes or no when you're ready."
#: Said the moment a running task is asked to stop at the user's word --
#: before its step under way ends; what it got done is said once it has.
_STOPPING_SAID = "Okay, stopping."


#: Said after the facts that fitted, when some were left out.
_MORE_UNSAID = "There's more I couldn't put into words just now."
#: Said when there were facts but none could be said as they were written.
_NONE_SAYABLE = "I did part of that, but I couldn't put the result into words just now."


def spoken_facts(facts: Sequence[str]) -> str:
    """What a turn says of its outcome when no model can put it into words
    (the summary call was refused or failed): the report's own facts, only
    those that may be SAID as written (``step_speech.sayable``: scrubbed, no
    markup or records, a sentence), in order, while together they stay within
    the bound one spoken line has (``step_speech.max_chars``) -- then, if any
    were left out, that there is more. Never the raw record. 2026-11-25 22:26:
    a refused summary read the steps' raw results aloud for 65 seconds until
    the user talked over it. "" when there were no facts."""
    from backend.core import step_speech

    facts = [str(f) for f in facts if str(f or "").strip()]
    if not facts:
        return ""
    bound = step_speech.max_chars()
    said: List[str] = []
    left_out = False
    for fact in facts:
        line = step_speech.sayable(fact)
        if not line or len(" ".join(said + [line])) > bound:
            left_out = True
            continue
        said.append(line)
    if not said:
        return _NONE_SAYABLE
    return " ".join(said + ([_MORE_UNSAID] if left_out else []))


def history_messages(turn: Dict[str, Any], index: int) -> List[Dict[str, Any]]:
    """One turn of the conversation as the fast brain is shown it.

    A JARVIS turn that ACTED is shown as what happened: its tool call, the
    call's outcome, then what was said -- the shape a turn of the fast brain's
    own takes. Shown as prose alone (2026-11-13 10:28, 10:29), the earlier
    turns read as "asked to open apps -> answered with how the opening went",
    and twice the fast brain answered that way, calling nothing: "Opening all
    three now ... the App Store is open ..." -- an outcome copied from the turn
    before, for an action never taken. With the calls in the exchange, acting
    is a call, and an outcome is something a call returned."""
    content = str(turn.get("content", "")).strip()
    if turn.get("role") == "user":
        return [{"role": "user", "content": content}] if content else []
    messages: List[Dict[str, Any]] = []
    actions = [a for a in turn.get("actions") or () if isinstance(a, dict) and a.get("name")]
    if actions:
        ids = [f"turn{index}-call{n}" for n in range(len(actions))]
        messages.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": call_id, "type": "function",
             "function": {"name": str(a["name"]),
                          "arguments": json.dumps(a.get("arguments") or {}, ensure_ascii=False)}}
            for call_id, a in zip(ids, actions)]})
        for call_id, a in zip(ids, actions):
            outcome = a.get("outcome") or []
            lines = outcome if isinstance(outcome, (list, tuple)) else [outcome]
            messages.append({"role": "tool", "tool_call_id": call_id,
                             "content": "\n".join(str(x) for x in lines) or "Nothing ran."})
    if content:
        messages.append({"role": "assistant", "content": content})
    return messages


def _heard_note(text: str) -> str:
    """The note for a turn whose words may hold a misheard name or term: the
    user's own phrases near them, from the recogniser's vocabulary
    (``asr_context.current_phrases``; ``spoken_names.recovery_note``). Runs
    off the loop. Never raises."""
    try:
        from backend.core.spoken_names import recovery_note
        from backend.voice.asr_context import current_phrases

        return recovery_note(text, current_phrases())
    except Exception as exc:  # noqa: BLE001 -- a turn never fails on its context
        logger.debug("[TwoBrain] no recognition note: %r", exc)
        return ""


def _ambient_notes() -> str:
    """What the user is doing on the Mac (backend.core.ambient_context),
    following the desktop from the first turn on. Never raises."""
    try:
        from backend.core.ambient_context import get_ambient_context

        ambient = get_ambient_context()
        ambient.start()
        return ambient.notes()
    except Exception as exc:  # noqa: BLE001 -- a turn never fails on its context
        logger.debug("[TwoBrain] no ambient context: %r", exc)
        return ""


async def warm() -> None:
    """Prepare what the first two-brain turn would otherwise build while the
    user waits: the planner's list of abilities (it imports the agents) and
    DoubleWord's model catalog the turn checks its models against. Only when
    the two brains could take a turn. NEVER raises."""
    if not lane.two_brain_enabled():
        return
    _ambient_notes()        # the timeline starts now, not at the first turn
    try:
        await abilities()
        await reflexes()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[TwoBrain] abilities not warmed: %s", exc)
    # What tells a request that will take a while from one answered at once
    # (``turn_kind``): read and learned now, from the contracts of the agents
    # just imported and the turns already kept, so a live turn only ever
    # looks its answer up. Only when something will ask it.
    try:
        from backend.core import micro_ack, turn_kind
        if micro_ack.policy().enabled:
            await turn_kind.warm()
    except Exception as exc:  # noqa: BLE001 -- not warmed: nothing is acknowledged
        logger.debug("[TwoBrain] turn kind not warmed: %s", exc)
    try:
        decision = lane.lane_decision()
        fast, deep = lane.brain_config(lane.FAST), lane.brain_config(lane.DEEP)
        if decision.allowed and fast is not None and deep is not None:
            await lane.missing_models(lane.provider_for(decision), decision, [fast.model, deep.model])
    except Exception as exc:  # noqa: BLE001 -- the turn checks again, and says why
        logger.debug("[TwoBrain] model catalog not warmed: %s", exc)


async def run_voice_turn(command_text: str) -> Optional[Dict[str, Any]]:
    """The command's result from the two brains, or None: the existing path
    answers (the loop is off, the command was typed, or the lane cannot
    serve -- said honestly)."""
    if not lane.two_brain_enabled():
        return None
    from backend.core.command_identity import command_utterance

    utterance = command_utterance.get()
    if utterance is None or not getattr(utterance, "spoken", False):
        return None
    return await VoiceTurn(command_text).heard()


__all__ = ["AMEND", "SAY_DESCRIPTION", "TurnMemory", "VoiceTurn", "amend_tool", "continuation_temperature", "delegate_tool",
           "progress_interval_s",
           "reset_turn_memory", "resume_tool", "run_voice_turn", "turn_memory", "warm"]
