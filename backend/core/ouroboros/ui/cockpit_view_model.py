"""The cockpit's one view model (cockpit spec §10, slice 2).

Everything the cockpit shows is read from a :class:`CockpitViewModel`, and
the view model is built from one place per fact:

* **ops and the transcript** from the event spine's events (spec §9): one
  ``op.started`` .. ``op.completed``/``op.cancelled``/``op.failed`` life per
  ``o-N``. The live op count is the number of ops whose life has not ended,
  so a running op can never be shown as "0 ops" (spec §11 fix 3);
* **spoken turns** from the same events (spec §18.1, slice 4b): the kernel's
  ``turn.opened`` / ``turn.act`` / ``turn.settled`` and each sense's
  ``sense.turn``, joined by the turn's ``v-N``. Structure only: the words a
  person spoke are not on the spine and are never in this model;
* **the mode** from the proactive-mode ladder alone (fix 1) -- see
  :mod:`backend.core.ouroboros.ui.cockpit_sources`;
* **the spend** from the CostGovernor alone, finished ops included (fix 2).

The model is immutable and its builders are pure: :func:`fold` takes a model
and some events and returns the next model. No clock, no file, no
environment is read here, so the same events give the same model in the
daemon and in ``ov attach``.

Events are dicts in the event spine's schema: ``seq``, ``at``, ``kind``,
``who``, ``say`` and optional ``id``, ``refs``, ``data``. A reader can lose
events (the ring retires them); the fold tolerates every gap -- a phase with
no start opens the op, an end with no start closes one it never saw.
"""

from __future__ import annotations

import collections.abc
import dataclasses
import typing
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Tuple

#: How an op's life ends, by event kind.
ENDINGS: Mapping[str, str] = {
    "op.completed": "completed", "op.cancelled": "cancelled", "op.failed": "failed",
}

#: An op that already ended was undone: a later event about it (slice 3).
UNDONE = "op.undone"

#: Kinds that open a block in the transcript. A phase or a tool call is not
#: one: it changes the op's live state, which the live region shows. Nor is an
#: op's start: its live block is headed by what it is for, and its finished block again.
_BLOCK_KINDS = frozenset({
    *ENDINGS, UNDONE, "finding.opened", "finding.closed",
    "incident.opened", "incident.closed", "backlog.filed", "backlog.taken",
})

#: Kinds whose block is the op's finished block (spec §4.1). An undo is a
#: later block of its own: the finished block keeps the outcome it had.
_OP_END_KINDS = frozenset(ENDINGS)

#: Tool calls and diffs kept per op; older ones are counted, not kept.
MAX_KEPT_PER_OP = 50

RUNNING = "running"

#: A spoken turn's events (spec §18.1), as ``turn_spine`` and ``sense_turns``
#: publish them.
TURN_BEGAN, TURN_ACTED, TURN_ENDED, SENSE_SAID = "turn.opened", "turn.act", "turn.settled", "sense.turn"

#: A turn's states. ``open``: it began and has not settled. ``settled``: it
#: ended, and sense lines are still to come. ``shown``: its block is in the
#: transcript, and is never changed again. ``missed``: it cannot be drawn
#: (its events were lost, or it settled before this cockpit read the spine);
#: it is counted in an "N turns not shown" block.
TURN_OPEN, TURN_SETTLED, TURN_SHOWN, TURN_MISSED = "open", "settled", "shown", "missed"

#: How a turn the kernel never settled ended (the kernel restarted under it).
UNFINISHED = "unfinished"

#: The transcript block of a whole turn (:class:`Entry` ``kind``).
TURN_ENTRY = "turn"

#: Capabilities and stages kept per turn.
MAX_KEPT_PER_TURN = MAX_KEPT_PER_OP

#: A turn's first line: derived, never the words (operator, 2026-12-12).
_YOU_SPOKE = "You spoke to JARVIS"
_NOT_YOUR_VOICE = "Someone spoke; not your voice. Words not kept."

#: What a backlog event's block says before the goal's own words: the
#: event's words are the goal's description, the same when it is filed and
#: when it is taken, so the block must say which happened.
_BACKLOG_VERBS: Mapping[str, str] = {"backlog.filed": "filed", "backlog.taken": "took"}


@dataclass(frozen=True)
class Step:
    """A phase the op entered, and when."""

    phase: str
    at: Optional[float] = None


@dataclass(frozen=True)
class ToolCall:
    """A finished tool call, as the cockpit shows it: ``say`` is the call
    already redacted (``Bash(pytest -q)``); its output stays behind ``ref``."""

    say: str
    tool: str = ""
    exit_code: Optional[int] = None
    duration_s: Optional[float] = None
    out_lines: int = 0
    ref: str = ""


@dataclass(frozen=True)
class DiffNote:
    """A file the op changed: its summary, counts and archive reference."""

    say: str
    path: str = ""
    added: int = 0
    removed: int = 0
    ref: str = ""


@dataclass(frozen=True)
class OpView:
    """One op, as the cockpit shows it. ``ref`` is its ``o-N``; ``op_id``
    is the pipeline's own id, the key of its CostGovernor entry."""

    ref: str
    op_id: str = ""
    who: str = ""
    say: str = ""
    phase: str = ""
    state: str = RUNNING
    reason: str = ""
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    steps: Tuple[Step, ...] = ()
    tools: Tuple[ToolCall, ...] = ()
    tool_count: int = 0
    diffs: Tuple[DiffNote, ...] = ()
    outcome: str = ""
    commit: str = ""
    held_for_restart: bool = False
    rung: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    undone_why: str = ""
    source: str = ""                  # the kind of signal that started it ("test_failure")
    cause: str = ""                   # why no answer came, from the code that knew (``op_events.because``)
    provider: str = ""                # who it asks, or asked last, and which model (``op.call``)
    model: str = ""
    asking_since: Optional[float] = None    # when the call in flight left; None: none is
    usd: float = 0.0                  # what its calls cost, as their providers reported
    last_at: Optional[float] = None   # when anything last happened in it
    seq: int = 0                      # the spine number it was first seen at: its place among live blocks

    @property
    def live(self) -> bool:
        return self.state == RUNNING


@dataclass(frozen=True)
class Act:
    """A capability a turn ran, and the app it acted in when its event names
    one (``turn_trace.acted``). Never a window, a file or a person."""

    action: str
    app: str = ""


@dataclass(frozen=True)
class SenseLine:
    """One sense's part of a turn, as its ``sense.turn`` event says it:
    *said* is the sense's own line when it took part (*spoke*), and
    *surprise* that its "usually ..." is worth showing."""

    sense: str
    spoke: bool = False
    said: str = ""
    surprise: bool = False


@dataclass(frozen=True)
class Stage:
    """A stage of a turn that is a sense's own, and how long it took: one
    row of the timeline under that sense's line (ctrl+o)."""

    sense: str
    name: str
    ms: float = 0.0


@dataclass(frozen=True)
class TurnView:
    """One spoken turn, as the cockpit shows it. ``ref`` is its ``v-N``.
    Structure only -- the capabilities it ran, how it ended, each sense's
    line -- and NEVER the words, audio or pixels: no field here may carry
    them. *of* is how many sense lines the turn has, once a line says."""

    ref: str
    state: str = TURN_OPEN
    session: str = ""
    settled_at: Optional[float] = None
    acts: Tuple[Act, ...] = ()
    outcome: str = ""
    admitted: bool = True
    cut_at_ms: Optional[float] = None
    continues: str = ""
    lines: Tuple[SenseLine, ...] = ()
    of: Optional[int] = None
    stages: Tuple[Stage, ...] = ()
    seq: int = 0

    @property
    def live(self) -> bool:
        """Still in the live region: open, or settled and short of its lines."""
        return self.state in (TURN_OPEN, TURN_SETTLED)

    @property
    def whole(self) -> bool:
        """Settled, and every sense line it has arrived."""
        return self.state == TURN_SETTLED and self.of is not None and len(self.lines) >= self.of


@dataclass(frozen=True)
class Entry:
    """One transcript block. ``kind`` is ``"event"``, ``"echo"``,
    ``"op_end"`` (drawn as the op's finished block) or ``"turn"`` (drawn as
    the whole turn's block; its text is the turn's derived first line)."""

    kind: str
    who: str
    text: str
    ref: str = ""
    seq: int = 0


@dataclass(frozen=True)
class Spend:
    """What has been spent, from the CostGovernor: in total, and per op."""

    total_usd: float = 0.0
    by_op: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Snake:
    """The snake on the top rule, as cells along it: :mod:`cockpit_snake`
    poses it from semantic state (spec §17 L3). ``lit`` has one bit per
    body segment (per sense); ``alert`` turns the ball amber."""

    head: int = 5
    body: int = 5
    prey: Optional[int] = None
    lit: int = 0
    alert: bool = False


@dataclass(frozen=True)
class Pulse:
    """The semantic state the snake is drawn from: O+V's load (0..1), a bit
    mask of the senses that just reported, and whether anything needs the
    operator."""

    load: float = 0.0
    senses: int = 0
    needs_you: bool = False


@dataclass(frozen=True)
class Limits:
    """How long a live op may say nothing before the cockpit says so, and how
    many calls in a row a provider may fail (policy ``cockpit.trouble``). None: not read, nothing is said."""

    quiet_s: Optional[float] = None
    failed_calls: Optional[int] = None


@dataclass(frozen=True)
class Money:
    """An amount against its limit, both from a named policy envelope (L1)."""

    spent: float
    limit: float


@dataclass(frozen=True)
class HintFacts:
    """What the hint line may say (§5), each from its own source. A fact
    left at its default is not known, and no state is shown for it."""

    needs_you: int = 0
    away_landed: Optional[int] = None
    away_needs_you: int = 0
    talking: bool = False
    senses_watched: Optional[int] = None
    autonomous_spent_resumes: str = ""
    grant_ceiling_until: str = ""
    near_cap: Optional[Money] = None
    credit_low: str = ""
    memory_shed: int = 0
    grant_in_use: Optional[Money] = None
    #: What O+V's own work used of its part of today.
    today: Optional[Money] = None
    #: The month's spending, past the limit the owner asked to be told at, of the one it stops at.
    month_past_soft: Optional[Money] = None


@dataclass(frozen=True)
class HintPriority:
    """Which hint state wins on each side when several apply (§5), and which
    of them are alerts that must never vanish behind the winner. Read from
    ``brain_selection_policy.yaml -> cockpit.hint_priority`` by the sources;
    left empty, the hint module's own rule order is used."""

    left: Tuple[str, ...] = ()
    right: Tuple[str, ...] = ()
    left_alerts: Tuple[str, ...] = ()
    right_alerts: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ExecutionNode:
    """One agent (§6): a running op, or a parallel worker inside one (a
    generation stream, a swarm or subagent worker), with its own workers
    nested. *who* is the sense that started it."""

    ref: str
    who: str = ""
    say: str = ""
    phase: str = ""
    started_at: Optional[float] = None
    children: Tuple["ExecutionNode", ...] = ()


#: The audio scope's states (spec §2/§3): no microphone armed; armed but no
#: word from the supervisor within ``audio_scope.stale_ms`` (or it is shedding
#: samples); armed and quiet; someone speaking.
MIC_OFF = "mic_off"
STREAM_UNAVAILABLE = "stream_unavailable"
LISTENING_QUIET = "listening_quiet"
ACTIVE_VOICE = "active_voice"
SCOPE_STATES = (MIC_OFF, STREAM_UNAVAILABLE, LISTENING_QUIET, ACTIVE_VOICE)


@dataclass(frozen=True)
class AudioScopeView:
    """The audio scope at one moment (``ui/scope_tracker``). *levels* are
    normalized 0..1, oldest first, and empty once the trace has settled;
    *plane* is ``user`` or ``system`` while someone speaks. The rest is the
    read-only probe: what this cockpit received, from where."""

    state: str = MIC_OFF
    plane: str = ""
    levels: Tuple[float, ...] = ()
    rx_count: int = 0
    last_rx_age_ms: Optional[int] = None
    socket_path: str = ""
    bridge_state: str = ""


@dataclass(frozen=True)
class CockpitViewModel:
    entries: Tuple[Entry, ...] = ()
    ops: Tuple[OpView, ...] = ()
    turns: Tuple[TurnView, ...] = ()
    senses: Tuple[str, ...] = ()      # senses.declared, in order (sense_registry): THE list, carried
    sense_stages: Mapping[str, Tuple[str, ...]] = field(default_factory=dict)   # sense_turns.senses' stages
    mode: str = ""
    resting_mode: str = ""
    spend: Spend = field(default_factory=Spend)
    backlog: Optional[int] = None
    draft: str = ""
    snake: Snake = field(default_factory=Snake)
    pulse: Pulse = field(default_factory=Pulse)
    reduced_motion: bool = False
    expanded: bool = False
    waiting: int = 0                  # jobs accepted and not started (the pool's queue)
    paused: bool = False              # the pool starts nothing now
    failing: Mapping[str, int] = field(default_factory=dict)   # provider -> calls in a row it did not answer
    provider_names: Mapping[str, str] = field(default_factory=dict)
    limits: Limits = field(default_factory=Limits)
    thinking: Mapping[str, str] = field(default_factory=dict)
    max_live_ratio: float = 0.5
    hints: HintFacts = field(default_factory=HintFacts)
    hint_priority: HintPriority = field(default_factory=HintPriority)
    workers: Mapping[str, Tuple[ExecutionNode, ...]] = field(default_factory=dict)
    agent_cursor: Optional[str] = None
    agent_tree_min_ops: Optional[int] = None
    audio_scope: Optional[AudioScopeView] = None
    after: int = 0
    lost: int = 0
    repo_root: str = ""
    home: str = ""
    max_entries: int = 500
    appended: int = 0                 # entries ever added: a reader's patch point

    @property
    def live_ops(self) -> Tuple[OpView, ...]:
        return tuple(op for op in self.ops if op.live)

    @property
    def execution_tree(self) -> Tuple[ExecutionNode, ...]:
        """Every running op as a top-level node, its workers (a status fact,
        by the op's o-N) nested under it."""
        return tuple(ExecutionNode(op.ref, op.who, op.say, op.phase, op.started_at,
                                   tuple(self.workers.get(op.ref, ()))) for op in self.live_ops)

    def op(self, ref: str) -> Optional[OpView]:
        return next((op for op in self.ops if op.ref == ref), None)

    @property
    def live_turns(self) -> Tuple[TurnView, ...]:
        """The turns whose block is still in the live region."""
        return tuple(turn for turn in self.turns if turn.live)

    @property
    def talking(self) -> bool:
        """Someone is talking to JARVIS: a turn is open and has not settled."""
        return any(turn.state == TURN_OPEN for turn in self.turns)

    def turn(self, ref: str) -> Optional[TurnView]:
        return next((turn for turn in self.turns if turn.ref == ref), None)


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _data(event: Mapping[str, Any]) -> Mapping[str, Any]:
    data = event.get("data")
    return data if isinstance(data, Mapping) else {}


def _seq(event: Mapping[str, Any]) -> int:
    try:
        return int(event.get("seq") or 0)
    except (TypeError, ValueError):
        return 0


def _at(event: Mapping[str, Any]) -> Optional[float]:
    try:
        return float(event["at"])
    except (KeyError, TypeError, ValueError):
        return None


def _with_op(ops: Tuple[OpView, ...], ref: str, event: Mapping[str, Any]) -> Tuple[OpView, ...]:
    """*ops* with the op *ref* advanced by *event*; opened if never seen."""
    kind = str(event.get("kind") or "")
    known = next((op for op in ops if op.ref == ref), None)
    current = known or OpView(ref=ref, op_id=_text(_data(event).get("op_id")),
                              who=_text(event.get("who")), started_at=_at(event), seq=_seq(event))
    nxt = dataclasses.replace(_advanced(current, kind, event), last_at=_at(event) or current.last_at)
    if known is None:
        return ops + (nxt,)
    return tuple(nxt if op.ref == ref else op for op in ops)


def _int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _number(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _exit_code(value: Any) -> Optional[int]:
    """A tool's exit code, signals' negative codes included; None if absent."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _on_started(op: OpView, event: Mapping[str, Any], data: Mapping[str, Any]) -> OpView:
    return dataclasses.replace(op, who=_text(event.get("who")) or op.who,
                               say=_text(event.get("say")), started_at=_at(event),
                               op_id=_text(data.get("op_id")) or op.op_id,
                               source=_text(data.get("source")) or op.source)


def _on_phase(op: OpView, event: Mapping[str, Any], data: Mapping[str, Any]) -> OpView:
    phase = _text(event.get("say")) or _text(data.get("phase")).lower()
    return dataclasses.replace(op, phase=phase, steps=op.steps + (Step(phase, _at(event)),))


def _on_tool(op: OpView, event: Mapping[str, Any], data: Mapping[str, Any]) -> OpView:
    call = ToolCall(say=_text(event.get("say")), tool=_text(data.get("tool")),
                    exit_code=_exit_code(data.get("exit_code")),
                    duration_s=_number(data.get("duration_s")), out_lines=_int(data.get("out_lines")),
                    ref=_text(data.get("ref")))
    return dataclasses.replace(op, tools=(op.tools + (call,))[-MAX_KEPT_PER_OP:], tool_count=op.tool_count + 1)


def _on_diff(op: OpView, event: Mapping[str, Any], data: Mapping[str, Any]) -> OpView:
    note = DiffNote(say=_text(event.get("say")), path=_text(data.get("path")), added=_int(data.get("added")),
                    removed=_int(data.get("removed")), ref=_text(data.get("ref")))
    return dataclasses.replace(op, diffs=(op.diffs + (note,))[-MAX_KEPT_PER_OP:])


def _on_call(op: OpView, event: Mapping[str, Any], data: Mapping[str, Any]) -> OpView:
    return dataclasses.replace(op, provider=_text(data.get("provider")), model=_text(data.get("model")),
                               asking_since=_at(event))


def _on_answer(op: OpView, event: Mapping[str, Any], data: Mapping[str, Any]) -> OpView:
    return dataclasses.replace(op, asking_since=None, tokens_out=op.tokens_out + _int(data.get("tokens_out")),
                               usd=op.usd + max(0.0, _number(data.get("usd")) or 0.0))


def _on_end(op: OpView, event: Mapping[str, Any], data: Mapping[str, Any]) -> OpView:
    """The op's life ended. Its outcome is what the ending's own data says,
    set by the code that knew it; never read from the reason's wording."""
    return dataclasses.replace(
        op, state=ENDINGS[str(event.get("kind"))], reason=_text(data.get("reason")), ended_at=_at(event),
        outcome=_text(data.get("outcome")), commit=_text(data.get("commit")),
        held_for_restart=data.get("held_for_restart") is True, rung=_text(data.get("rung")),
        cause=_text(data.get("cause")), asking_since=None,
        tokens_in=_int(data.get("tokens_in")), tokens_out=_int(data.get("tokens_out")) or op.tokens_out)


def _on_undone(op: OpView, event: Mapping[str, Any], data: Mapping[str, Any]) -> OpView:
    """The op was undone after it ended. Its outcome stays what it was --
    the block it already left must not change -- and the undo is kept."""
    why = _text(data.get("reason")) or _text(event.get("say"))
    return dataclasses.replace(op, undone_why=why or "no reason given")


#: How each op event changes the op, and whether it may once the op ended.
_ADVANCE = {
    "op.started": (_on_started, True), "op.phase": (_on_phase, False), "op.tool": (_on_tool, False),
    "op.diff": (_on_diff, True), "op.call": (_on_call, False), "op.answer": (_on_answer, True), UNDONE: (_on_undone, True),
    **{kind: (_on_end, True) for kind in ENDINGS},
}


def _advanced(op: OpView, kind: str, event: Mapping[str, Any]) -> OpView:
    handler, after_end = _ADVANCE.get(kind, (None, False))
    if handler is None or not (op.live or after_end):
        return op
    return handler(op, event, _data(event))


def _said(kind: str, event: Mapping[str, Any]) -> str:
    say = _text(event.get("say"))
    if kind == UNDONE:
        return "undone — " + (say or "no reason given")
    verb = _BACKLOG_VERBS.get(kind)
    if not say or verb is None:
        return say
    refs = [r for r in (event.get("refs") or ()) if isinstance(r, str)]
    return f"{verb} {say}" + (f" as {refs[0]}" if refs else "")


def _entry_for(event: Mapping[str, Any]) -> Optional[Entry]:
    kind = str(event.get("kind") or "")
    if kind not in _BLOCK_KINDS:
        return None
    say = _said(kind, event)
    if not say:
        return None
    return Entry(kind="op_end" if kind in _OP_END_KINDS else "event", who=_text(event.get("who")),
                 text=say, ref=_text(event.get("id")), seq=_seq(event))


# -- spoken turns (spec §18.1, slice 4b) -----------------------------------------------------------------


def turn_said(turn: TurnView) -> str:
    """A turn's first line. DERIVED, never the words: each capability the
    turn ran (as a tool call is written) and, inside the brackets, only the
    app its event names. A speaker who was not let through is not "you"."""
    if not turn.admitted:
        return _NOT_YOUR_VOICE
    ran = ", ".join(f"{act.action}({act.app})" if act.app else act.action for act in turn.acts)
    return f"{_YOU_SPOKE} → {ran}" if ran else _YOU_SPOKE


def _admitted(outcome: str) -> bool:
    """Whether the turn's speaker was let through: the kernel's own rule
    (``turn_trace.words_kept``), never a second copy of it here."""
    from backend.core import turn_trace
    return bool(turn_trace.words_kept(outcome))


def _spoke(state: Any) -> bool:
    """Whether a sense's line says it took part (``sense_turns.SAID``) or
    only that it watched (``ok``)."""
    from backend.core.ouroboros.governance import sense_turns
    return _text(state) == sense_turns.SAID


def _acts(found: Any, kept: Tuple[Act, ...] = ()) -> Tuple[Act, ...]:
    """*kept* and then each capability among *found* (act records), each
    ``(capability, app)`` once, in the order first run."""
    out = list(kept)
    for one in found if isinstance(found, (list, tuple)) else ():
        action = _text(one.get("action")) if isinstance(one, Mapping) else ""
        act = Act(action=action, app=_text(one.get("app"))) if action else None
        if act is not None and act not in out:
            out.append(act)
    return tuple(out[:MAX_KEPT_PER_TURN])


def _own_stages(declared: Mapping[str, Tuple[str, ...]], found: Any) -> Tuple[Stage, ...]:
    """The stages among *found* (a settled turn's) that are a sense's own by
    *declared* (``sense_turns.owns``: a name, or a family ending in "."), in
    the turn's order; past the bound, the longest are the ones kept."""
    if not declared or not isinstance(found, (list, tuple)):
        return ()
    from backend.core.ouroboros.governance.sense_turns import owns
    out = [Stage(sense, _text(stage.get("name")), ms)
           for stage in found if isinstance(stage, Mapping)
           for ms in [_number(stage.get("ms"))] if ms is not None
           for sense, names in declared.items() if owns(stage.get("name"), names)]
    longest = sorted(range(len(out)), key=lambda i: -out[i].ms)[:MAX_KEPT_PER_TURN]
    return tuple(out[i] for i in sorted(longest))


def _on_act(vm: CockpitViewModel, turn: TurnView, event: Mapping[str, Any], data: Mapping[str, Any]) -> TurnView:
    """A capability the turn ran. Once the turn settled, its settling's own
    list is what it ran."""
    if turn.state != TURN_OPEN:
        return turn
    return dataclasses.replace(turn, acts=_acts([data], turn.acts))


def _on_settled(vm: CockpitViewModel, turn: TurnView, event: Mapping[str, Any],
                data: Mapping[str, Any]) -> TurnView:
    """The turn's record was written. Its settling carries what it ran
    whole, so that list wins over the actions seen one by one (some may have
    been before this cockpit read the spine)."""
    if turn.state != TURN_OPEN:
        return turn
    cut = data.get("interrupted")
    outcome = _text(data.get("outcome"))
    return dataclasses.replace(
        turn, state=TURN_SETTLED, settled_at=_at(event), outcome=outcome, admitted=_admitted(outcome),
        acts=_acts(data["acts"]) if isinstance(data.get("acts"), (list, tuple)) else turn.acts,
        session=_text(data.get("session")) or turn.session, continues=_text(data.get("continues")),
        cut_at_ms=_number(cut.get("at_ms")) if isinstance(cut, Mapping) else None,
        stages=_own_stages(vm.sense_stages, data.get("stages")))


def _on_sense(vm: CockpitViewModel, turn: TurnView, event: Mapping[str, Any], data: Mapping[str, Any]) -> TurnView:
    """A sense's line for the turn (each sense once). A line is only said
    of a settled turn, so one for a turn still open settles it."""
    sense = (_text(data.get("sense")) or _text(event.get("who"))).lower()
    if not sense or any(line.sense == sense for line in turn.lines):
        return turn
    line = SenseLine(sense=sense, spoke=_spoke(data.get("state")), said=_text(event.get("say")),
                     surprise=data.get("surprise") is True)
    settled_at = turn.settled_at if turn.state == TURN_SETTLED else _at(event)
    return dataclasses.replace(turn, state=TURN_SETTLED, settled_at=settled_at, lines=turn.lines + (line,),
                               of=_int(data.get("of")) or turn.of)


#: How each event of a turn this model holds changes it.
_TURN_EVENTS = {TURN_ACTED: _on_act, TURN_ENDED: _on_settled, SENSE_SAID: _on_sense}


def _turn_ref(kind: str, event: Mapping[str, Any]) -> str:
    """The ``v-N`` *event* is about: its own id, or for a sense's line the
    turn it refers to."""
    if kind != SENSE_SAID:
        return _text(event.get("id"))
    refs = event.get("refs")
    return next((ref for ref in refs if isinstance(ref, str)), "") if isinstance(refs, (list, tuple)) else ""


def _put(turns: Tuple[TurnView, ...], turn: TurnView) -> Tuple[TurnView, ...]:
    """*turns* with *turn* in the place of the one it replaces, or added."""
    if any(t.ref == turn.ref for t in turns):
        return tuple(turn if t.ref == turn.ref else t for t in turns)
    return turns + (turn,)


def _shown(vm: CockpitViewModel, turn: TurnView) -> CockpitViewModel:
    """*vm* with *turn*'s block in the transcript: added once, as it stands,
    and from then on never changed (scrollback is never rewritten)."""
    done = dataclasses.replace(turn, state=TURN_SHOWN)
    entry = Entry(kind=TURN_ENTRY, who="", text=turn_said(done), ref=done.ref, seq=vm.after)
    return dataclasses.replace(vm, turns=_put(vm.turns, done), entries=vm.entries + (entry,),
                               appended=vm.appended + 1)


def _not_shown(vm: CockpitViewModel, count: int) -> CockpitViewModel:
    """*vm* with one block saying *count* turns are not shown: never a silent gap."""
    entry = Entry(kind="event", who="", text=f"{count} turn{'' if count == 1 else 's'} not shown", seq=vm.after)
    return dataclasses.replace(vm, entries=vm.entries + (entry,), appended=vm.appended + 1)


def _with_turn(vm: CockpitViewModel, turn: TurnView) -> CockpitViewModel:
    """*vm* with *turn* as it now stands: shown the moment it is whole."""
    if turn.whole:
        return _shown(vm, turn)
    return dataclasses.replace(vm, turns=_put(vm.turns, turn))


def _opened(vm: CockpitViewModel, turn: TurnView, event: Mapping[str, Any]) -> CockpitViewModel:
    """A turn began. One from another run of the kernel means the kernel
    restarted: a turn the earlier run left open will never settle, and is
    shown as it stands, unfinished."""
    session = _text(_data(event).get("session"))
    for old in vm.turns:
        if old.state == TURN_OPEN and session and old.session and old.session != session:
            vm = _shown(vm, dataclasses.replace(old, outcome=UNFINISHED))
    return dataclasses.replace(vm, turns=vm.turns + (dataclasses.replace(turn, session=session),))


def _unseen(vm: CockpitViewModel, kind: str, ref: str, event: Mapping[str, Any]) -> CockpitViewModel:
    """The first event of a turn this model does not hold (the cockpit read
    the spine from mid-turn, or lost its start). Its opening opens it. Its
    settling carries its whole structure, so it is shown from that. An
    action alone waits for the settling. A sense's line alone cannot be
    drawn as a block: the turn is counted as not shown, once."""
    turn = TurnView(ref=ref, seq=_seq(event))
    if kind == TURN_BEGAN:
        return _opened(vm, turn, event)
    if kind == TURN_ENDED:
        return _with_turn(vm, _on_settled(vm, turn, event, _data(event)))
    if kind == SENSE_SAID:
        missed = dataclasses.replace(turn, state=TURN_MISSED)
        return _not_shown(dataclasses.replace(vm, turns=vm.turns + (missed,)), 1)
    return vm


def _turned(vm: CockpitViewModel, event: Mapping[str, Any]) -> CockpitViewModel:
    """*vm* with one of a spoken turn's events applied; any other event
    leaves it as it is. A turn whose block is in the transcript, or that is
    not shown, is never changed again."""
    kind = str(event.get("kind") or "")
    ref = _turn_ref(kind, event) if kind == TURN_BEGAN or kind in _TURN_EVENTS else ""
    if not ref:
        return vm
    known = vm.turn(ref)
    if known is None:
        return _unseen(vm, kind, ref, event)
    if not known.live or kind == TURN_BEGAN:
        return vm
    return _with_turn(vm, _TURN_EVENTS[kind](vm, known, event, _data(event)))


def _gap(vm: CockpitViewModel, open_before: Iterable[str]) -> CockpitViewModel:
    """The reader lost events. A turn that was open before them and has not
    settled since may have lost its settling, and would wait for it for
    good: each is counted as not shown, in one block."""
    refs = set(open_before)
    cut = [turn for turn in vm.turns if turn.ref in refs and turn.state == TURN_OPEN]
    if not cut:
        return vm
    turns = tuple(dataclasses.replace(t, state=TURN_MISSED) if t in cut else t for t in vm.turns)
    return _not_shown(dataclasses.replace(vm, turns=turns), len(cut))


def _left_s(turn: TurnView, now: float, wait_s: float) -> float:
    """Seconds a settled turn still waits for its sense lines (0 = none)."""
    return 0.0 if turn.settled_at is None else max(0.0, turn.settled_at + wait_s - now)


def turns_due(vm: CockpitViewModel, now: float, wait_s: float) -> Optional[float]:
    """Seconds until a settled turn is shown without the sense lines it
    still waits for (0 = now); None when no turn waits."""
    waits = [_left_s(turn, now, wait_s) for turn in vm.turns if turn.state == TURN_SETTLED]
    return min(waits) if waits else None


def show_due(vm: CockpitViewModel, now: float, wait_s: float) -> CockpitViewModel:
    """*vm* with every settled turn that waited *wait_s* for its sense lines
    shown as it stands: a block never waits on lines that do not come. The
    one fold step that needs a clock, so the caller passes it."""
    due = [turn for turn in vm.turns if turn.state == TURN_SETTLED and _left_s(turn, now, wait_s) <= 0]
    if not due:
        return vm
    for turn in due:
        vm = _shown(vm, turn)
    return dataclasses.replace(vm, entries=vm.entries[-max(1, int(vm.max_entries)):])


def _keep(ops: Tuple[Any, ...], limit: int) -> Tuple[Any, ...]:
    """Every live op (or turn), and the most recent finished ones up to *limit* in all."""
    ended = [op for op in ops if not op.live]
    drop = set(op.ref for op in ended[:max(0, len(ops) - limit)])
    return tuple(op for op in ops if op.ref not in drop)


def _failing(vm: CockpitViewModel, event: Mapping[str, Any]) -> Mapping[str, int]:
    """How many calls in a row each provider has not answered: an answer
    forgets them, and a call we stopped ourselves says nothing."""
    data = _data(event)
    provider, ok = _text(data.get("provider")), data.get("ok")
    if event.get("kind") != "op.answer" or not provider or not isinstance(ok, bool):
        return vm.failing
    return {**vm.failing, provider: 0 if ok else int(vm.failing.get(provider, 0)) + 1}


def _one(vm: CockpitViewModel, event: Mapping[str, Any]) -> CockpitViewModel:
    ops, entries = vm.ops, vm.entries
    ref = _text(event.get("id"))
    if str(event.get("kind") or "").startswith("op.") and ref:
        ops = _with_op(ops, ref, event)
    entry = _entry_for(event)
    added = 0
    if entry is not None:
        entries, added = entries + (entry,), 1
    return _turned(dataclasses.replace(vm, ops=ops, entries=entries, after=_seq(event), failing=_failing(vm, event),
                                       appended=vm.appended + added), event)


def fold(vm: CockpitViewModel, events: Iterable[Mapping[str, Any]], lost: int = 0) -> CockpitViewModel:
    """*vm* with *events* applied, in order. An event at or before
    ``vm.after`` was folded already and is skipped, so a reader that hands
    the same batch twice changes nothing. *lost* is the reader's count of
    events retired before it read them: a turn that was open before them
    and has still not settled is counted as not shown (:func:`_gap`)."""
    open_before = frozenset(turn.ref for turn in vm.turns if turn.state == TURN_OPEN)
    for event in events:
        if isinstance(event, Mapping) and _seq(event) > vm.after:
            vm = _one(vm, event)
    gone = max(0, int(lost or 0))
    if gone:
        vm = _gap(vm, open_before)
    limit = max(1, int(vm.max_entries))
    return dataclasses.replace(vm, entries=vm.entries[-limit:], ops=_keep(vm.ops, limit),
                               turns=_keep(vm.turns, limit), lost=vm.lost + gone)


def echo(vm: CockpitViewModel, said: str) -> CockpitViewModel:
    """The operator's input, entered once. The only way input reaches the
    transcript, so it is echoed exactly once (spec §11 fix 5)."""
    text = _text(said)
    if not text:
        return vm
    entry = Entry(kind="echo", who="", text=text, seq=vm.after)
    return dataclasses.replace(vm, entries=(vm.entries + (entry,))[-max(1, int(vm.max_entries)):],
                               appended=vm.appended + 1)


def told(vm: CockpitViewModel, who: str, said: str) -> CockpitViewModel:
    """*vm* with one block *who* says that no event carries (the time away)."""
    entry = Entry(kind="event", who=who, text=_text(said), seq=vm.after)
    return dataclasses.replace(vm, entries=(vm.entries + (entry,))[-max(1, int(vm.max_entries)):],
                               appended=vm.appended + 1)


#: The facts that do not come from events, each from its own source.
_STATUS = frozenset({"mode", "resting_mode", "spend", "backlog", "draft", "snake", "pulse",
                     "reduced_motion", "expanded", "waiting", "paused", "provider_names", "limits", "thinking", "max_live_ratio",
                     "hints", "hint_priority", "workers", "agent_cursor",
                     "agent_tree_min_ops", "audio_scope", "senses", "sense_stages"})


def with_status(vm: CockpitViewModel, **facts: Any) -> CockpitViewModel:
    """*vm* with the facts that do not come from events. A fact given as
    None keeps the value *vm* has; a name that is not such a fact is refused."""
    unknown = set(facts) - _STATUS
    if unknown:
        raise TypeError(f"not a status fact: {sorted(unknown)}")
    changes = {name: value for name, value in facts.items() if value is not None}
    return dataclasses.replace(vm, **changes) if changes else vm


# -- the wire: the daemon's model, for a cockpit in another process ------------------------------------

WIRE_VERSION = 1


def to_wire(vm: CockpitViewModel, since: Optional[int] = None, limit: Optional[int] = None) -> dict:
    """*vm* as JSON-safe data. With *since* (the ``appended`` a reader already
    has) only the entries added after it travel: a patch. Without, a snapshot
    with the newest *limit* entries."""
    fresh = len(vm.entries) if since is None else max(0, vm.appended - int(since))
    fresh = min(fresh, len(vm.entries), len(vm.entries) if limit is None else max(0, int(limit)))
    body = dataclasses.asdict(dataclasses.replace(vm, entries=vm.entries[len(vm.entries) - fresh:]))
    return dict(body, v=WIRE_VERSION, snapshot=since is None, entries=list(body["entries"]))


def _decode(hint: Any, value: Any) -> Any:
    """*value* (JSON) as the type *hint* names: dataclasses, ``Optional``,
    ``Tuple[X, ...]`` and ``Mapping[str, X]``, nested; anything else as it is."""
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if dataclasses.is_dataclass(hint):
        return _known(hint, value)
    if origin is typing.Union:
        return None if value is None else _decode(next(a for a in args if a is not type(None)), value)
    if origin is tuple:
        return tuple(_decode(args[0], item) for item in value)
    if origin is collections.abc.Mapping:
        return {key: _decode(args[1], item) for key, item in dict(value).items()}
    return value


def _known(cls: Any, data: Any) -> Any:
    """*cls* from *data*, ignoring fields it does not have (a newer daemon)."""
    hints = typing.get_type_hints(cls)
    names = {f.name for f in dataclasses.fields(cls)}
    return cls(**{k: _decode(hints[k], v) for k, v in dict(data).items() if k in names})


def from_wire(data: Any, prior: Optional[CockpitViewModel] = None) -> Optional[CockpitViewModel]:
    """The model *data* describes, or None when it is not one. A patch
    applies to *prior* and is refused without one, or when it does not follow
    it (the reader then waits for a snapshot). Unknown fields are ignored, so
    a newer daemon never breaks an older cockpit."""
    try:
        if not isinstance(data, Mapping) or data.get("v") != WIRE_VERSION:
            return None
        entries = tuple(_known(Entry, e) for e in data.get("entries") or ())
        if not data.get("snapshot"):
            if prior is None or int(data["appended"]) - len(entries) > prior.appended:
                return None
            entries = (prior.entries + entries[max(0, len(entries) - (int(data["appended"]) - prior.appended)):])
        vm = _known(CockpitViewModel, {k: v for k, v in data.items() if k != "entries"})
        return dataclasses.replace(vm, entries=entries[-max(1, int(vm.max_entries)):])
    except (KeyError, TypeError, ValueError):
        return None


__all__ = ["ACTIVE_VOICE", "AudioScopeView", "LISTENING_QUIET", "MIC_OFF", "SCOPE_STATES", "STREAM_UNAVAILABLE",
           "Act", "CockpitViewModel", "DiffNote", "ENDINGS", "Entry", "ExecutionNode", "HintFacts", "HintPriority", "Limits",
           "MAX_KEPT_PER_OP", "MAX_KEPT_PER_TURN", "Money", "OpView", "Pulse", "RUNNING", "SENSE_SAID", "SenseLine",
           "Snake", "Spend", "Stage", "Step", "TURN_ACTED", "TURN_BEGAN", "TURN_ENDED", "TURN_ENTRY", "TURN_MISSED",
           "TURN_OPEN", "TURN_SETTLED", "TURN_SHOWN", "ToolCall", "TurnView", "UNDONE", "UNFINISHED",
           "WIRE_VERSION", "echo", "fold", "from_wire", "show_due", "to_wire", "told", "turn_said", "turns_due",
           "with_status"]
