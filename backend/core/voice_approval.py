"""
voice_approval - approve a dangerous action by voice: JARVIS says a code, the owner says it back.

WHY
---
A RED or destructive command JARVIS wants to run waits for the operator's
approval (``agentic_safety_gate``; policy 2026-11-10). The only channels were
the CLI and Discord, so at the Mac, talking to JARVIS, the user had to reach
for a phone to answer it. The operator's decision (2026-11-11): approve by
voice, with a spoken challenge.

HOW
---
This is an :class:`~backend.core.ouroboros.governance.approval_provider.ApprovalProvider`
-- the protocol the gate already asks -- so nothing about WHEN approval is
needed changes; only how it is given.

* **Asked where the user is listening**: on the host's own voice surface
  (``voice_surface``: the Mac audio daemon), so its echo canceller hears the
  prompt as its own voice. JARVIS says what it wants to do, why it is
  dangerous, and a fresh random code (``secrets``).
* **Answered by the next spoken turn**: the provider is one of the voice
  loop's session takers (``mac_voice_loop.VoiceLoop._session_takers``, as
  voiceprint enrollment is) -- while a prompt is open, what the user says is
  the answer, not a command, and needs no wake word.
* **Approved only by both**: the code, said back exactly, AND the owner's
  voice, verified by the voice gate (``voice_gate.VoiceGate.admit``) at
  ``JARVIS_VOICE_APPROVAL_ASSURANCE`` -- enforced for this purpose whatever
  the gate's own mode. "Cancel" refuses; a wrong code counts against
  ``JARVIS_VOICE_APPROVAL_MAX_ATTEMPTS``; silence expires. NEVER an
  automatic approval.
* **Only an answer is judged** (:func:`classify`). A turn is judged against
  the code only when the code was HEARD: a barge-in that stopped every prompt
  before the code was said (``command_cancel.heard_text`` -- what the user
  heard, word-precise) leaves the user nothing to say back, so the code is
  said again and no attempt is spent. A turn with JARVIS's own voice in it
  (``Utterance.contaminated``) is neither an answer nor a refusal -- it may
  be the prompt's own echo, which ends "say cancel" -- and is not answered
  aloud either, so an echo cannot feed itself. Only a turn that tries a code
  (it carries digits) spends an attempt; one without any ("yeah, go ahead")
  is told the code again. 2026-11-15 08:34: a prompt cut off by a barge-in,
  then "yeah yeah jarvis" counted as a wrong code, refused the send.
* **"Wait, hold on" holds it** (the WAIT_HOLD state): a turn that is not
  the code and not a refusal is judged (``intent_audit.consent_reply``,
  quoted, code-checked); a HOLD begins the prompt's time limit again from
  then -- at most the conversation's own window from when it was first asked
  (``command_identity.conversation_window_s``) -- and JARVIS says it will
  wait. 2026-11-16 08:21: "hold on" twice was told the code twice, and the
  prompt ran out into a refusal.
* **One at a time**: there is one microphone; a second request waits for
  the floor inside its own time limit.
* **Elsewhere, the live provider**: when the host has no voice surface
  running (the daemon is down, or this is not the Mac), or
  ``JARVIS_COMMAND_APPROVAL_CHANNEL=live``, the request goes to the
  process's live approval provider (CLI / Discord) unchanged.

The prompt is shown on the JARVIS page too (``command_approval_prompt``).

KNOWN LIMIT (stated to the operator when they chose this): the voice gate's
liveness check (is it a person speaking, or a recording?) has no evidence on
this microphone yet, so at the default assurance (``speaker``) a recording
of the owner saying the code would pass. ``live_speaker`` requires liveness
and refuses until that evidence exists.

Settings (read at call time):
  JARVIS_COMMAND_APPROVAL_CHANNEL     voice (default) | live
  JARVIS_VOICE_APPROVAL_CODE_LENGTH   digits in the code (4)
  JARVIS_VOICE_APPROVAL_MAX_ATTEMPTS  wrong answers before it is refused (2)
  JARVIS_VOICE_APPROVAL_ASSURANCE     speaker (default) | live_speaker
  JARVIS_VOICE_APPROVAL_CANCEL_WORDS  words that refuse (cancel,no,stop,deny,reject,abort,don't)

Python 3.9+. Every public method NEVER raises except as the protocol says
(``KeyError`` for an unknown request).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

CHANNEL_ENV = "JARVIS_COMMAND_APPROVAL_CHANNEL"
VOICE = "voice"
LIVE = "live"

#: How digits are heard: the recogniser writes "4" or "four", and the homophones
#: it confuses them with ("for", "to", "ate"). A code is a sequence, so a
#: homophone only ever completes the sequence it was said for.
_SPOKEN_DIGITS = {
    "zero": "0", "oh": "0", "o": "0",
    "one": "1", "won": "1",
    "two": "2", "to": "2", "too": "2",
    "three": "3", "tree": "3",
    "four": "4", "for": "4", "fore": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8", "ate": "8",
    "nine": "9",
}
_DIGIT_NAMES = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")


def _num(name: str, default: int, lo: int, hi: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return min(max(int(raw), lo), hi)
    except ValueError:
        logger.warning("[VoiceApproval] invalid %s=%r; using %s", name, raw, default)
        return default


def channel() -> str:
    raw = (os.environ.get(CHANNEL_ENV) or "").strip().lower()
    if raw in ("", VOICE):
        return VOICE
    if raw == LIVE:
        return LIVE
    logger.warning("[VoiceApproval] invalid %s=%r; using %s", CHANNEL_ENV, raw, VOICE)
    return VOICE


def code_length() -> int:
    return _num("JARVIS_VOICE_APPROVAL_CODE_LENGTH", 4, 3, 12)


def max_attempts() -> int:
    return _num("JARVIS_VOICE_APPROVAL_MAX_ATTEMPTS", 2, 1, 10)


def settle_s() -> float:
    """How long the speaker is silent before a code they began is judged,
    when the daemon has not yet learned how long they pause inside a turn
    (``JARVIS_VOICE_APPROVAL_SETTLE_S``; learned: the turn's own
    ``turn_timing.pause_bound_ms``, the longest pause this speaker makes
    and goes on). 0 judges at once."""
    raw = (os.environ.get("JARVIS_VOICE_APPROVAL_SETTLE_S") or "").strip()
    try:
        return max(0.0, float(raw)) if raw else 2.0
    except ValueError:
        logger.warning("[VoiceApproval] invalid JARVIS_VOICE_APPROVAL_SETTLE_S=%r; using 2", raw)
        return 2.0


def cancel_words() -> Tuple[str, ...]:
    raw = os.environ.get("JARVIS_VOICE_APPROVAL_CANCEL_WORDS") or "cancel,no,stop,deny,reject,abort,don't"
    return tuple(w.strip().lower() for w in raw.split(",") if w.strip())


def assurance() -> Any:
    from backend.core.voice_gate import Assurance

    raw = (os.environ.get("JARVIS_VOICE_APPROVAL_ASSURANCE") or "").strip().lower() or Assurance.SPEAKER.value
    try:
        level = Assurance(raw)
    except ValueError:
        logger.warning("[VoiceApproval] invalid JARVIS_VOICE_APPROVAL_ASSURANCE=%r; using speaker", raw)
        return Assurance.SPEAKER
    if level.rank < Assurance.SPEAKER.rank or level is Assurance.OWN_FLOW:
        logger.warning("[VoiceApproval] JARVIS_VOICE_APPROVAL_ASSURANCE=%r cannot approve; using speaker", raw)
        return Assurance.SPEAKER
    return level


def _cancel_word() -> str:
    """The word a prompt tells the user to say to refuse: the first of
    :func:`cancel_words`, so what is said and what is accepted are one list."""
    words = cancel_words()
    return words[0] if words else "cancel"


def new_code() -> str:
    return "".join(str(secrets.randbelow(10)) for _ in range(code_length()))


def spoken_code(code: str) -> str:
    """The code as it is said: one digit at a time."""
    return ", ".join(_DIGIT_NAMES[int(d)] for d in code)


#: Words the recogniser may write for a digit that are ALSO ordinary words
#: ("to", "for", "oh"): a digit only inside a run with a real digit in it.
_HOMOPHONES = frozenset(w for w in _SPOKEN_DIGITS if w not in _DIGIT_NAMES)


def filler_words() -> Tuple[str, ...]:
    """Words a code is said around without ending it ("three four, um, three
    five"; ``JARVIS_VOICE_APPROVAL_FILLER_WORDS``). The assistants' names are
    skipped too (``agent_registry``: "jarvis three four")."""
    raw = os.environ.get("JARVIS_VOICE_APPROVAL_FILLER_WORDS")
    words = raw if raw is not None else "uh,um,er,erm,ah,hmm,the,code,is,it's,its,and,then"
    return tuple(w.strip().lower() for w in words.split(",") if w.strip())


def _wake_word(token: str) -> bool:
    try:
        from backend.voice.agent_registry import all_agents

        return any(spec.wake_pattern.fullmatch(token) for spec in all_agents())
    except Exception:  # noqa: BLE001 -- no registry: no name is skipped
        return False


def digit_runs(transcript: str) -> List[str]:
    """The codes tried in what was heard: each run of digits -- written
    digits and digit words, through fillers and the assistants' names -- that
    holds at least one real digit. A homophone counts only inside such a run:
    "four seven to one" is 4721, "you have my approval to send it" is no
    code at all (2026-11-17 08:30: its "to" was graded a wrong code)."""
    runs: List[str] = []
    run: List[str] = []
    real = False
    skipped = set(filler_words())
    for token in re.findall(r"[0-9]+|[a-z']+", (transcript or "").lower()):
        if token.isdigit():
            run.append(token)
            real = True
        elif token in _DIGIT_NAMES:
            run.append(_SPOKEN_DIGITS[token])
            real = True
        elif token in _HOMOPHONES:
            run.append(_SPOKEN_DIGITS[token])
        elif token in skipped or _wake_word(token):
            continue
        else:
            if real:
                runs.append("".join(run))
            run, real = [], False
    if real:
        runs.append("".join(run))
    return runs


def digits_heard(transcript: str) -> str:
    """The digits tried in what was heard, in order (:func:`digit_runs`)."""
    return "".join(digit_runs(transcript))


def says_code(heard: str, code: str) -> bool:
    """Is *code* in the digits *heard*: said whole, after any restarts
    ("three four, three four three five") and through a digit said twice in
    a stutter ("three four four three five") -- never with a digit missing
    or changed. Pure."""
    if not code:
        return False
    for start in range(len(heard)):
        if heard[start] != code[0]:
            continue
        i, j = 0, start
        while j < len(heard) and i < len(code):
            if heard[j] == code[i]:
                i += 1
            elif not (j > start and heard[j] == heard[j - 1]):
                break
            j += 1
        if i == len(code):
            return True
    return False


def code_said_in(text: str, code: str) -> bool:
    """Does *text* (what JARVIS was heard saying) contain *code* said whole,
    as :func:`spoken_code` says it: its digit words, consecutively? Words,
    not punctuation: the daemon reports what was heard word by word."""
    said = [_DIGIT_NAMES[int(d)] for d in code]
    words = re.findall(r"[a-z]+", (text or "").lower())
    n = len(said)
    return bool(n) and any(words[i:i + n] == said for i in range(len(words) - n + 1))


def refuses(transcript: str) -> bool:
    words = set(re.findall(r"[a-z']+", (transcript or "").lower()))
    return any(w in words for w in cancel_words())


#: What a turn is, to an open prompt (:func:`classify`).
ANSWER_CODE = "code"                  # the code, said back: the voice is checked next
ANSWER_WRONG = "wrong_code"           # a code that is not it: an attempt, once the speaker has settled
ANSWER_PARTIAL = "partial_code"       # fewer digits than the code: the rest may follow
ANSWER_CANCEL = "cancel"              # a refusal
ANSWER_NO_CODE = "no_code"            # neither: told the code again, no attempt spent
ANSWER_UNHEARD = "code_not_heard"     # the user never heard the code: said again, no attempt spent
ANSWER_ECHO = "own_voice"             # JARVIS's voice is in it: not judged, not answered aloud


def classify(transcript: str, code: str, *, contaminated: bool, code_heard: bool,
             attempt: Optional[str] = None) -> str:
    """What *transcript* is as an answer to a prompt for *code* (see the
    module doc, "Only an answer is judged"); *attempt* is the digits tried so
    far across the turns of this answer (default: this turn's). Pure."""
    if contaminated:
        return ANSWER_ECHO
    heard_digits = digits_heard(transcript) if attempt is None else attempt
    if says_code(heard_digits, code):
        return ANSWER_CODE if code_heard else ANSWER_UNHEARD
    if refuses(transcript):
        return ANSWER_CANCEL
    if not code_heard:
        return ANSWER_UNHEARD
    if not heard_digits:
        return ANSWER_NO_CODE
    return ANSWER_PARTIAL if len(heard_digits) < len(code) else ANSWER_WRONG


# -- one request ---------------------------------------------------------------------------------

@dataclass
class _Request:
    request_id: str
    context: Any
    code: str = ""
    event: asyncio.Event = field(default_factory=asyncio.Event)
    result: Any = None
    attempts: int = 0
    #: Asked on the live provider instead: (provider, its request id).
    delegated: Optional[Tuple[Any, str]] = None
    #: The loop time it runs out at (a hold moves it), its time limit, and
    #: when it was first asked.
    deadline: float = 0.0
    window: float = 0.0
    asked_at: float = 0.0
    holds: int = 0
    #: This answer's digits so far, by the turn each was heard in -- an answer
    #: arrives in fragments when the speaker pauses between digits (08:31:04:
    #: "jarvis three four" was graded before "three five" was said). A
    #: continuation's text holds the fragment it continues, so it replaces it.
    fragments: "OrderedDict[str, str]" = field(default_factory=OrderedDict)
    voices: Dict[str, Any] = field(default_factory=dict)
    turns: int = 0
    last_turn_at: float = 0.0
    #: The speaker's learned longest pause inside a turn (seconds; the
    #: daemon's ``turn_timing`` on their last turn), when known.
    pause_s: Optional[float] = None
    settling: Optional["asyncio.Task[None]"] = None
    #: The owner's voice is being checked: the answer is still being judged.
    judging: bool = False
    #: Did the voice take the line that says the code? None: not asked yet.
    prompt_spoken: Optional[bool] = None
    #: Waiting for the voice to finish the line that says the code.
    saying: Optional["asyncio.Task[None]"] = None
    #: The words that cancelled it (kept in memory only, with the request):
    #: whoever asked may judge whether they also said what was meant instead.
    cancelled_with: str = ""

    def consent(self) -> Dict[str, Any]:
        """What else this question must say and hold to (``consent_lattice``):
        {} for an approval asked alone."""
        try:
            evidence = json.loads(getattr(self.context, "intake_evidence_json", "") or "{}")
        except ValueError:
            return {}
        found = evidence.get("consent") if isinstance(evidence, dict) else None
        return found if isinstance(found, dict) else {}

    def level(self) -> Any:
        """The voice assurance the answer is held to: the approval's own, or
        a stricter one the question was composed with -- never weaker."""
        from backend.core.voice_gate import Assurance
        own = assurance()
        try:
            asked = Assurance(str(self.consent().get("assurance") or own.value))
        except ValueError:
            return own
        return asked if asked.rank > own.rank and asked is not Assurance.OWN_FLOW else own

    def attempt(self) -> str:
        return "".join(self.fragments.values())

    def voice(self) -> Any:
        """The fullest-sounding turn of this answer: the one the voice is checked on."""
        if not self.voices:
            return None
        return max(self.voices.values(), key=lambda u: len(getattr(u, "audio", None) or b""))

    def manifest(self) -> str:
        """What is being approved -- the steps, as the gate wrote them (not
        the reason a model gave): the same action asked again is this."""
        try:
            evidence = json.loads(getattr(self.context, "intake_evidence_json", "") or "{}")
        except ValueError:
            evidence = {}
        steps = [(s.get("kind"), s.get("text")) for s in evidence.get("risky_steps") or () if isinstance(s, dict)]
        return json.dumps(steps) if steps else str(getattr(self.context, "description", "") or "")

    def summary(self) -> str:
        """What is asked, in a sentence JARVIS can say: the steps as the gate
        described them (what would RUN -- ``action_descriptor``; never the
        sentence the user said), and through the one scrub once more here,
        because this is the line that is spoken aloud and shown on the page."""
        from backend.core.action_descriptor import scrubbed

        try:
            evidence = json.loads(getattr(self.context, "intake_evidence_json", "") or "{}")
        except ValueError:
            evidence = {}
        steps = evidence.get("risky_steps") or []
        if steps:
            first = steps[0]
            # Read beside each other: a reason that repeats the step's digits
            # without calling them a code does not say them either.
            raw_text, raw_why = str(first.get("text", "")), str(first.get("reason") or "")
            text = scrubbed(raw_text, beside=(raw_why,))
            what = f"run {text}" if first.get("kind") == "command" else text
            more = f", and {len(steps) - 1} more step{'s' if len(steps) > 2 else ''}" if len(steps) > 1 else ""
            why = scrubbed(raw_why, beside=(raw_text,)) or "it changes things"
            return f"{what}{more}. It is marked dangerous: {why}"
        return scrubbed(str(getattr(self.context, "description", "") or "")[:300]) or "do something marked dangerous"


class VoiceApprovalProvider:
    """The approval channel for actions the user asks for by voice."""

    def __init__(self) -> None:
        self._requests: Dict[str, _Request] = {}
        self._active: Optional[str] = None
        self._floor: Optional[asyncio.Lock] = None
        self._floor_loop: Any = None
        #: The code each action was asked with, and when (monotonic): asked
        #: again within the conversation's window, it is asked with the same
        #: code -- the code the user already heard is the code (08:30: three
        #: prompts for one message, three codes).
        self._issued: Dict[str, Tuple[str, float]] = {}

    def _code_for(self, entry: _Request) -> str:
        from backend.core.command_identity import conversation_window_s

        now, window = time.monotonic(), conversation_window_s()
        for key in [k for k, (_, at) in self._issued.items() if now - at >= window]:
            del self._issued[key]
        key = entry.manifest()
        if key in self._issued:
            logger.info("[VoiceApproval] %s asked again: the same code", entry.request_id)
            return self._issued[key][0]
        code = new_code()
        self._issued[key] = (code, now)
        return code

    def _spent(self, entry: _Request) -> None:
        """The code was answered for good (approved, or refused by the user):
        the next time this is asked, it is a new code."""
        self._issued.pop(entry.manifest(), None)

    # -- the floor: one prompt at a time ----------------------------------------------------------
    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._floor is None or self._floor_loop is not loop:
            self._floor, self._floor_loop = asyncio.Lock(), loop
        return self._floor

    @staticmethod
    def _surface() -> Any:
        if channel() != VOICE:
            return None
        from backend.core import voice_surface
        return voice_surface.host_surface()

    @staticmethod
    async def _live() -> Any:
        from backend.core.agentic_safety_gate import live_provider
        return live_provider()

    # -- the protocol -------------------------------------------------------------------------------
    async def request(self, context: Any) -> str:
        request_id = str(getattr(context, "op_id", "") or f"voice-{secrets.token_hex(6)}")
        if request_id in self._requests:
            return request_id
        entry = _Request(request_id, context)
        self._requests[request_id] = entry
        if self._surface() is None:
            await self._delegate(entry)
        else:
            entry.code = self._code_for(entry)
        return request_id

    async def _delegate(self, entry: _Request) -> None:
        live = await self._live()
        entry.delegated = (live, await live.request(entry.context))
        logger.info("[VoiceApproval] %s asked on %s (no voice surface here)", entry.request_id,
                    type(live).__name__)

    def _get(self, request_id: str) -> _Request:
        if request_id not in self._requests:
            raise KeyError(request_id)
        return self._requests[request_id]

    async def await_decision(self, request_id: str, timeout_s: float) -> Any:
        from backend.core.ouroboros.governance.approval_provider import ApprovalResult, ApprovalStatus

        entry = self._get(request_id)
        if entry.result is not None:
            return entry.result
        loop = asyncio.get_running_loop()
        entry.window = float(timeout_s)
        entry.asked_at = loop.time()
        entry.deadline = entry.asked_at + entry.window
        try:
            if entry.delegated is None:
                await asyncio.wait_for(self._lock().acquire(), timeout=max(entry.deadline - loop.time(), 0.0))
                try:
                    surface = self._surface()
                    if surface is None:                     # the voice went away while it waited
                        await self._delegate(entry)
                    else:
                        await self._asked_in_this_turn(entry, surface)
                finally:
                    self._lock().release()
            if entry.delegated is not None and entry.result is None:
                live, inner = entry.delegated
                decided = await live.await_decision(inner, max(entry.deadline - loop.time(), 0.0))
                entry.result = ApprovalResult(status=decided.status, approver=decided.approver,
                                              reason=decided.reason, decided_at=decided.decided_at,
                                              request_id=request_id,
                                              reason_provenance=getattr(decided, "reason_provenance", "unstated"))
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            self._close(entry, ApprovalStatus.EXPIRED, "the request was withdrawn", provenance="synthetic")
            raise
        except Exception as exc:  # noqa: BLE001 -- a fault is never an approval
            logger.warning("[VoiceApproval] %s failed (%s: %s): refused", request_id, type(exc).__name__, exc)
            self._close(entry, ApprovalStatus.REJECTED, f"the approval channel failed: {type(exc).__name__}",
                        provenance="synthetic")
        if entry.result is None:
            self._close(entry, ApprovalStatus.EXPIRED, None)
            if entry.delegated is None and entry.code:
                await self._say(entry, "No answer, so I haven't done it.")
        await self._show(entry)
        return entry.result

    async def _asked_in_this_turn(self, entry: _Request, surface: Any) -> None:
        """The prompt and its answer, as a stage of the turn that needs it
        (``turn_trace``: span ``approval.ask``, closed with how it ended).
        The prompt's lines are spoken under the prompt's own voice id, so
        that what was heard of them is kept apart from the turn's reply
        (:meth:`_code_heard`); the turn is told that voice speaks for it
        (``turn_trace.voiced_as``), so the question is the turn's first sound
        and not twenty-seven seconds of "nothing said yet" (2026-11-23
        09:55, turn audiod-b9a8b9dd2f6d)."""
        from backend.core import turn_trace

        turn_trace.voiced_as(self._voice_id(entry))
        async with turn_trace.span("approval.ask") as stage:
            try:
                await self._open(entry, surface)
            finally:
                result = entry.result
                turn_trace.annotate(
                    stage, outcome=(result.status.name.lower() if result is not None else "no_answer"),
                    reason=str(getattr(result, "reason", "") or ""), attempts=entry.attempts, holds=entry.holds,
                    answers=entry.turns, prompt_spoken=entry.prompt_spoken)

    async def _open(self, entry: _Request, surface: Any) -> None:
        """Ask, then wait for the answer until the deadline -- which a hold
        moves while it waits."""
        loop = asyncio.get_running_loop()
        self._active = entry.request_id
        try:
            await self._show(entry)
            if not await self._say(entry, self._prompt(entry), surface):
                return                                       # not spoken: refused at once (:meth:`_unspoken`)
            while entry.result is None:
                remaining = entry.deadline - loop.time()
                if remaining <= 0 and not self._answering(entry):
                    return
                remaining = entry.deadline - loop.time()
                try:
                    await asyncio.wait_for(entry.event.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    continue                                 # the deadline is read again: a hold may have moved it
        finally:
            if self._active == entry.request_id:
                self._active = None

    def _settle_of(self, entry: _Request) -> float:
        return entry.pause_s if entry.pause_s is not None else settle_s()

    def _quiet_at(self, entry: _Request) -> float:
        """When the speaker will have been silent long enough for their answer
        to be judged: their learned pause after their last turn -- and after
        NOW while they are still speaking (``voice_activity``: the daemon's
        onset and words so far)."""
        from backend.core import voice_activity

        last = entry.last_turn_at
        if voice_activity.current().state == voice_activity.HEARING:
            last = max(last, asyncio.get_running_loop().time())
        return last + self._settle_of(entry)

    def _answering(self, entry: _Request) -> bool:
        """At the deadline: is the user in the middle of answering (speaking
        now, a code begun, or their voice being checked)? Then the prompt
        stays open until their answer can be judged -- never past the
        conversation's own window from when it was first asked."""
        from backend.core import voice_activity
        from backend.core.command_identity import conversation_window_s

        if entry.result is not None:
            return False
        speaking = voice_activity.current().state == voice_activity.HEARING
        if not (speaking or entry.fragments or entry.judging):
            return False
        loop = asyncio.get_running_loop()
        until = min(self._quiet_at(entry) + self._settle_of(entry), entry.asked_at + conversation_window_s())
        if until <= loop.time():
            return False
        entry.deadline = until
        logger.info("[VoiceApproval] %s kept open while you answer (%.1fs more)", entry.request_id,
                    until - loop.time())
        return True

    def _rearm(self, entry: _Request) -> None:
        """The code has just been said again: the user has the prompt's time
        limit from now to answer it -- never past the conversation's window."""
        from backend.core.command_identity import conversation_window_s

        if entry.window <= 0 or entry.result is not None:
            return
        loop = asyncio.get_running_loop()
        entry.deadline = max(entry.deadline, min(loop.time() + entry.window,
                                                 entry.asked_at + conversation_window_s()))

    @staticmethod
    def _prompt(entry: _Request) -> str:
        # Composed with a doubtful hearing (consent_lattice): what JARVIS
        # understood is said back too, in the same question -- one answer.
        heard = [str(h) for h in entry.consent().get("hearing") or () if str(h).strip()]
        misheard = (f" I may have misheard you, so to be sure: {'; '.join(heard)}." if heard else "")
        return (f"I need your approval to {entry.summary()}.{misheard} To approve, say the code "
                f"{spoken_code(entry.code)}. To cancel, say {_cancel_word()}.")

    async def _held(self, entry: _Request, transcript: str) -> bool:
        """Is *transcript* the user asking JARVIS to wait (judged, quoted)?
        Then the time limit begins again from now -- never past the
        conversation's own window from when it was first asked."""
        from backend.core import intent_audit
        from backend.core.command_identity import conversation_window_s

        reply = await intent_audit.consent_reply(self._prompt(entry), transcript)
        if reply.answer != intent_audit.HOLD or entry.result is not None:
            return False
        loop = asyncio.get_running_loop()
        entry.deadline = min(loop.time() + entry.window, entry.asked_at + conversation_window_s())
        entry.holds += 1
        logger.info("[VoiceApproval] %s WAIT_HOLD (%d): open %.0fs more", entry.request_id, entry.holds,
                    entry.deadline - loop.time())
        return True

    def _close(self, entry: _Request, status: Any, reason: Optional[str], *, approver: Optional[str] = None,
               provenance: str = "unstated") -> Any:
        from backend.core.ouroboros.governance.approval_provider import ApprovalResult

        if entry.result is None:
            entry.result = ApprovalResult(status=status, approver=approver, reason=reason,
                                          decided_at=datetime.now(tz=timezone.utc), request_id=entry.request_id,
                                          reason_provenance=provenance)
            entry.event.set()
            settling = entry.settling
            if settling is not None and not settling.done() and settling is not asyncio.current_task():
                settling.cancel()
            saying = entry.saying
            if saying is not None and not saying.done() and saying is not asyncio.current_task():
                saying.cancel()
            logger.info("[VoiceApproval] %s %s%s", entry.request_id, status.name,
                        f" ({reason})" if reason else "")
        return entry.result

    def words_of(self, request_id: str) -> str:
        """The words that cancelled *request_id*, "" when none did (or it is gone)."""
        entry = self._requests.get(request_id)
        return entry.cancelled_with if entry is not None else ""

    async def approve(self, request_id: str, approver: str) -> Any:
        from backend.core.ouroboros.governance.approval_provider import ApprovalStatus

        entry = self._get(request_id)
        if entry.delegated is not None and entry.result is None:
            live, inner = entry.delegated
            return await live.approve(inner, approver)
        if entry.result is not None and entry.result.status is not ApprovalStatus.APPROVED:
            return self._superseded(entry)
        return self._close(entry, ApprovalStatus.APPROVED, None, approver=approver)

    async def reject(self, request_id: str, approver: str, reason: str, provenance: str = "unstated") -> Any:
        from backend.core.ouroboros.governance.approval_provider import ApprovalStatus

        entry = self._get(request_id)
        if entry.delegated is not None and entry.result is None:
            live, inner = entry.delegated
            return await live.reject(inner, approver, reason, provenance)
        if entry.result is not None and entry.result.status is not ApprovalStatus.REJECTED:
            return self._superseded(entry)
        return self._close(entry, ApprovalStatus.REJECTED, reason, approver=approver, provenance=provenance)

    @staticmethod
    def _superseded(entry: _Request) -> Any:
        from backend.core.ouroboros.governance.approval_provider import ApprovalResult, ApprovalStatus

        return ApprovalResult(status=ApprovalStatus.SUPERSEDED, approver=None, reason=None,
                              decided_at=datetime.now(tz=timezone.utc), request_id=entry.request_id)

    async def elicit(self, request_id: str, question: str, options: Optional[List[str]] = None,
                     timeout_s: float = 300.0) -> Optional[str]:
        """Not a question channel: an approval is a yes with a code, or no."""
        self._get(request_id)
        return None

    # -- the voice loop's session taker ---------------------------------------------------------------
    def pending(self) -> bool:
        """Is a prompt open? (The next spoken turn is its answer.)"""
        return self._active is not None

    async def handle_turn(self, utterance: Any, transcript: str, *, utterance_id: str = "", continues: str = "",
                          turn_timing: Optional[Dict[str, float]] = None, **_: Any) -> bool:
        """Take *transcript* as the answer to the open prompt (*utterance_id*:
        the daemon's id for the turn; *continues*: the fragment it goes on
        from; *turn_timing*: the daemon's learned timing for this speaker).
        True: taken (it is not a command). NEVER raises."""
        request_id = self._active
        if request_id is None:
            return False
        entry = self._requests.get(request_id)
        if entry is None or entry.result is not None:
            return False
        try:
            self._take(entry, utterance, transcript, utterance_id, continues, turn_timing)
            await self._answer(entry, utterance, transcript)
        except Exception as exc:  # noqa: BLE001 -- a fault refuses, and the turn is still the answer
            from backend.core.ouroboros.governance.approval_provider import ApprovalStatus
            logger.exception("[VoiceApproval] answer could not be judged: %s", exc)
            self._close(entry, ApprovalStatus.REJECTED, f"the answer could not be checked: {type(exc).__name__}",
                        provenance="synthetic")
            await self._say(entry, "I couldn't check that answer, so I haven't done it.")
        return True

    def _code_heard(self, entry: _Request) -> bool:
        """Did the user hear the code? Every prompt says it whole; only a
        barge-in stops one early, and then what was heard is recorded word by
        word (``command_cancel.heard_text``) for the prompt's voice id. No
        record: nothing was cut off."""
        from backend.core.command_cancel import heard_text

        heard = heard_text(self._voice_id(entry), fallback="")
        if not heard:
            return True
        return code_said_in(heard, entry.code)

    @staticmethod
    def _voice_id(entry: _Request) -> str:
        """The id the prompt's lines are spoken (and heard) under."""
        return f"{entry.request_id}-approval"

    @staticmethod
    def _take(entry: _Request, utterance: Any, transcript: str, uid: str, continues: str,
              timing: Optional[Dict[str, float]]) -> None:
        """Add this turn's digits to the answer (a turn with JARVIS's own
        voice in it adds nothing: it may be the prompt's echo)."""
        loop = asyncio.get_running_loop()
        entry.turns += 1
        entry.last_turn_at = loop.time()
        bound = (timing or {}).get("pause_bound_ms")
        if isinstance(bound, (int, float)) and bound > 0:
            entry.pause_s = float(bound) / 1000.0
        if getattr(utterance, "contaminated", False):
            return
        digits = digits_heard(transcript)
        if not digits:
            return
        if continues and continues in entry.fragments:          # its text holds the fragment
            entry.fragments.pop(continues)
            entry.voices.pop(continues, None)
        key = uid or f"turn-{entry.turns}"
        entry.fragments[key] = digits
        entry.voices[key] = utterance

    async def _answer(self, entry: _Request, utterance: Any, transcript: str) -> None:
        from backend.core.ouroboros.governance.approval_provider import ApprovalStatus

        contaminated = bool(getattr(utterance, "contaminated", False))
        kind = classify(transcript, entry.code, contaminated=contaminated, code_heard=self._code_heard(entry),
                        attempt=None if contaminated else entry.attempt())
        # With the words that were judged (scrubbed: an answer may hold the
        # code, or anything else said in the room) and whether JARVIS's own
        # voice was in the turn -- 2026-11-23 09:55 a two-word "cancel" ended
        # a prompt and the log could not say what had been heard.
        from backend.core.action_descriptor import scrubbed
        logger.info("[VoiceApproval] %s answer: %s (%d words; %d digit(s) so far; heard %r; own voice in it: %s)",
                    entry.request_id, kind, len((transcript or "").split()), len(entry.attempt()),
                    scrubbed(transcript or "")[:80], contaminated)
        if kind == ANSWER_ECHO:
            from backend.core.console_view import narrate
            narrate("heard over JARVIS's own voice: not taken as the approval's answer", "heard")
            return
        if kind == ANSWER_CANCEL:
            entry.cancelled_with = transcript or ""
            self._spent(entry)
            self._close(entry, ApprovalStatus.REJECTED, "cancelled by voice", approver="voice",
                        provenance="stated")
            await self._say(entry, "Cancelled. I won't do it.")
            return
        if kind in (ANSWER_PARTIAL, ANSWER_WRONG):
            # A code begun -- or said wrong, and perhaps about to be said
            # again: judged once the speaker has settled, not mid-breath (a
            # turn with no digits in it, mid-code, is graded on the digits so
            # far: still partial).
            await self._settle_then_judge(entry)
            return
        held = kind in (ANSWER_UNHEARD, ANSWER_NO_CODE) and await self._held(entry, transcript)
        if entry.result is not None:
            return                                   # it ran out while the reply was judged
        if held:
            await self._show(entry)
            await self._say(entry, f"Okay, I'll wait. When you're ready, say the code {spoken_code(entry.code)}, "
                                   f"or say {_cancel_word()}.")
            return
        if kind == ANSWER_UNHEARD:
            await self._show(entry)
            await self._say(entry, f"You didn't hear the code. It is {spoken_code(entry.code)}. "
                                   f"To cancel, say {_cancel_word()}.")
            return
        if kind == ANSWER_NO_CODE:
            await self._show(entry)
            await self._say(entry, f"To approve, say the code {spoken_code(entry.code)}. "
                                   f"To cancel, say {_cancel_word()}.")
            return
        settling = entry.settling
        if settling is not None and not settling.done():
            settling.cancel()
        entry.judging = True
        try:
            verdict = await self._owner_spoke(entry.voice() or utterance, level=entry.level())
        finally:
            entry.judging = False
        if entry.result is not None:
            return
        if verdict is None:
            self._spent(entry)
            self._close(entry, ApprovalStatus.APPROVED, None, approver="voice:owner")
            await self._say(entry, "Approved.")
            return
        from backend.core.voice_gate import NOT_ENOUGH_SPEECH
        if verdict == NOT_ENOUGH_SPEECH:
            # Too little clear speech to check the voice: the action is held
            # and the answer is not counted against the attempts -- it was
            # not a wrong voice, nor a wrong code.
            await self._show(entry)
            await self._say(entry, f"{verdict} The code is {spoken_code(entry.code)}, or say {_cancel_word()}.")
            return
        await self._wrong(entry, verdict)

    async def _settle_then_judge(self, entry: _Request) -> None:
        """Judge the code begun once the speaker has been silent for their
        own pause (:meth:`_quiet_at`) -- each turn moves that on. One waiter
        per answer; with no settle time, at once."""
        if self._settle_of(entry) <= 0:
            await self._judge_settled(entry)
            return
        if entry.settling is None or entry.settling.done():
            entry.settling = asyncio.ensure_future(self._judge_settled(entry))

    async def _judge_settled(self, entry: _Request) -> None:
        loop = asyncio.get_running_loop()
        try:
            while entry.result is None and entry.fragments:
                wait = self._quiet_at(entry) - loop.time()
                if wait <= 0:
                    break
                await asyncio.sleep(wait)                     # the evidence is read again: a turn moves it
            attempt = entry.attempt()
            if entry.result is not None or not attempt or says_code(attempt, entry.code):
                return
            why = (f"I only heard {spoken_code(attempt)}." if len(attempt) < len(entry.code)
                   else "That wasn't the code.")
            logger.info("[VoiceApproval] %s settled on %d digit(s): not the code", entry.request_id, len(attempt))
            await self._wrong(entry, why)
        except asyncio.CancelledError:
            pass

    async def _wrong(self, entry: _Request, why: str) -> None:
        from backend.core.ouroboros.governance.approval_provider import ApprovalStatus

        entry.attempts += 1
        left = max_attempts() - entry.attempts
        if left <= 0:
            self._close(entry, ApprovalStatus.REJECTED, f"not approved: {why}", provenance="synthetic")
            await self._say(entry, f"{why} So I haven't done it.")
            return
        await self._show(entry)
        await self._say(entry, f"{why} The code is {spoken_code(entry.code)}, or say {_cancel_word()}.")

    @staticmethod
    async def _owner_spoke(utterance: Any, level: Any = None) -> Optional[str]:
        """None when the voice gate verifies the owner at the approval's
        assurance; else what to say about why not. Enforced here whatever
        the gate's mode: an approval is not a command the gate merely watches."""
        from backend.core.voice_gate import OUTCOME_PASS, Requirement, get_voice_gate

        if utterance is None or getattr(utterance, "audio", None) is None:
            return "I couldn't hear your voice clearly enough to check it was you."
        decision = await get_voice_gate().admit(
            Requirement(level if level is not None else assurance(), "approving a dangerous action by voice"),
            utterance=utterance)
        if decision.outcome == OUTCOME_PASS:
            return None
        from backend.core.voice_gate import unenrolled_microphone
        unenrolled = unenrolled_microphone(utterance)
        if unenrolled:
            # This microphone has no voiceprint yet (a trusted ledger says so):
            # its spoken code alone approves until it is enrolled (operator
            # decision 2026-11-28). A refusal for any other reason stands.
            logger.info("[VoiceApproval] approved by its spoken code: %s has no voiceprint yet", unenrolled)
            return None
        logger.info("[VoiceApproval] voice not accepted: %s (%s)", decision.outcome, decision.reason)
        return decision.spoken or "I couldn't confirm that was you."

    # -- saying and showing -----------------------------------------------------------------------
    async def _say(self, entry: _Request, text: str, surface: Any = None) -> bool:
        """Say *text* on the host's voice. True when the voice took it.

        A line that says the code is the question itself: the user can answer
        only what they heard. If the voice does not take it (the daemon is
        gone, the hand-over failed) the request is refused at once
        (:meth:`_unspoken`) -- never left to wait out its time limit in
        silence. Once taken, the time limit begins again when the voice has
        FINISHED the line (:meth:`_when_said`), and a line the voice dropped
        without anyone talking over it is refused the same way."""
        surface = surface or self._surface()
        says_code = bool(entry.code and code_said_in(text, entry.code))
        spoken = False
        if surface is not None:
            if says_code:
                # This line says the code whole: what was heard of an earlier,
                # cut-off one no longer says whether the user has it; an answer
                # begins again from here, with the prompt's time limit.
                from backend.core.command_cancel import forget_heard
                forget_heard(self._voice_id(entry))
                entry.fragments.clear()
                entry.voices.clear()
                self._rearm(entry)
            try:
                spoken = bool(await surface.sink_for(self._voice_id(entry))(text, "approval"))
            except Exception:  # noqa: BLE001 -- the page still shows it
                logger.warning("[VoiceApproval] %s: a line was not spoken", entry.request_id, exc_info=True)
        if not says_code:
            return spoken
        entry.prompt_spoken = spoken
        if not spoken:
            self._unspoken(entry, "the voice did not take the question")
        else:
            self._when_said(entry, surface)
        return spoken

    def _unspoken(self, entry: _Request, why: str) -> None:
        """The question could not be asked aloud: refused now, said so in the
        log and on the page -- there is nothing for the user to answer."""
        from backend.core.ouroboros.governance.approval_provider import ApprovalStatus

        if entry.result is not None or entry.delegated is not None:
            return
        logger.warning("[VoiceApproval] %s REFUSED without waiting: %s", entry.request_id, why)
        self._close(entry, ApprovalStatus.REJECTED, f"the approval question could not be spoken ({why})",
                    provenance="synthetic")

    def _when_said(self, entry: _Request, surface: Any) -> None:
        """Follow the line that says the code to its end on the voice
        (``HostSurface.said``; a surface that cannot tell is not waited on).
        Said whole: the user's time limit begins again from THEN -- a prompt
        takes many seconds to say, and they were coming out of the answer's
        time. Cut by the user talking over it: left to the answer
        (:meth:`_code_heard` says the code again). Dropped by the voice with
        nobody talking, or the voice gone: it was never heard -- refused at
        once."""
        said = getattr(surface, "said", None)
        if said is None:
            return
        earlier = entry.saying
        if earlier is not None and not earlier.done():
            earlier.cancel()
        voice_id = self._voice_id(entry)

        async def follow() -> None:
            from backend.core import voice_surface as vs
            try:
                how = await said(voice_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 -- a voice that cannot say how it ended is not relied on
                logger.debug("[VoiceApproval] %s: the voice did not say how the prompt ended", entry.request_id,
                             exc_info=True)
                return
            if entry.result is not None:
                return
            if how == vs.SAID_WHOLE:
                self._rearm(entry)
            elif how in (vs.SAID_DROPPED, vs.SAID_LOST):     # nobody talked over it: it was never heard
                entry.prompt_spoken = False
                self._unspoken(entry, "the voice dropped the question before it was said" if how == vs.SAID_DROPPED
                               else "the voice went away while it was asking")

        entry.saying = asyncio.ensure_future(follow())

    async def _show(self, entry: _Request) -> None:
        state = ("holding" if entry.holds else "waiting") if entry.result is None \
            else entry.result.status.name.lower()
        event = {"type": "command_approval_prompt", "request_id": entry.request_id, "state": state,
                 "summary": entry.summary(), "channel": LIVE if entry.delegated else VOICE,
                 "attempts_left": max(max_attempts() - entry.attempts, 0)}
        if entry.result is None and entry.delegated is None:
            event["code"] = entry.code
        try:
            from backend.core.headless_command import publish_to_page
            await publish_to_page(event)
        except Exception:  # noqa: BLE001
            logger.debug("[VoiceApproval] prompt not shown", exc_info=True)


_PROVIDER: Optional[VoiceApprovalProvider] = None


def get_voice_approval() -> VoiceApprovalProvider:
    global _PROVIDER
    if _PROVIDER is None:
        _PROVIDER = VoiceApprovalProvider()
    return _PROVIDER


def reset_for_tests() -> None:
    global _PROVIDER
    _PROVIDER = None


__all__ = ["ANSWER_CANCEL", "ANSWER_CODE", "ANSWER_ECHO", "ANSWER_NO_CODE", "ANSWER_PARTIAL", "ANSWER_UNHEARD",
           "ANSWER_WRONG", "CHANNEL_ENV", "LIVE", "VOICE", "VoiceApprovalProvider", "channel", "classify", "code_said_in",
           "digit_runs", "digits_heard", "filler_words", "get_voice_approval", "new_code", "refuses", "reset_for_tests",
           "says_code", "settle_s", "spoken_code"]
