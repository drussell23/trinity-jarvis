"""Every in-flight op as one live block: its pipeline, its agents, its verdicts.

The cockpit showed phase progress for the ONE op the status bar tracked; every
other op's progress was invisible until it ended. With the block protocol each
op owns a LIVE ``pipeline`` block that re-renders in place:

    ● TestFailure · tests/test_model_status_api.py
      ✓ classify  ✓ route  ✓ generate  ● validate  ○ gate  ○ apply  ○ verify
      ├ ● Venom · J-Prime · round 2 · Search("risk_tier")
      └ ● REVIEW subagent · reading 2 files

and, collapsed, one line (``○ TestFailure · validate``). The cockpit decides
which op is expanded (:func:`arrange`); the daemon sends both forms, so the
wire stays full-state.

The stages are DERIVED from the pipeline's own ``OperationPhase`` and
``PHASE_TRANSITIONS``, never retyped:

* a phase that transitions to itself is a RETRY of the phase that leads into
  it (``GENERATE_RETRY`` counts as ``generate ×2``);
* a phase some predecessor can skip (the predecessor also reaches one of its
  successors directly) is OPTIONAL and shown only once reached;
* phases with no outgoing forward transition are terminal and never shown.

A stage the op is past but never saw a transition for is still done when it is
not optional: the state machine cannot reach a later stage without it. That
covers the stage an op is BORN in (``create()`` starts in it; no ``advance()``
announces it) and every stage before a checkpoint resume.

Under the strip, once the op is classified, its RISK position on the same
terms -- the tiers are ``RiskTier``'s own, in severity order:

      risk  ○ safe  ● notify  ○ approval  ○ blocked  ○ order · test only notify floor
            ↑ gate raised it from safe: guardian notify apply

Pure composition: no I/O, no clock. NEVER raises.
"""
from __future__ import annotations

import functools
import os
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "PipelineState", "Stage", "arrange", "collapsed_line", "expanded_lines",
    "legend", "live_share", "origin", "stage_of", "stages", "task_lines", "tiers",
]


@dataclass(frozen=True)
class Stage:
    name: str           # OperationPhase name
    label: str          # what the strip prints
    optional: bool      # shown only once reached


def _label(phase_name: str) -> str:
    # CONTEXT_EXPANSION -> "context": the first word carries the meaning, and
    # the strip has one line for the whole pipeline.
    return phase_name.split("_", 1)[0].lower()


@functools.lru_cache(maxsize=1)
def _derived() -> Tuple[Tuple[Stage, ...], Dict[str, str]]:
    try:
        from backend.core.ouroboros.governance.op_context import (
            OperationPhase, PHASE_TRANSITIONS,
        )
    except Exception:  # noqa: BLE001
        return (), {}
    # Terminal phases have no way out; every phase can escape to one (the
    # table injects them), so they say nothing about the pipeline's shape.
    terminal = {p for p in OperationPhase if not PHASE_TRANSITIONS.get(p)}
    forward: Dict[Any, set] = {
        p: set(t) - terminal for p, t in PHASE_TRANSITIONS.items() if p not in terminal}
    retries = {p for p, t in forward.items() if p in t}
    retry_of: Dict[str, str] = {}
    for p in OperationPhase:              # earliest predecessor is the base
        for r in forward.get(p, set()) & retries:
            if p not in retries:
                retry_of.setdefault(r.name, p.name)
    optional = set()
    for p, t in forward.items():
        for q in t - retries:
            # Skippable: the predecessor reaches one of q's successors directly.
            if forward.get(q, set()) & (t - {q}):
                optional.add(q)
    for p, t in forward.items():
        # A tail extension: no forward successor of its own (only a retry of
        # an earlier phase or a terminal), so the op may end without it.
        if p not in retries and not (t - retries):
            optional.add(p)
    out = tuple(
        Stage(p.name, _label(p.name), p in optional)
        for p in OperationPhase if p in forward and p not in retries
    )
    return out, retry_of


def stages() -> Tuple[Stage, ...]:
    """The forward pipeline, in enum order. NEVER raises."""
    try:
        return _derived()[0]
    except Exception:  # noqa: BLE001
        return ()


def stage_of(phase_name: str) -> str:
    """The stage a phase counts toward: a retry counts toward its base."""
    try:
        name = str(phase_name or "").upper()
        return _derived()[1].get(name, name)
    except Exception:  # noqa: BLE001
        return str(phase_name or "").upper()


def origin() -> str:
    """The stage every op is born in: the one no stage transitions into.
    NEVER raises; "" when the state machine cannot be read."""
    try:
        from backend.core.ouroboros.governance.op_context import PHASE_TRANSITIONS
        entered = {q.name for t in PHASE_TRANSITIONS.values() for q in t}
        return next((s.name for s in stages() if s.name not in entered), "")
    except Exception:  # noqa: BLE001
        return ""


@functools.lru_cache(maxsize=1)
def tiers() -> Tuple[Stage, ...]:
    """The risk tiers, least to most severe, from ``RiskTier`` itself.
    NEVER raises; () when the enum cannot be read."""
    try:
        from backend.core.ouroboros.governance.risk_engine import RiskTier
        ordered = sorted(RiskTier, key=lambda t: t.value)
        return tuple(Stage(t.name, _label(t.name), False) for t in ordered)
    except Exception:  # noqa: BLE001
        return ()


@dataclass
class PipelineState:
    """What the transport knows about one op, updated as events arrive."""

    op_id: str
    sensor: str = ""
    summary: str = ""
    phase: str = ""                                  # current stage name
    reached: List[str] = field(default_factory=list)  # stage names, in order
    attempts: Dict[str, int] = field(default_factory=dict)
    tool: str = ""                                   # in-flight tool label
    round_index: int = 0
    provider: str = ""                               # set while tokens stream
    verdict: str = ""                                # the gate's word
    decisions: Dict[str, str] = field(default_factory=dict)  # stage -> its word
    waiting: str = ""                                # what the CURRENT stage waits on
    risk_tier: str = ""                              # RiskTier name, current
    risk_reason: str = ""                            # why CLASSIFY chose it
    risk_steps: List[Tuple[str, str, str]] = field(default_factory=list)
    # (from, to, why) for every change GATE made, in order
    # The op as a TASK (ui/op_focus: an op out of focus renders as one block
    # with its latest step, Claude Code's subagent shape).
    opening: str = ""                                # what O+V said it is doing
    step: str = ""                                   # its latest step (a tool label)
    steps: int = 0                                   # steps finished so far

    def stepped(self, label: str, *, finished: bool) -> bool:
        """A step began (``finished=False``) or ended. The latest step is the
        one shown; a finished one counts. Returns whether anything changed."""
        label = str(label or "").strip()
        changed = bool(label) and label != self.step
        if label:
            self.step = label
        if finished:
            self.steps += 1
            changed = True
        return changed

    def classified(self, tier: str, reason: str = "") -> bool:
        """CLASSIFY announced the op (INTENT): it is in the origin stage, at
        ``tier``. Returns whether anything visible changed."""
        changed = False
        born = origin()
        if born and not self.reached:
            changed = self.enter(born)
        tier = str(tier or "").upper()
        if tier and (tier, reason) != (self.risk_tier, self.risk_reason):
            self.risk_tier, self.risk_reason = tier, str(reason or "")
            changed = True
        return changed

    def decide(self, word: str) -> bool:
        """The current stage reported its decision (ROUTE: the lane it
        chose); the strip shows it in that stage's cell."""
        word = str(word or "").strip()
        if not self.phase or not word or self.decisions.get(self.phase) == word:
            return False
        self.decisions[self.phase] = word
        return True

    def wait(self, word: str) -> bool:
        """The current stage is parked on something outside the pipeline (a
        person's approval). Shown on that stage until the op moves on."""
        word = str(word or "").strip()
        if not self.phase or word == self.waiting:
            return False
        self.waiting = word
        return True

    def settle(self, tier: str, steps: Iterable[Any] = ()) -> bool:
        """GATE settled the tier; ``steps`` are its (from, to, why) changes.
        Returns whether anything visible changed."""
        tier = str(tier or "").upper()
        parsed = []
        for step in steps or ():
            try:
                if isinstance(step, dict):
                    step = (step.get("from"), step.get("to"), step.get("why"))
                frm, to, why = step
                parsed.append((str(frm or "").upper(), str(to or "").upper(), str(why or "")))
            except (TypeError, ValueError):
                continue
        if (tier or self.risk_tier, parsed) == (self.risk_tier, self.risk_steps):
            return False
        self.risk_tier = tier or self.risk_tier
        self.risk_steps = parsed
        return True

    def enter(self, phase_name: str) -> bool:
        """Record a transition. Returns whether anything visible changed."""
        stage = stage_of(phase_name)
        if not stage:
            return False
        self.attempts[stage] = self.attempts.get(stage, 0) + 1
        if stage not in self.reached:
            self.reached.append(stage)
        changed = stage != self.phase or self.attempts[stage] > 1
        if stage != self.phase:
            self.waiting = ""          # the wait belonged to the stage left
        self.phase = stage
        return changed


def _mark(name: str) -> str:
    try:
        from backend.core.ouroboros.ui.theme import mark
        return mark(name) or ""
    except Exception:  # noqa: BLE001
        return {"check": "+", "pending": "o", "action": "*", "cross": "x",
                "branch": "|", "branch_last": "`", "dot": "-"}.get(name, "")


def _tint(text: str, tone: str) -> str:
    try:
        from backend.core.ouroboros.ui import deck_grammar as _deck
        style = _deck._style(tone)
        return f"[{style}]{text}[/{style}]" if style else text
    except Exception:  # noqa: BLE001
        return text


def _esc(text: Any) -> str:
    try:
        from backend.core.ouroboros.ui import deck_grammar as _deck
        return _deck._escape(text)
    except Exception:  # noqa: BLE001
        return str(text).replace("[", "\\[")


def _strip(state: PipelineState) -> str:
    cells: List[str] = []
    order = [s.name for s in stages()]
    now = order.index(state.phase) if state.phase in order else -1
    for i, st in enumerate(stages()):
        reached = st.name in state.reached
        if st.optional and not reached:
            continue
        # A mandatory stage behind the current one was passed, announced or
        # not (the stage an op is born in; stages before a resume).
        passed = reached or i < now
        n = state.attempts.get(st.name, 0)
        times = f" ×{n}" if n > 1 else ""
        label = st.label
        if state.decisions.get(st.name):
            label += f" {_esc(state.decisions[st.name])}"
        if st.name == state.phase:
            if state.waiting:
                label += f" {_esc(state.waiting)}"
            cells.append(_tint(f"{_mark('action')} {label}{times}", "info"))
        elif passed:
            cells.append(_tint(f"{_mark('check')} {label}{times}", "ok"))
        else:
            cells.append(_tint(f"{_mark('pending')} {label}", "faint"))
    return "  ".join(cells)


def _words(code: Any) -> str:
    """A code as words: ``test_only_notify_floor`` -> ``test only notify floor``."""
    return " ".join(str(code or "").replace(":", " ").split("_")).strip()


def _tier_label(name: str) -> str:
    return next((t.label for t in tiers() if t.name == name), _words(name).lower())


def _tier_tone(name: str) -> str:
    # Severity is the tier's position: the least severe is routine, the next
    # is a notice, everything above it stops for a human or stops outright.
    names = [t.name for t in tiers()]
    rank = names.index(name) if name in names else len(names)
    return ("ok", "warn")[rank] if rank < 2 else "crit"


def _risk_lines(state: PipelineState) -> List[str]:
    """The risk ladder with the current tier lit, why, and what GATE changed."""
    if not state.risk_tier:
        return []
    cells = []
    for t in tiers():
        if t.name == state.risk_tier:
            cells.append(_tint(f"{_mark('action')} {t.label}", _tier_tone(t.name)))
        else:
            cells.append(_tint(f"{_mark('pending')} {t.label}", "faint"))
    sep = _tint(_mark("dot"), "faint")
    line = f"    {_tint('risk', 'faint')}  " + "  ".join(cells)
    if state.risk_reason:
        line += f" {sep} {_tint(_esc(_words(state.risk_reason)), 'muted')}"
    out = [line]
    if state.risk_steps:
        frm = state.risk_steps[0][0]
        why = "; ".join(_words(w) for _, _, w in state.risk_steps if w)
        raised = [t.name for t in tiers()]
        up = (raised.index(state.risk_tier) > raised.index(frm)
              if frm in raised and state.risk_tier in raised else True)
        verb = "raised" if up else "lowered"
        text = f"gate {verb} it from {_tier_label(frm)}"
        if why:
            text += f": {why}"
        out.append(f"          {_tint(_esc(text), 'muted')}")
    return out


def _head(state: PipelineState, *, tone: str) -> str:
    """The block's title: what O+V said it is doing, once it has said it;
    before that (a resumed op never announces), its sensor and goal."""
    lead = _tint(_mark("action"), tone)
    if state.opening:
        return f"{lead} {_tint(_esc(state.opening), 'ink')}"
    sep = _tint(_mark("dot"), "faint")
    head = f"{lead} {_tint(_esc(state.sensor or 'Operation'), 'ink')}"
    if state.summary:
        head += f" {sep} {_tint(_esc(state.summary), 'muted')}"
    return head


def _agent_rows(state: PipelineState,
                agents: Sequence[Tuple[str, str]]) -> List[str]:
    rows: List[Tuple[str, str]] = []
    if state.provider or state.tool:
        parts = ["Venom"]
        if state.provider:
            parts.append(state.provider)
        if state.round_index:
            parts.append(f"round {state.round_index}")
        if state.tool:
            parts.append(state.tool)
        rows.append(("Venom", f" {_mark('dot')} ".join(parts[1:])))
    rows.extend(agents)
    out = []
    for i, (who, what) in enumerate(rows):
        branch = _mark("branch_last" if i == len(rows) - 1 else "branch")
        line = f"    {_tint(branch, 'faint')} {_tint(_mark('action'), 'info')} {_esc(who)}"
        if what:
            line += f" {_tint(_mark('dot'), 'faint')} {_tint(_esc(what), 'muted')}"
        out.append(line)
    return out


def expanded_lines(state: PipelineState,
                   agents: Sequence[Tuple[str, str]] = ()) -> Tuple[str, ...]:
    """The full block: header, stage strip, risk ladder, agent tree, verdict."""
    try:
        lines = [_head(state, tone="info"), "    " + _strip(state)]
        lines.extend(_risk_lines(state))
        lines.extend(_agent_rows(state, agents))
        if state.verdict:
            lines.append(f"    {_tint('gate', 'faint')} {_tint(_esc(state.verdict), 'warn')}")
        return tuple(lines)
    except Exception:  # noqa: BLE001
        return (f"* {state.sensor} {state.phase}",)


def collapsed_line(state: PipelineState) -> str:
    """One line: ``○ TestFailure · summary · validate``."""
    try:
        sep = _tint(_mark("dot"), "faint")
        head = f"{_tint(_mark('pending'), 'faint')} {_tint(_esc(state.sensor or 'Operation'), 'ink')}"
        if state.summary:
            head += f" {sep} {_tint(_esc(state.summary), 'muted')}"
        phase = next((s.label for s in stages() if s.name == state.phase),
                     state.phase.lower())
        if phase:
            head += f" {sep} {_tint(phase, 'info')}"
        if state.risk_tier:
            head += f" {sep} {_tint(_tier_label(state.risk_tier), _tier_tone(state.risk_tier))}"
        return head
    except Exception:  # noqa: BLE001
        return f"o {state.sensor} {state.phase}"


def _phase_word(state: PipelineState) -> str:
    """Where the op is, in one word: ``generating`` while the model writes,
    else its stage's label."""
    if state.provider:
        return "generating"
    return next((s.label for s in stages() if s.name == state.phase), state.phase.lower())


def task_lines(state: PipelineState, *, more: str = "") -> Tuple[str, ...]:
    """An op OUT of focus, as Claude Code draws a subagent::

        ● I'm writing tests for heartbeat_writer.py
          ⎿  Search("LazyAsyncLock")
             +2 more steps · generating

    The head is what O+V said it is doing (the op's opening), the ``⎿`` line
    its latest step, the last line how much else it did and where it is.
    ``more`` is the caller's phrasing of the count ("+2 more steps") -- the
    words are the voice's, the shape is this module's. NEVER raises."""
    try:
        from backend.core.ouroboros.ui import deck_grammar as _deck
        title = state.opening or (f"{state.sensor} {_mark('dot')} {state.summary}"
                                  if state.summary else state.sensor or "Operation")
        lines = [f"{_tint(_mark('action'), 'info')} {_tint(_esc(title), 'ink')}"]
        where = _phase_word(state)
        if state.step:
            lines.append(_deck.detail(state.step))
            tail = [t for t in (more, where) if t]
            if tail:
                lines.append(" " * _deck.body_column()
                             + _tint(_esc(f" {_mark('dot')} ".join(tail)), "faint"))
        elif where:
            lines.append(_deck.detail(where, tone="faint"))
        return tuple(lines)
    except Exception:  # noqa: BLE001
        return (f"* {state.opening or state.sensor}",)


def legend() -> Tuple[str, ...]:
    """What the live area's words and marks mean, for the ``?`` sheet. The
    marks are the theme's, so the legend cannot drift from what is drawn."""
    try:
        dot = _mark("dot")
        return (
            "Live area",
            "  op     one job moving through the pipeline (a block)",
            "  agent  a worker inside an op: Venom's tool loop, a subagent",
            "  gate   the check that decides how a change may land",
            "  risk   how the change may land: "
            + " < ".join(t.label for t in tiers())
            + " (the lit tier is the op's; gate may raise it)",
            f"  {_mark('action')} active   {_mark('check')} done   "
            f"{_mark('pending')} not reached   {_mark('cross')} failed",
            f"  ^X ^L select an op {dot} Enter expands it {dot} /agents the full roster",
        )
    except Exception:  # noqa: BLE001
        return ()


def live_share() -> float:
    """``JARVIS_COCKPIT_LIVE_SHARE``: the fraction of the terminal's rows the
    live area may take (default 0.4)."""
    try:
        return min(0.9, max(0.1, float(os.environ.get("JARVIS_COCKPIT_LIVE_SHARE", "") or 0.4)))
    except ValueError:
        return 0.4


def arrange(blocks: Iterable[Any], *, rows: Optional[int],
            focused_op: str = "") -> List[str]:
    """The live area's lines from the live blocks, by the density rules.

    ONE pipeline block is expanded: the op this cockpit selected, else the
    op the transcript follows (the daemon's focus, ``meta["focus"]``), else
    the op generating (it holds the model), else the newest. An op the
    transcript does not follow shows its TASK form (``meta["task"]``: its
    opening, latest step and count -- the only place its steps appear while
    it runs); any other collapses to its one line. Non-pipeline blocks (a
    tool call in flight) keep their own lines. Order is the daemon's
    ``seq``, so nothing jumps. Over the budget, the oldest collapsed rows
    give way to ``+N more · /agents``. NEVER raises.
    """
    try:
        blocks = list(blocks)
        pipes = [b for b in blocks if getattr(b, "kind", "") == "pipeline"]
        chosen = None
        if pipes:
            chosen = (next((b for b in pipes if b.op_id == focused_op), None)
                      or next((b for b in pipes if b.meta.get("focus")), None)
                      or next((b for b in reversed(pipes) if b.meta.get("generating")), None)
                      or pipes[-1])
        out: List[List[str]] = []
        for b in blocks:
            if getattr(b, "kind", "") != "pipeline":
                out.append(list(b.lines))
            elif b is chosen:
                out.append(list(b.lines))
            elif b.meta.get("task"):
                out.append([str(ln) for ln in b.meta["task"]])
            else:
                out.append([str(b.meta.get("collapsed") or (b.lines[0] if b.lines else ""))])
        flat = [ln for group in out for ln in group]
        if rows is None:
            return flat
        budget = max(2, int(rows * live_share()))
        if len(flat) <= budget:
            return flat
        # Drop whole collapsed rows, oldest first; the expanded op and tool
        # blocks stay whole.
        hidden = 0
        for i, b in enumerate(blocks):
            if sum(len(g) for g in out) <= budget - 1:
                break
            if getattr(b, "kind", "") == "pipeline" and b is not chosen and out[i]:
                out[i] = []
                hidden += 1
        flat = [ln for group in out for ln in group]
        if hidden:
            flat.append(_tint(f"+{hidden} more {_mark('dot')} /agents", "faint"))
        return flat
    except Exception:  # noqa: BLE001
        return [ln for b in blocks for ln in getattr(b, "lines", ())]
