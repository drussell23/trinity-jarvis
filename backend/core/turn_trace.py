"""
turn_trace - where the seconds of one spoken turn go, and what a late turn is waiting on.

WHY
---
2026-11-11, 13:43, "what kind of GPU do I have on my Mac": the first action
was planned ~29 s after the words arrived, and nothing in the log said what
those seconds were spent on -- a model's first token, its thinking, a tool,
or a wait on something else. The event loop was NOT frozen (its availability
stayed ~85%): the turn was parked on an await. The stall sampler
(``hud.stall_sampler``) catches a frozen loop from its own thread; nothing
caught a turn that waits.

WHAT
----
One trace per spoken turn, built on the tracer that already carries spans
across awaits (``core.tracing``: ``contextvars``): the turn is a ROOT span,
so every span opened in its context -- including tasks it spawns, which copy
the context -- is a child of it, with no turn id threaded through the code.

* :func:`turn` -- the voice loop opens it around the command a turn runs:
  when the user began speaking, how long they spoke, when the words arrived.
* :func:`span` -- a stage inside the turn (``async with span("voice_gate"):``
  / ``with span(...)``); outside a turn it costs nothing.
* :func:`milestone` -- a moment (a brain's first token, the plan ready);
  :func:`line_sent` / :func:`line_started` / :func:`line_finished` -- the
  voice loop's account of each line JARVIS says (the daemon reports when it
  starts playing: the first sound).
* :func:`interruption` -- the user stopped the turn: when, what they had
  heard of the reply and what was left unsaid; :func:`continues` -- this turn
  goes on with what an interrupted turn was doing (its root span is linked to
  that turn's: ``core.tracing.SpanLink``), so the pair reads as one piece of
  work in the traces.
* **The watchdog** -- :func:`expect` arms a deadline for a milestone
  (``JARVIS_TURN_WATCHDOG``: ``name=seconds``; the turn arms ``first_sound``,
  each brain call its first token). Past it, the turn's await chain -- the
  root task's coroutine, followed through every awaited coroutine and task --
  is captured into the trace and logged: WHICH await, in which file and line,
  the turn is parked on. Again every ``JARVIS_TURN_WATCHDOG_REPEAT_S`` while
  still late, at most ``JARVIS_TURN_WATCHDOG_MAX_DUMPS`` times.

When the command is done and every line it sent has finished playing (or
``JARVIS_TURN_TRACE_LINGER_S`` passed), the trace is written as ONE JSON line
to ``turn-traces.jsonl`` beside the other JARVIS logs (``JARVIS_TURN_TRACE_PATH``;
a ring of two files of ``JARVIS_TURN_TRACE_MAX_BYTES``), off the event loop,
with a one-line summary in the log.

Python 3.9+. Nothing here raises into the turn it measures.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

ROOT = "voice_turn"
FIRST_SOUND = "first_sound"
DONE = "done"
#: The first line of the reply was handed to the voice (its text was ready to be spoken).
FIRST_LINE = "first_line"
#: Who spoke was settled (``voice_gate.SpeakerCheck``); below zero: before the words arrived.
SPEAKER_KNOWN = "speaker_known"

_DEFAULT_WATCH = "first_sound=6,fast_first_token=3,deep_first_token=6,plan_ready=10"


def _num(name: str, default: float, lo: float, hi: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return min(max(float(raw), lo), hi)
    except ValueError:
        logger.warning("[TurnTrace] invalid %s=%r; using %s", name, raw, default)
        return default


def enabled() -> bool:
    return (os.environ.get("JARVIS_TURN_TRACE_ENABLED") or "true").strip().lower() not in ("0", "false", "no", "off")


def watch_deadlines() -> Dict[str, float]:
    """``milestone -> seconds``: when a milestone is late (``JARVIS_TURN_WATCHDOG``)."""
    out: Dict[str, float] = {}
    for item in (os.environ.get("JARVIS_TURN_WATCHDOG") or _DEFAULT_WATCH).split(","):
        name, _, value = item.partition("=")
        try:
            seconds = float(value)
        except ValueError:
            continue
        if name.strip() and seconds > 0:
            out[name.strip()] = seconds
    return out


def repeat_s() -> float:
    return _num("JARVIS_TURN_WATCHDOG_REPEAT_S", 5.0, 0.5, 600.0)


def max_dumps() -> int:
    return int(_num("JARVIS_TURN_WATCHDOG_MAX_DUMPS", 6, 0, 100))


def linger_s() -> float:
    return _num("JARVIS_TURN_TRACE_LINGER_S", 20.0, 0.0, 600.0)


def max_bytes() -> int:
    return int(_num("JARVIS_TURN_TRACE_MAX_BYTES", 5_000_000, 10_000, 1_000_000_000))


def trace_path() -> Path:
    raw = (os.environ.get("JARVIS_TURN_TRACE_PATH") or "").strip()
    if raw:
        return Path(raw).expanduser()
    from backend.core.host_platform import log_dir
    return log_dir() / "turn-traces.jsonl"


# -- the await chain ----------------------------------------------------------------------------

def await_chain(task: "asyncio.Task[Any]", *, limit: int = 40) -> List[str]:
    """Where *task* is parked: its coroutine, followed through each awaited
    coroutine, async generator and task, innermost last -- ``file:line in
    function``; a bare Future ends it. Read without running anything."""
    out: List[str] = []
    seen = set()
    obj: Any = task
    while obj is not None and len(out) < limit and id(obj) not in seen:
        seen.add(id(obj))
        if isinstance(obj, asyncio.Task):
            out.append(f"[task {obj.get_name()}]")
            obj = obj.get_coro()
            continue
        frame = getattr(obj, "cr_frame", None) or getattr(obj, "gi_frame", None) or getattr(obj, "ag_frame", None)
        if frame is not None:
            where = f"{_short(frame.f_code.co_filename)}:{frame.f_lineno} in {frame.f_code.co_name}"
            out.append((STDLIB_MARK + where) if _in_stdlib(frame.f_code.co_filename) else where)
        nxt = getattr(obj, "cr_await", None)
        if nxt is None:
            nxt = getattr(obj, "gi_yieldfrom", None) or getattr(obj, "ag_await", None)
        nxt = _awaited_future(nxt)
        if nxt is None and isinstance(obj, asyncio.Future) and not isinstance(obj, asyncio.Task):
            out.append(f"[waiting on {type(obj).__name__}{' (done)' if obj.done() else ''}]")
            break
        if isinstance(nxt, asyncio.Future) and not isinstance(nxt, asyncio.Task):
            # A plain future: a task waits on it when it is a gather / wait_for
            # of other work, or I/O. Name what it belongs to when it says.
            cb = [getattr(c, "__qualname__", repr(c)) for c in getattr(nxt, "_callbacks", []) or []][:3]
            out.append(f"[waiting on a Future{(' -> ' + ', '.join(map(str, cb))) if cb else ''}]")
            break
        obj = nxt
    return out


#: Marks a frame of Python's own library in an await chain: where a turn is
#: parked is the deepest frame that is NOT one (asyncio.sleep is only how).
STDLIB_MARK = "stdlib: "


def _in_stdlib(path: str) -> bool:
    import sysconfig
    lib = sysconfig.get_paths().get("stdlib") or ""
    return bool(lib) and os.path.abspath(path).startswith(os.path.abspath(lib) + os.sep) \
        and "site-packages" not in path


def parked_at(chain: List[str]) -> str:
    """The deepest frame of *chain* that is the code's own, not the library
    or a future it waits on."""
    for entry in reversed(chain):
        if not entry.startswith(("[", STDLIB_MARK)):
            return entry
    return chain[-1] if chain else "-"


def _awaited_future(obj: Any) -> Any:
    """``await task`` leaves the coroutine awaiting the future's C iterator
    (``_asyncio.FutureIter``), which names its future to nobody but the
    garbage collector: it is asked (``gc.get_referents``), so the chain goes
    on into the task awaited. Anything else is returned as it is."""
    if obj is None or isinstance(obj, asyncio.Future) or hasattr(obj, "cr_frame") or hasattr(obj, "gi_frame"):
        return obj
    import gc
    for referent in gc.get_referents(obj):
        if isinstance(referent, asyncio.Future):
            return referent
    return obj


#: The repository this module runs from: a path under it is named relative to it.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + os.sep


def _short(path: str) -> str:
    """*path* as the code names it: relative to the repository it runs from
    (any checkout or worktree), else after a ``/jarvis/`` folder, else its
    last part."""
    if os.path.abspath(path).startswith(_ROOT):
        return os.path.abspath(path)[len(_ROOT):]
    marker = os.sep + "jarvis" + os.sep
    return path.split(marker, 1)[1] if marker in path else path.rsplit(os.sep, 2)[-1] if os.sep in path else path


def short_path(path: str) -> str:
    """*path* as a record names code (:func:`_short`), for a caller that has a file and no function."""
    return _short(path)


#: ``path in function``, as :func:`place` writes it: a repository file and a Python name. The
#: one shape a record that names the code (a stage's opener, an operation, a stall) is held to.
PLACE = re.compile(r"[A-Za-z0-9_./-]{1,200}\.py in [A-Za-z_][A-Za-z0-9_.<>]{0,80}\Z")


def in_repository(path: str) -> bool:
    """Is *path* a file of the repository this code runs from (any checkout or worktree)?"""
    try:
        return os.path.abspath(path).startswith(_ROOT)
    except Exception:  # noqa: BLE001
        return False


def place(path: str, function: str) -> str:
    """``path in function``: where code is, as the senses name it (a fix goes there)."""
    return f"{_short(path)} in {function}"


#: Files a stage is opened THROUGH, never in: this module and the context-manager machinery.
_THROUGH = (os.path.abspath(__file__), os.path.abspath(contextlib.__file__))


def opened_in(*, skip: int = 1) -> str:
    """Where the code that opened a stage is: ``path in function`` of the
    first frame outside this module and ``contextlib`` -- the stage's owner,
    as the running code says it, for a stage named at run time as for a
    literal (a sense finds the file to fix by it). "" when it cannot be
    told. NEVER raises."""
    try:
        frame = sys._getframe(skip)
        while frame is not None and os.path.abspath(frame.f_code.co_filename) in _THROUGH:
            frame = frame.f_back
        if frame is None:
            return ""
        return place(frame.f_code.co_filename, frame.f_code.co_name)
    except Exception:  # noqa: BLE001
        return ""


# -- one turn ----------------------------------------------------------------------------------

@dataclass
class _Turn:
    turn_id: str
    text: str
    started: float                                      # monotonic: the words arrived
    wall: float
    span: Any = None
    root_task: Optional["asyncio.Task[Any]"] = None
    speech: Dict[str, Any] = field(default_factory=dict)
    milestones: Dict[str, float] = field(default_factory=dict)
    spans: List[Dict[str, Any]] = field(default_factory=list)
    stalls: List[Dict[str, Any]] = field(default_factory=list)
    expected: Dict[str, float] = field(default_factory=dict)       # milestone -> monotonic deadline
    lines: Dict[str, int] = field(default_factory=lambda: {"sent": 0, "started": 0, "finished": 0})
    #: The cues the turn was asked for before its answer (``progress_feedback``).
    feedback: List[Dict[str, Any]] = field(default_factory=list)
    #: Summed over the turn's lines, but ``queue_wait_max_ms``: the longest.
    playback: Dict[str, float] = field(default_factory=lambda: {"gaps": 0, "gap_ms": 0.0, "played_ms": 0.0,
                                                                "gap_queued_ms": 0.0, "gap_render_ms": 0.0,
                                                                "queue_wait_max_ms": 0.0})
    outcome: str = ""
    ended: Optional[float] = None
    #: Stages begun and not yet ended: span id -> (name, monotonic start).
    open: Dict[str, Tuple[str, float]] = field(default_factory=dict)
    #: Where each stage was opened (:func:`opened_in`): span id -> ``path in function``.
    owners: Dict[str, str] = field(default_factory=dict)
    watchdog: Optional["asyncio.Task[Any]"] = None
    settled: Optional[asyncio.Event] = None
    written: bool = False
    #: The user stopped this turn: when, and the exact delta -- what they had
    #: heard and what was left unsaid (:func:`interruption`).
    interruption: Dict[str, Any] = field(default_factory=dict)
    #: The interrupted turn this one goes on with, and how (:func:`continues`).
    continued: Dict[str, Any] = field(default_factory=dict)
    #: When JARVIS's voice last ended in this turn (monotonic; the moment the
    #: words arrived, until something is said), and the event set -- then
    #: replaced -- each time a line starts, ends or is given up (:func:`sound`).
    sound_at: float = 0.0
    sound_event: Optional[asyncio.Event] = None
    #: Replies of this turn that closed short of what the model wrote: why
    #: (its finish reason, or the time budget) and what was left unsaid
    #: (:func:`reply_closed`).
    closures: List[Dict[str, Any]] = field(default_factory=list)
    #: The id of the words this turn answers (:func:`turn`'s *utterance*).
    utterance: str = ""
    #: The looks at the screen this turn asked for: the screen gate's answer
    #: (caller, profile, reason) and how the look ended (:func:`looked`).
    looks: List[Dict[str, Any]] = field(default_factory=list)
    #: The actions this turn's steps carried out and how each ended
    #: (:func:`acted`): structure only.
    acts: List[Dict[str, Any]] = field(default_factory=list)
    #: This turn's identifier on the event spine (``v-N``, ``turn_spine.allocate``):
    #: what every sense's ledger names it by. None: the spine had none to give.
    ref: Optional[str] = None

    def at(self, moment: Optional[float] = None) -> float:
        return round(((moment if moment is not None else time.monotonic()) - self.started) * 1000.0, 1)


_TURNS: Dict[str, _Turn] = {}
#: A voice id that speaks for a turn -> that turn's id (:func:`voiced_as`);
#: forgotten with the turn.
_VOICES: Dict[str, str] = {}
_BY_TRACE: Dict[str, str] = {}
#: The root span's context of each turn that was interrupted, kept after the
#: turn ends so the turn that goes on with its work can link to it. Bounded.
_INTERRUPTED: "Dict[str, Any]" = {}
_INTERRUPTED_KEPT = 16
_WRITE_LOCK = threading.Lock()


class _Exporter:
    """Routes each finished span of a turn's trace to that turn."""

    def export(self, spans: List[Any]) -> None:
        for s in spans:
            turn_id = _BY_TRACE.get(getattr(s.context, "trace_id", ""))
            entry = _TURNS.get(turn_id or "")
            if entry is None or s is entry.span:
                continue
            entry.open.pop(s.context.span_id, None)
            start = getattr(s.context, "start_time", entry.started)
            attrs = {k: v for k, v in (s.context.attributes or {}).items() if k != "service.name"}
            # Its own id and the stage it was opened under -- the tracer's
            # current span when it began (a contextvar: each task and each
            # hedged request its own) -- so which stage holds which is
            # RECORDED, not guessed from the times (:func:`unattributed`).
            owner = entry.owners.pop(s.context.span_id, "")
            entry.spans.append({"name": s.context.operation_name, "start_ms": entry.at(start),
                                "ms": round(s.duration_ms or 0.0, 1), "status": s.status.value,
                                "id": s.context.span_id, "parent": s.context.parent_span_id or "",
                                **({"opened_in": owner} if owner else {}),
                                **({"attrs": attrs} if attrs else {})})


def _tracer() -> Any:
    """The process's tracer, with this module's exporter on it exactly once
    (asked of the tracer itself: a flag here could disagree with it)."""
    from backend.core.tracing import get_tracer
    tracer = get_tracer()
    if not any(isinstance(e, _Exporter) for e in getattr(tracer, "_exporters", ())):
        tracer.add_exporter(_Exporter())
    return tracer


def _current() -> Optional[_Turn]:
    try:
        from backend.core.tracing import get_tracer
        trace_id = get_tracer().get_current_trace_id()
    except Exception:  # noqa: BLE001
        return None
    return _TURNS.get(_BY_TRACE.get(trace_id or "", ""))


def _of(turn_id: str) -> Optional[_Turn]:
    """The turn a line key (``<command_id>#<n>``) or id belongs to -- its
    own, or a voice that speaks for it (:func:`voiced_as`)."""
    base = str(turn_id).split("#", 1)[0]
    return (_TURNS.get(turn_id) or _TURNS.get(base)
            or _TURNS.get(_VOICES.get(str(turn_id)) or _VOICES.get(base) or ""))


def voiced_as(voice_id: str, *, turn_id: str = "") -> bool:
    """Lines spoken under *voice_id* are turn *turn_id*'s (default: the
    current one's): its lines sent, started and finished, and its first
    sound. For something a turn says under an id of its own -- an approval's
    question keeps what was heard of it apart from the turn's reply -- which
    was otherwise invisible here: the turn "said nothing" for as long as
    JARVIS was asking. True when a turn took it. NEVER raises."""
    entry = _of(turn_id) if turn_id else _current()
    if entry is None or not voice_id or str(voice_id) in _TURNS:
        return False
    _VOICES[str(voice_id)] = entry.turn_id
    return True


class Prelude:
    """The stages of a turn that run BEFORE its trace can open -- the turn is
    measured from when its words arrived, but what decides whether there is a
    turn at all (who spoke, a second hearing, the barge-in verdict) runs
    first. Timed here (``with prelude.stage("second_hearing"):``) and handed
    to :func:`turn`, they are stages of the turn like any other.

    2026-11-27: 23 of 29 live turns had 1.2-5 s "of turn has no name -- after
    its start, before spatial_route": every stage before the trace opened
    was invisible, so the trace could only say that time had gone."""

    def __init__(self) -> None:
        self.stages: List[Dict[str, Any]] = []

    @contextlib.contextmanager
    def stage(self, name: str, **attributes: Any) -> Any:
        """Time one stage (the enclosed block; it may contain awaits)."""
        began, status, owner = time.monotonic(), "ok", opened_in()
        try:
            yield
        except asyncio.TimeoutError:
            status = "timeout"
            raise
        except BaseException:
            status = "error"
            raise
        finally:
            self.stages.append({"name": name, "began": began, "ended": time.monotonic(), "status": status,
                                "opened_in": owner,
                                "attrs": {k: str(v) for k, v in attributes.items() if v is not None}})


def _preceded(entry: _Turn, prelude: Optional[Prelude], speaker: Any = None) -> None:
    """*prelude*'s stages, recorded as the turn's own (their own ids, held by
    the turn), measured from when its words arrived; and :data:`SPEAKER_KNOWN`,
    whenever *speaker*'s check -- begun before the turn -- is answered."""
    if speaker is not None:
        speaker.when_answered(lambda moment: milestone(SPEAKER_KNOWN, turn_id=entry.turn_id, moment=moment))
    for i, s in enumerate(prelude.stages if prelude is not None else ()):
        entry.spans.append({"name": s["name"], "start_ms": entry.at(s["began"]),
                            "ms": round(max(s["ended"] - s["began"], 0.0) * 1000.0, 1), "status": s["status"],
                            "id": f"prelude-{i}", "parent": "",
                            **({"opened_in": s["opened_in"]} if s.get("opened_in") else {}),
                            **({"attrs": s["attrs"]} if s["attrs"] else {})})


@contextlib.asynccontextmanager
async def turn(turn_id: str, *, text: str = "", speech_started: Optional[float] = None,
               speech_ms: Optional[float] = None, words_at: Optional[float] = None,
               speech_ended_ago_ms: Optional[float] = None, prelude: Optional[Prelude] = None,
               utterance: str = "", speaker: Any = None, **facts: Any):
    """Trace the spoken turn *turn_id* while the enclosed command runs.
    *speech_started* / *words_at* are monotonic times (when the user began
    speaking, when the words arrived); *speech_ms* how long they spoke.
    *speech_ended_ago_ms*: how long before the words were sent the user
    stopped speaking, measured by the audio daemon on its own clock -- the
    end-of-speech-to-words figure itself; without it (an older daemon) the
    figure is inferred from the other three. *prelude*: the stages that ran
    before this was opened (:class:`Prelude`). *utterance*: the id of the
    words this turn answers (the voice loop's ``Utterance.turn_id``) -- what
    another ledger of the same words keys by (``hearing_outcomes``' ``turn``),
    kept so the two can be joined. *speaker*: the check of who spoke them
    (``voice_gate.SpeakerCheck``); when it is answered is a moment of the turn."""
    if not enabled():
        yield None
        return
    arrived = words_at if words_at is not None else time.monotonic()
    entry = _Turn(turn_id=turn_id, text=text[:200], started=arrived, wall=time.time(), utterance=str(utterance or ""))
    if isinstance(speech_ended_ago_ms, (int, float)) and speech_ended_ago_ms >= 0:
        entry.speech["end_of_speech_to_words_ms"] = round(float(speech_ended_ago_ms), 1)
    if speech_started is not None:
        entry.speech["since_speech_start_ms"] = round((arrived - speech_started) * 1000.0, 1)
        if speech_ms is not None and "end_of_speech_to_words_ms" not in entry.speech:
            entry.speech["speech_ms"] = round(float(speech_ms), 1)
            # From the end of the user's speech to the words arriving: the
            # end-of-turn decision and the recogniser's final result. A
            # negative figure is a measurement that does not add up (the
            # speech lasted longer than the time since its onset was seen),
            # never a fact: it is reported as unmeasured, with the inputs kept.
            gap = (arrived - speech_started) * 1000.0 - float(speech_ms)
            if gap >= 0:
                entry.speech["end_of_speech_to_words_ms"] = round(gap, 1)
            else:
                entry.speech["end_of_speech_to_words_unmeasured"] = round(gap, 1)
    entry.speech.update({k: v for k, v in facts.items() if v is not None})
    _preceded(entry, prelude, speaker)
    try:
        tracer = _tracer()
        entry.span = tracer.start_span(ROOT, attributes={"turn_id": turn_id})
    except Exception:  # noqa: BLE001 -- unmeasured is better than broken
        logger.debug("[TurnTrace] tracer unavailable", exc_info=True)
        yield None
        return
    _register(entry)
    entry.root_task = asyncio.current_task()
    entry.settled = asyncio.Event()
    try:
        async with entry.span:
            expect(FIRST_SOUND, entry=entry)
            entry.watchdog = asyncio.ensure_future(_watch(entry))
            try:
                yield entry
                entry.outcome = entry.outcome or "answered"
            except asyncio.CancelledError:
                entry.outcome = "cancelled"
                raise
            except BaseException as exc:
                entry.outcome = f"failed: {type(exc).__name__}"
                raise
    finally:
        entry.ended = time.monotonic()
        entry.milestones.setdefault(DONE, entry.at(entry.ended))
        _maybe_settled(entry)
        asyncio.ensure_future(_finish(entry))


def _register(entry: _Turn) -> None:
    """*entry* is the running turn of its id and its trace; it takes its
    ``v-N`` on the event spine, is remembered by it, and says it began
    (``turn_spine``: a pop and an enqueue; NEVER raises)."""
    _TURNS[entry.turn_id] = entry
    _BY_TRACE[entry.span.context.trace_id] = entry.turn_id
    from backend.core import turn_spine
    entry.ref = turn_spine.allocate()
    turn_spine.remember(entry.ref, turn_id=entry.turn_id, utterance=entry.utterance)
    from backend.core.run_id import RUN
    turn_spine.opened(entry.ref, turn_id=entry.turn_id, utterance=entry.utterance, session=RUN)


def current_ref() -> Optional[str]:
    """The ``v-N`` of the turn running in this context; None outside a turn
    (or one the spine gave no identifier). What a sense's ledger stamps on
    what it keeps, so it joins the turn. NEVER raises."""
    try:
        entry = _current()
    except Exception:  # noqa: BLE001
        return None
    return entry.ref if entry is not None else None


def ref_of(*, turn_id: str = "", utterance: str = "") -> Optional[str]:
    """The ``v-N`` of the turn named *turn_id*, or of the one that answered
    the words *utterance* -- also after it ended, while this process
    remembers it (``turn_spine.recall``). For a ledger written outside the
    turn it is about. NEVER raises."""
    try:
        from backend.core import turn_spine
        return turn_spine.recall(turn_id=turn_id, utterance=utterance)
    except Exception:  # noqa: BLE001
        return None


def speaker_not_admitted(action: str) -> str:
    """The outcome of a turn whose speaker was not let through (the voice
    gate's *action*: asked again, or dropped). Its words may be anyone's in
    the room: the trace keeps them out (:func:`as_record`)."""
    return f"{_NOT_ADMITTED_PREFIX}{action}"


#: What every not-admitted outcome begins with (:func:`speaker_not_admitted`).
_NOT_ADMITTED_PREFIX = "speaker_"


def words_kept(outcome: str) -> bool:
    """Whether a turn that ended so keeps its words in the trace: not when its
    speaker was not let through. NEVER raises."""
    return not str(outcome).startswith(_NOT_ADMITTED_PREFIX)


def set_outcome(outcome: str) -> None:
    entry = _current()
    if entry is not None:
        entry.outcome = str(outcome)


def _open(entry: _Turn, name: str, attributes: Dict[str, Any]) -> Any:
    s = _tracer().start_span(name, attributes={k: str(v) for k, v in attributes.items() if v is not None})
    entry.open[s.context.span_id] = (name, s.context.start_time)
    owner = opened_in()
    if owner:
        entry.owners[s.context.span_id] = owner
    return s


def span(name: str, **attributes: Any) -> Any:
    """A stage of the current turn, as a (sync or async) context manager;
    outside a turn, nothing."""
    entry = _current()
    if entry is None:
        return _nothing()
    try:
        return _open(entry, name, attributes)
    except Exception:  # noqa: BLE001
        return _nothing()


def start(name: str, **attributes: Any) -> Any:
    """A stage that cannot be a ``with`` block -- an async generator, whose
    context is the consumer's between yields: started here, ended by
    :func:`finish`. It is NOT the current span (nothing nests under it).
    None outside a turn."""
    entry = _current()
    if entry is None:
        return None
    try:
        return _open(entry, name, attributes)
    except Exception:  # noqa: BLE001
        return None


def finish(span_obj: Any, error: Optional[BaseException] = None) -> None:
    """End a stage begun with :func:`start` (None: nothing). NEVER raises."""
    if span_obj is None:
        return
    try:
        span_obj.__exit__(type(error) if error else None, error, None)
    except Exception:  # noqa: BLE001
        logger.debug("[TurnTrace] stage not finished", exc_info=True)


class _Both:
    """A no-op usable with ``with`` and ``async with``."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: Any) -> None:
        return None

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_: Any) -> None:
        return None


def _nothing() -> _Both:
    """A no-op that serves both ``with`` and ``async with``."""
    return _Both()


def annotate(span_obj: Any, **attributes: Any) -> None:
    """Attributes for *span_obj* (a span from :func:`span`; a no-op ignores it)."""
    setter = getattr(span_obj, "set_attribute", None)
    if setter is None:
        return
    for key, value in attributes.items():
        if value is not None:
            setter(key, value)


def milestone(name: str, *, turn_id: str = "", once: bool = True, moment: Optional[float] = None) -> None:
    """Record that the current turn (or *turn_id*'s) reached *name* now, or at
    *moment* (monotonic) for work that began before the turn did."""
    entry = _of(turn_id) if turn_id else _current()
    if entry is None or (once and name in entry.milestones):
        return
    entry.milestones[name] = entry.at(moment)
    entry.expected.pop(name, None)
    from backend.core import turn_spine
    turn_spine.milestone(entry.ref, name, entry.milestones[name])


def expect(name: str, *, within_s: Optional[float] = None, entry: Optional[_Turn] = None) -> None:
    """Arm the watchdog: *name* is late after *within_s* (default: its
    ``JARVIS_TURN_WATCHDOG`` deadline; a milestone with none is not watched)."""
    entry = entry or _current()
    if entry is None or name in entry.milestones:
        return
    seconds = within_s if within_s is not None else watch_deadlines().get(name)
    if seconds:
        entry.expected.setdefault(name, time.monotonic() + float(seconds))


# -- an interruption, and the turn that goes on from it -------------------------------------------

def _clip(text: str, limit: int, *, tail: bool = False) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else (text[-limit:] if tail else text[:limit])


def interruption(turn_id: str = "", *, kind: str, heard: str = "", unsaid: str = "",
                 word_index: Optional[int] = None) -> None:
    """The user stopped turn *turn_id* (default: the current one): *kind*
    says how (a barge-in, a continuation of their own sentence), *heard* what
    of JARVIS's reply reached them and *unsaid* what had been handed to the
    voice and did not. Recorded once per turn, at the moment it happens, on
    the turn's record and as an event of its root span; the turn that goes on
    with its work links to it (:func:`continues`). NEVER raises."""
    entry = _of(turn_id) if turn_id else _current()
    if entry is None or entry.interruption:
        return
    try:
        limit = int(_num("JARVIS_TURN_TRACE_DELTA_CHARS", 160, 0, 4000))
        entry.interruption = {
            "kind": str(kind), "at_ms": entry.at(), "heard_chars": len(heard or ""),
            "unsaid_chars": len(unsaid or ""), "heard_tail": _clip(heard, limit, tail=True),
            "unsaid_head": _clip(unsaid, limit),
            **({"word_index": int(word_index)} if isinstance(word_index, int) else {}),
        }
        if entry.span is not None:
            entry.span.add_event("interrupted", {k: str(v) for k, v in entry.interruption.items()})
            _INTERRUPTED[entry.turn_id] = entry.span.context
            while len(_INTERRUPTED) > _INTERRUPTED_KEPT:
                del _INTERRUPTED[next(iter(_INTERRUPTED))]
    except Exception:  # noqa: BLE001 -- unmeasured is better than broken
        logger.debug("[TurnTrace] interruption not recorded", exc_info=True)


def reply_closed(turn_id: str = "", *, reason: str, unsaid: str, source: str = "") -> None:
    """A reply of turn *turn_id* (default: the current one) was cut by
    *reason* -- the model's finish reason ("length"), or its time budget --
    while a sentence was still being written: it closed on its last complete
    sentence and *unsaid* was not said (``speech_segments``). Recorded on the
    turn's record and as an event of its root span. NEVER raises."""
    entry = _of(turn_id) if turn_id else _current()
    if entry is None:
        return
    try:
        limit = int(_num("JARVIS_TURN_TRACE_DELTA_CHARS", 160, 0, 4000))
        closure = {"reason": str(reason), "at_ms": entry.at(), "source": str(source),
                   "unsaid_chars": len(unsaid or ""), "unsaid_head": _clip(unsaid, limit)}
        entry.closures.append(closure)
        if entry.span is not None:
            entry.span.add_event("reply_closed", {k: str(v) for k, v in closure.items()})
    except Exception:  # noqa: BLE001 -- unmeasured is better than broken
        logger.debug("[TurnTrace] reply closure not recorded", exc_info=True)


#: How a look the gate let through can end without an answer: a closed list,
#: so a look's record never carries the model's words or an error's text.
LOOK_FAILURES = ("withheld", "http", "timeout", "unreachable", "empty_answer", "reasoning_only", "error")


def looked(turn_id: str = "", *, caller: str, profile: str, reason: str, role: str = "",
           ms: float = 0.0, ok: bool, failure: str = "") -> None:
    """Turn *turn_id* (default: the current one) looked at the screen: the
    screen gate's answer for *caller* under *profile* (*reason*: a
    ``frame_gate.Reason`` value -- "allowed", or why the picture was
    withheld), what the look was for (*role*), how long it took and whether
    it was answered (*ok*; when not, *failure*, one of :data:`LOOK_FAILURES`,
    anything else being "error"). Structure only: names, a closed reason and
    numbers -- the record a sense reads (:func:`structure`).

    Outside a turn it is NOT recorded, by design: such a look was asked by
    nothing the user said, and a turn's look is what this ledger is for. The
    looks JARVIS makes on its own (caller ``ghost_watch`` / ``vision_sensor``)
    are kept with the gate's answer by ``backend.vision.observation_ledger``.
    NEVER raises."""
    entry = _of(turn_id) if turn_id else _current()
    if entry is None:
        return
    try:
        look: Dict[str, Any] = {"at_ms": entry.at(), "caller": str(caller), "profile": str(profile),
                                "reason": str(reason), "role": str(role or ""),
                                "ms": round(max(float(ms), 0.0), 1), "ok": bool(ok)}
        if not ok:
            look["failure"] = failure if failure in LOOK_FAILURES else "error"
        entry.looks.append(look)
        if entry.span is not None:
            entry.span.add_event("looked", {k: str(v) for k, v in look.items()})
        from backend.core import turn_spine
        turn_spine.look(entry.ref, look)
    except Exception:  # noqa: BLE001 -- unmeasured is better than broken
        logger.debug("[TurnTrace] look not recorded", exc_info=True)


def acted(turn_id: str = "", *, action: str, ok: bool, continues: bool = False, app: str = "") -> None:
    """A step of turn *turn_id* (default: the current one) carried out
    *action* -- the capability it ran under -- and it succeeded (*ok*) or
    not, and whether, succeeding, it left something working for the user
    after the turn (*continues*: the action's contract declares it,
    ``ActionContract.continues``), and the application it acted in (*app*:
    an argument its contract names as an app, never a window, file or
    person). A stage's status says only whether it RAISED; a refused or
    failed action returns, and is "ok" there. Structure only: a capability's
    name, an app's name and two flags. Outside a turn, nothing.
    NEVER raises."""
    entry = _of(turn_id) if turn_id else _current()
    if entry is None or not str(action or "").strip():
        return
    try:
        act = {"at_ms": entry.at(), "action": str(action).strip(), "ok": bool(ok),
               "continues": bool(ok) and bool(continues)}
        if str(app or "").strip():
            act["app"] = str(app).strip()
        entry.acts.append(act)
        if entry.span is not None:
            entry.span.add_event("acted", {k: str(v) for k, v in act.items()})
        from backend.core import turn_spine
        turn_spine.act(entry.ref, act)
    except Exception:  # noqa: BLE001 -- unmeasured is better than broken
        logger.debug("[TurnTrace] action not recorded", exc_info=True)


def continues(turn_id: str, *, how: str) -> None:
    """The current turn goes on with what the interrupted turn *turn_id* was
    doing -- *how*: its task redirected by the user's new words, or simply
    resumed after an acknowledgement. The two turns are separate traces (each
    begun by its own words); this one's root span is linked to that one's, and
    its record names it. NEVER raises."""
    entry = _current()
    if entry is None or not turn_id:
        return
    try:
        entry.continued = {"turn_id": str(turn_id), "how": str(how), "at_ms": entry.at()}
        earlier_ref = ref_of(turn_id=str(turn_id))
        if earlier_ref:
            entry.continued["ref"] = earlier_ref
        earlier = _INTERRUPTED.get(str(turn_id))
        if earlier is not None and entry.span is not None:
            entry.span.add_link(earlier, {"relation": "continues", "how": str(how), "turn_id": str(turn_id)})
            entry.continued["trace_id"] = earlier.trace_id
    except Exception:  # noqa: BLE001
        logger.debug("[TurnTrace] continuation not recorded", exc_info=True)


# -- what JARVIS says ---------------------------------------------------------------------------

SOUNDING = "sounding"
QUIET = "quiet"
UNTRACED = "untraced"


def _sound_changed(entry: _Turn) -> None:
    waiting, entry.sound_event = entry.sound_event, None
    if waiting is not None:
        waiting.set()


def sound(turn_id: str = "") -> Tuple[str, float]:
    """Is JARVIS's voice in turn *turn_id* (default: the current one) now?
    ``(SOUNDING, 0.0)`` while a line is being said or waits to be;
    ``(QUIET, seconds)`` since the last one ended -- or since the words
    arrived, when nothing has been said yet; ``(UNTRACED, 0.0)`` outside a
    turn. NEVER raises."""
    entry = _of(turn_id) if turn_id else _current()
    if entry is None:
        return UNTRACED, 0.0
    if entry.lines["sent"] > entry.lines["finished"]:
        return SOUNDING, 0.0
    return QUIET, max(0.0, time.monotonic() - (entry.sound_at or entry.started))


def feedback(*, stage: str, text: str = "", said: bool = False, why: str = "", turn_id: str = "") -> None:
    """A cue the turn was asked for before its answer (``progress_feedback``):
    which, whether it was said, why not, and when. NEVER raises."""
    entry = _of(turn_id) if turn_id else _current()
    if entry is None:
        return
    entry.feedback.append({"stage": stage, "at_ms": round(entry.at(time.monotonic()), 1), "said": bool(said),
                           **({"text": text} if text else {}), **({"why": why} if why else {})})


def lines_sent(turn_id: str = "") -> int:
    """How many lines turn *turn_id* (default: the current one) has handed
    to the voice so far; 0 outside a turn."""
    entry = _of(turn_id) if turn_id else _current()
    return int(entry.lines["sent"]) if entry is not None else 0


async def sound_changes(timeout: Optional[float], turn_id: str = "") -> bool:
    """Wait until a line of the turn starts, ends or is given up -- at most
    *timeout* seconds (None: until it does). True when one did. Outside a
    turn nothing ever changes: the time simply passes."""
    entry = _of(turn_id) if turn_id else _current()
    if entry is None:
        event = asyncio.Event()
    else:
        if entry.sound_event is None:
            entry.sound_event = asyncio.Event()
        event = entry.sound_event
    try:
        await asyncio.wait_for(event.wait(), timeout=timeout)
        return True
    except asyncio.TimeoutError:
        return False


def line_sent(turn_id: str) -> None:
    entry = _of(turn_id)
    if entry is not None:
        entry.lines["sent"] += 1
        milestone(FIRST_LINE, turn_id=entry.turn_id)
        _sound_changed(entry)


def line_not_taken(turn_id: str) -> None:
    """A line counted by :func:`line_sent` that the voice then did not take:
    nothing will ever say it started or finished, so it is not waited for."""
    entry = _of(turn_id)
    if entry is not None and entry.lines["sent"] > entry.lines["finished"]:
        entry.lines["sent"] -= 1
        _sound_changed(entry)
        _maybe_settled(entry)


def line_started(request_id: str) -> None:
    entry = _of(request_id)
    if entry is None:
        return
    entry.lines["started"] += 1
    milestone(FIRST_SOUND, turn_id=entry.turn_id)
    _sound_changed(entry)


def line_finished(request_id: str, *, gaps: int = 0, gap_ms: float = 0.0, played_ms: float = 0.0,
                  gap_queued_ms: float = 0.0, gap_render_ms: float = 0.0, queue_wait_max_ms: float = 0.0) -> None:
    """A line left the speaker, with how it played (``mac_audio_link.playback_quality``)."""
    entry = _of(request_id)
    if entry is None:
        return
    entry.lines["finished"] += 1
    p = entry.playback
    p["gaps"] += int(gaps or 0)
    for key, v in (("gap_ms", gap_ms), ("played_ms", played_ms), ("gap_queued_ms", gap_queued_ms),
                   ("gap_render_ms", gap_render_ms)):
        p[key] += float(v or 0.0)
    p["queue_wait_max_ms"] = max(p["queue_wait_max_ms"], float(queue_wait_max_ms or 0.0))
    entry.sound_at = time.monotonic()
    _sound_changed(entry)
    _maybe_settled(entry)


def _maybe_settled(entry: _Turn) -> None:
    if entry.ended is not None and entry.lines["finished"] >= entry.lines["sent"] and entry.settled is not None:
        entry.settled.set()


# -- the watchdog -------------------------------------------------------------------------------

async def _watch(entry: _Turn) -> None:
    dumps = 0
    try:
        while entry.ended is None:
            now = time.monotonic()
            late = sorted(name for name, deadline in entry.expected.items() if now >= deadline)
            if late and dumps < max_dumps():
                dumps += 1
                _dump(entry, late)
                for name in late:
                    entry.expected[name] = now + repeat_s()
            pending = [d for d in entry.expected.values()]
            wait = max(0.05, min(pending) - time.monotonic()) if pending else repeat_s()
            await asyncio.sleep(min(wait, repeat_s()))
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001 -- the watchdog never takes the turn down
        logger.debug("[TurnTrace] watchdog failed", exc_info=True)


def _dump(entry: _Turn, late: List[str]) -> None:
    chain = await_chain(entry.root_task) if entry.root_task is not None else []
    open_spans = _open_spans(entry)
    entry.stalls.append({"at_ms": entry.at(), "late": late, "open": open_spans, "waiting_on": chain})
    logger.warning("[TurnTrace] %s: %s late at %.1fs; open: %s; parked at: %s", entry.turn_id,
                   ", ".join(late), entry.at() / 1000.0, " > ".join(open_spans) or "-", parked_at(chain))


def _open_spans(entry: _Turn) -> List[str]:
    """The stages still open in the turn, oldest first, with their ages."""
    now = time.monotonic()
    return [f"{name} ({(now - began):.1f}s)" for name, began in sorted(entry.open.values(), key=lambda v: v[1])]


# -- writing it ---------------------------------------------------------------------------------

def _forget(entry: _Turn) -> None:
    """*entry* is no longer a running turn: not by its id, a voice or its trace."""
    _TURNS.pop(entry.turn_id, None)
    for voice in [v for v, turn_id in _VOICES.items() if turn_id == entry.turn_id]:
        del _VOICES[voice]
    if entry.span is not None:
        _BY_TRACE.pop(entry.span.context.trace_id, None)


async def _finish(entry: _Turn) -> None:
    if entry.watchdog is not None:
        entry.watchdog.cancel()
    try:
        if entry.settled is not None:
            await asyncio.wait_for(entry.settled.wait(), timeout=linger_s())
    except asyncio.TimeoutError:
        pass
    _forget(entry)
    record = as_record(entry)
    logger.info("[TurnTrace] %s", summary(record))
    from backend.core import turn_spine
    turn_spine.settled(entry.ref, record, continues=entry.continued.get("ref"))
    for gap in (record.get("unattributed") or ())[:3]:
        logger.warning("[TurnTrace] %s: %.1fs of %s has no name -- after %s, before %s (at %.1fs). "
                       "Whatever ran there is not a stage of the trace.", entry.turn_id, gap["ms"] / 1000.0,
                       gap["in"], gap["after"], gap["before"], gap["from_ms"] / 1000.0)
    try:
        # On the trace file's ONE writer thread, in the order turns finish:
        # with a thread per write (asyncio.to_thread), two turns finishing
        # together were written in either order (2026-11-23). Once shutdown
        # has closed the persistent writer pool, run any late final trace on a
        # transient daemon worker instead of re-opening a non-daemon pool.
        writer = _writer()
        if writer is not None:
            kept = await asyncio.get_running_loop().run_in_executor(writer, _keep, trace_path(), record)
        else:
            kept = await _run_transient_keep(trace_path(), record)
        entry.written = True
        for told in list(_WRITTEN):
            try:
                told(kept)
            except Exception:  # noqa: BLE001 -- a trace never fails on who reads it
                logger.debug("[TurnTrace] a reader of written traces failed", exc_info=True)
    except Exception:  # noqa: BLE001
        logger.warning("[TurnTrace] trace for %s not written", entry.turn_id, exc_info=True)


def unattributed_s() -> float:
    """How long a stretch of a turn may go unnamed before it is flagged
    (``JARVIS_TURN_TRACE_GAP_S``; 0 switches the check off)."""
    return _num("JARVIS_TURN_TRACE_GAP_S", 1.0, 0.0, 600.0)


def unattributed(spans: List[Dict[str, Any]], end_ms: float, *, at_least_ms: Optional[float] = None,
                 tolerance_ms: float = 2.0) -> List[Dict[str, Any]]:
    """The stretches of a turn that no stage accounts for.

    A stage that has stages inside it is only a heading: its time is
    explained by what is inside. So, for the turn itself (0 to *end_ms*) and
    for every stage that contains others, each stretch not covered by a
    contained stage, at least *at_least_ms* long (default
    :func:`unattributed_s`): ``{"in", "from_ms", "ms", "after", "before"}``,
    longest first. A stage with nothing inside it is taken at its word -- a
    model call, a wait for the user's answer.

    Which stage is inside which is the stage it was OPENED under (each
    span's recorded ``parent``); a stage whose parent is not among them is
    the turn's. Stages inside one parent may overlap (a hedged request and
    the one it races): their union is what is explained. Only a record kept
    before parents were recorded is read from the times (the smallest stage
    whose interval holds another's) -- which made the hedge's own leg a child
    of the leg it raced and called that leg's wait "no name" (2026-11-25
    13:18: "2.5s of brain.fast has no name"). 2026-11-23: ten seconds inside
    ``step.operate_app`` had no name at all, and nothing said so -- the
    turn's slowest stage was simply "operate_app 12.9s"."""
    limit = unattributed_s() * 1000.0 if at_least_ms is None else float(at_least_ms)
    if limit <= 0:
        return []
    nodes = [{"name": "turn", "a": 0.0, "b": max(float(end_ms), 0.0), "kids": []}]
    for s in spans or ():
        try:
            a = float(s["start_ms"])
            nodes.append({"name": str(s["name"]), "a": a, "b": a + max(float(s["ms"]), 0.0), "kids": [],
                          "id": s.get("id"), "parent": s.get("parent")})
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    root = nodes[0]
    root["b"] = max([root["b"]] + [n["b"] for n in nodes[1:]])
    placed: List[Dict[str, Any]] = [root]
    if nodes[1:] and all(n["id"] for n in nodes[1:]):
        # Recorded: each stage under the one it was opened under.
        by_id = {n["id"]: n for n in nodes[1:]}
        for node in nodes[1:]:
            holder = by_id.get(node["parent"]) if node["parent"] != node["id"] else None
            (holder or root)["kids"].append(node)
            placed.append(node)
    else:
        # A record kept before parents were: read from the times. Longest
        # first: a stage's parent is the smallest stage placed before it that holds it.
        ordered = sorted(nodes[1:], key=lambda n: (-(n["b"] - n["a"]), n["a"]))
        for node in ordered:
            holders = [(p["b"] - p["a"], -at, p) for at, p in enumerate(placed)
                       if p["a"] - tolerance_ms <= node["a"] and node["b"] <= p["b"] + tolerance_ms]
            # The smallest holder; of two the same length (a stage that lasts the
            # whole turn), the one placed later -- the inner one.
            parent = min(holders, key=lambda h: h[:2])[2] if holders else root
            parent["kids"].append(node)
            placed.append(node)
    found: List[Dict[str, Any]] = []
    for parent in placed:
        kids = sorted(parent["kids"], key=lambda n: n["a"])
        if not kids:
            continue
        at, after = parent["a"], "its start"
        for kid in kids:
            if kid["a"] - at >= limit:
                found.append({"in": parent["name"], "from_ms": round(at, 1), "ms": round(kid["a"] - at, 1),
                              "after": after, "before": kid["name"]})
            if kid["b"] > at:
                at, after = kid["b"], kid["name"]
        if parent["b"] - at >= limit:
            found.append({"in": parent["name"], "from_ms": round(at, 1), "ms": round(parent["b"] - at, 1),
                          "after": after, "before": "its end"})
    return sorted(found, key=lambda g: -g["ms"])


def as_record(entry: _Turn) -> Dict[str, Any]:
    spans = sorted(entry.spans, key=lambda s: s["start_ms"])
    try:
        ended = entry.at(entry.ended) if entry.ended is not None else max(
            [0.0] + [s["start_ms"] + s["ms"] for s in spans])
        unnamed = unattributed(spans, ended)
    except Exception:  # noqa: BLE001 -- unmeasured is better than broken
        logger.debug("[TurnTrace] unattributed time not measured", exc_info=True)
        unnamed = []
    # A speaker not let through may be anyone in the room: their words are
    # not kept (live 2026-11-28: the rejected turns' words were in the file).
    from backend.core.run_id import RUN
    return {"schema": "turn_trace.1", "turn_id": entry.turn_id, "session": RUN,
            **({"ref": entry.ref} if entry.ref else {}),
            **({"utterance": entry.utterance} if entry.utterance else {}),
            "text": entry.text if words_kept(entry.outcome) else "",
            "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(entry.wall)),
            "outcome": entry.outcome, "speech": entry.speech, "milestones": entry.milestones,
            "spans": spans, **({"unattributed": unnamed} if unnamed else {}), "lines": entry.lines,
            "playback": {k: round(v, 1) for k, v in entry.playback.items()}, "stalls": entry.stalls,
            **({"feedback": entry.feedback} if entry.feedback else {}),
            **({"interruption": entry.interruption} if entry.interruption else {}),
            **({"continues": entry.continued} if entry.continued else {}),
            **({"closed": entry.closures} if entry.closures else {}),
            **({"looks": entry.looks} if entry.looks else {}),
            **({"acts": entry.acts} if entry.acts else {})}


#: What of a stage is structure: its name, when, how long, how it ended and
#: what it was opened under -- and, when the record has it, the code that
#: opened it (``path in function``, :func:`opened_in`). Its attributes (model
#: names, app names, counts) are not read by a sense.
_STAGE_STRUCTURE = ("name", "start_ms", "ms", "status", "id", "parent")
_STAGE_PLACE = "opened_in"

#: What of a look is structure (:func:`looked`): all of it -- names, a closed
#: reason, numbers. Named so a field added to a look is not read by accident.
_LOOK_STRUCTURE = ("at_ms", "caller", "profile", "reason", "role", "ms", "ok", "failure")
_ACT_STRUCTURE = ("at_ms", "action", "ok", "continues", "app")


def structure(record: Mapping[str, Any]) -> Dict[str, Any]:
    """*record* as a sense may read it: when, which run, how it ended, its
    stages (name, time, status), milestones, unnamed stretches, what was
    late and where the turn was parked, its looks at the screen
    (:func:`looked`: the gate's caller, profile and reason) and the actions
    its steps carried out (:func:`acted`). NEVER the words, the speech figures
    or a stage's attributes -- a sense reads the shape of a turn."""
    late = [{"at_ms": s.get("at_ms"), "late": list(s.get("late") or ()),
             "parked_at": parked_at(list(s.get("waiting_on") or ()))}
            for s in record.get("stalls") or () if isinstance(s, Mapping)]
    return {"schema": record.get("schema"), "turn_id": record.get("turn_id"), "ref": record.get("ref") or None,
            "at": record.get("at"),
            "session": str(record.get("session") or ""), "utterance": str(record.get("utterance") or ""),
            "outcome": record.get("outcome"),
            "milestones": dict(record.get("milestones") or {}),
            "spans": [{**{k: s.get(k) for k in _STAGE_STRUCTURE},
                       **({_STAGE_PLACE: str(s[_STAGE_PLACE])} if s.get(_STAGE_PLACE) else {})}
                      for s in record.get("spans") or () if isinstance(s, Mapping)],
            "unattributed": [dict(g) for g in record.get("unattributed") or () if isinstance(g, Mapping)],
            "late": late,
            "looks": [{k: g[k] for k in _LOOK_STRUCTURE if k in g} for g in record.get("looks") or ()
                      if isinstance(g, Mapping)],
            "acts": [{k: a[k] for k in _ACT_STRUCTURE if k in a} for a in record.get("acts") or ()
                     if isinstance(a, Mapping)]}


def records(path: Optional[Path] = None, *, kept: Any = None) -> List[Dict[str, Any]]:
    """The kept turns, oldest first, as :func:`structure` -- the ledger's own
    reader (both files of the ring). A line that cannot be read is skipped;
    no file is no turns. Blocking (file reads): call it off the event loop.
    NEVER raises.

    *kept* (:func:`kept_turns`): a reader's own memory of the ring. Only what
    was appended since that reader's last read is read from disk; the turns
    returned are the same."""
    live = trace_path() if path is None else Path(path)
    if kept is not None:
        return kept.records(ring_parts(live))
    return [structure(record) for record in ring_records(live)]


def kept_turns() -> Any:
    """A reader's own memory of the kept turns, for :func:`records`
    (``ledger_cursor.Kept``: each file of the ring by its identity, how far it
    was read, and its turns as :func:`structure` -- never the words). In
    memory only, bounded by the ring."""
    from backend.core import ledger_cursor
    return ledger_cursor.Kept(structure)


def ring_parts(path: Path) -> Tuple[Path, Path]:
    """The files of the ring *path* (:func:`append_ring`), oldest first: its
    older file, then itself."""
    live = Path(path)
    return live.with_name(live.name + ".1"), live


def ring_records(path: Path) -> List[Dict[str, Any]]:
    """Every JSON object kept in the ring *path* (:func:`append_ring`),
    oldest first: its older file, then itself. A line that cannot be read is
    skipped; no file is nothing. Blocking (file reads). NEVER raises."""
    out: List[Dict[str, Any]] = []
    for part in ring_parts(path):
        try:
            with open(part, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict):
                        out.append(record)
        except OSError:
            continue
    return out


def summary(record: Dict[str, Any]) -> str:
    """One line: first sound, done, and the slowest stages."""
    m = record.get("milestones") or {}
    sound = f"first sound {m[FIRST_SOUND] / 1000:.1f}s" if FIRST_SOUND in m else "no sound"
    done = f"done {m.get(DONE, 0) / 1000:.1f}s"
    slow = sorted(record.get("spans") or [], key=lambda s: -s["ms"])[:5]
    stages = " | ".join(f"{s['name']} {s['ms'] / 1000:.1f}s" for s in slow) or "no stages"
    eos = (record.get("speech") or {}).get("end_of_speech_to_words_ms")
    lead = f"end of speech->words {eos / 1000:.1f}s, " if isinstance(eos, (int, float)) else ""
    stalls = f" | {len(record['stalls'])} watchdog dump(s)" if record.get("stalls") else ""
    cut = record.get("interruption") or {}
    stopped = (f" | stopped at {cut.get('at_ms', 0) / 1000:.1f}s ({cut.get('kind')}), "
               f"{cut.get('unsaid_chars', 0)} chars unsaid") if cut else ""
    went_on = f" | goes on from {record['continues'].get('turn_id')} ({record['continues'].get('how')})" \
        if record.get("continues") else ""
    closed = "".join(f" | closed short ({c.get('reason')}), {c.get('unsaid_chars', 0)} chars unsaid"
                     for c in record.get("closed") or ())
    gaps = record.get("unattributed") or ()
    unnamed = f" | {sum(g['ms'] for g in gaps) / 1000:.1f}s with no name ({len(gaps)} stretch(es))" if gaps else ""
    return f"{record['turn_id']}: {lead}{sound}, {done} | {stages}{stalls}{stopped}{went_on}{closed}{unnamed}"


def scrubbed(record: Dict[str, Any]) -> Dict[str, Any]:
    """*record* as the file keeps it: every secret out of every value,
    through the one scrubber memory uses (``voice_memory.scrub_struct``) --
    what the user said is in a trace (its ``text``), and so is whatever a
    step said back. Read as ONE exchange: a code the words name is the same
    code wherever the record repeats it. A record that cannot be read keeps
    its shape and its timings and none of its words."""
    try:
        from backend.core.voice_memory import _leaves, scrub_struct, secret_values

        clean, _found = scrub_struct(record, secret_values(*_leaves(record)))
        return clean if isinstance(clean, dict) else {}
    except Exception:  # noqa: BLE001 -- fail closed: the words are not kept unread
        logger.warning("[TurnTrace] a trace could not be checked for secrets; its words are not kept", exc_info=True)
        return {key: value for key, value in record.items()
                if isinstance(value, (int, float, bool)) or key in ("turn_id", "at", "schema", "outcome")}


try:
    from backend.core.process_stores import close_at_exit as _close_stores_at_exit
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.process_stores import close_at_exit as _close_stores_at_exit  # type: ignore[no-redef]


_WRITER: Any = None
_WRITER_LOCK = threading.Lock()


def _writer() -> Any:
    """The trace file's one writer thread (created when first needed).

    Returns ``None`` if process shutdown has already started and no writer pool
    is open, so a late turn finishing during teardown cannot spawn a new
    non-daemon ``turn-trace_*`` worker after ``close_turn_trace`` already ran.
    """
    global _WRITER
    with _WRITER_LOCK:
        if _WRITER is None:
            try:
                from backend.core.app_lifecycle import shutdown_requested
                if shutdown_requested():
                    return None
            except Exception:  # noqa: BLE001
                pass
            from concurrent.futures import ThreadPoolExecutor
            _WRITER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="turn-trace")
            _close_stores_at_exit()
        return _WRITER


async def _run_transient_keep(path: Path, record: Dict[str, Any]) -> Dict[str, Any]:
    """Run ``_keep`` on a short-lived daemon thread when the pool is closed for shutdown."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[Dict[str, Any]] = loop.create_future()

    def _target() -> None:
        try:
            res = _keep(path, record)
            loop.call_soon_threadsafe(
                lambda: fut.set_result(res) if not fut.done() else None
            )
        except Exception as exc:  # noqa: BLE001
            loop.call_soon_threadsafe(
                lambda e=exc: fut.set_exception(e) if not fut.done() else None
            )

    t = threading.Thread(target=_target, name="turn-trace-final", daemon=True)
    t.start()
    return await fut


async def close_turn_trace() -> None:
    """Drain and close the ``turn-trace`` executor thread if it was ever opened.

    Called by ``process_stores.close_process_stores`` during kernel/lifespan
    teardown and at interpreter exit -- without it, ``turn-trace_0`` remains
    alive as a non-daemon thread and forces ``os._exit(130)``. Idempotent.
    """
    global _WRITER
    with _WRITER_LOCK:
        writer, _WRITER = _WRITER, None
    if writer is not None:
        await asyncio.to_thread(writer.shutdown, wait=True)


#: Called on the event loop with each trace as it was written (scrubbed).
_WRITTEN: List[Callable[[Dict[str, Any]], None]] = []


def on_written(reader: Callable[[Dict[str, Any]], None]) -> None:
    """Call *reader* with every trace record once it is in the file -- as it
    was written, scrubbed -- on the event loop. For what learns from how
    turns went (``turn_kind``); a reader does its own work elsewhere."""
    if reader not in _WRITTEN:
        _WRITTEN.append(reader)


def _keep(path: Path, record: Dict[str, Any]) -> Dict[str, Any]:
    """Scrub *record* and append it (on a worker thread: reading a trace for
    secrets takes milliseconds). The record as written."""
    clean = scrubbed(record)
    _append(path, json.dumps(clean, ensure_ascii=False))
    return clean


def _append(path: Path, line: str) -> None:
    """One line onto the trace file *path* (:func:`append_ring`, bounded by
    the trace's ``max_bytes``)."""
    append_ring(path, line, most_bytes=max_bytes())


def append_ring(path: Path, line: str, *, most_bytes: int) -> None:
    """One line onto *path*, a ring of two files: past *most_bytes* the file
    becomes ``.1`` (replacing the older one), so the pair never holds more
    than twice that. One writer at a time: lines are kept concurrently, each
    on a worker thread. Blocking. Read back with :func:`ring_records`."""
    path = Path(path)
    with _WRITE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.exists() and path.stat().st_size + len(line) + 1 > most_bytes:
                os.replace(path, path.with_name(path.name + ".1"))
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def reset_for_tests() -> None:
    _TURNS.clear()
    _VOICES.clear()
    _BY_TRACE.clear()
    _INTERRUPTED.clear()
    from backend.core import turn_spine
    turn_spine.reset_for_tests()


__all__ = ["DONE", "FIRST_SOUND", "Prelude", "ROOT", "annotate", "as_record", "await_chain", "acted", "append_ring", "continues", "current_ref", "expect", "finish", "LOOK_FAILURES", "looked",
           "interruption", "kept_turns", "line_finished", "line_sent", "line_started", "milestone", "parked_at",
           "reset_for_tests", "records", "ref_of", "ring_parts", "ring_records", "set_outcome", "span",
           "speaker_not_admitted", "words_kept",
           "start", "structure", "summary", "trace_path", "turn", "watch_deadlines"]
