"""The hint line's states, and the agent tree under the prompt (cockpit spec
§5, §6; slice 4).

The hint line shows only what matters now. Each side is chosen on its own,
from facts the daemon's sources supply (``vm.hints``); no figure is written
here (lock L1). Which state wins when several apply is policy:
``brain_selection_policy.yaml -> cockpit.hint_priority`` (``vm.hint_priority``).
This module holds only what each state SAYS (:data:`LEFT_RULES`,
:data:`RIGHT_RULES`). A state the policy does not name is ranked after the
ones it does, in the rules' own order, so none can vanish; a name the policy
gives that no rule has is ignored (the sources say so). When an alert the
policy lists applies but another state won, a ``+N alert`` field follows the
winner's first field, so no warning is ever hidden whole.

The agent tree (§6), shown while :func:`tree_shown`: every running op is a
top-level row naming the sense that started it; its parallel workers nest under it, collapsed to a count
until the row is selected. A pause or stop given to a row reaches every
worker under it (:func:`pause_targets`).

Pure, like :mod:`cockpit_render`.
"""

from __future__ import annotations

import re
from typing import Callable, List, Mapping, Optional, Sequence, Tuple

from backend.core.ouroboros.ui.cockpit_blocks import PHASE_VERBS, duration, gave_up, model_label, provider_name, usd
from backend.core.ouroboros.ui.cockpit_render import MUTED, BLOCK_GLYPH, FIELD_SEP, RESULT_COL, TEXT_COL, Line, cells, wrap
from backend.core.ouroboros.ui.text_bounds import clip_words
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, ExecutionNode, HintFacts

Fields = Tuple[str, ...]
Rule = Callable[[CockpitViewModel, HintFacts], Fields]
CHILD_GLYPH = "⎿"
#: Leads the tab's title while anything waits for the operator (a tab cuts
#: its title at the end, so the mark is first).
NEEDS_MARK = "●"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _money(h: HintFacts, when: str = "") -> Fields:
    """What O+V's own work used of its part of today."""
    return (f"{usd(h.today.spent)} of {usd(h.today.limit)}{when}",) if h.today else ()


def _models(vm: CockpitViewModel) -> Fields:
    """The one model in use, by name; several, counted (each job's block names its own)."""
    used = dict.fromkeys(label for label in (model_label(op, vm) for op in vm.live_ops) if label)
    return () if not used else tuple(used) if len(used) == 1 else (f"{len(used)} models",)


def troubled(vm: CockpitViewModel) -> Fields:
    """The providers that have not answered the policy's number of calls in a row."""
    most = vm.limits.failed_calls
    return tuple(provider_name(p, vm) for p, n in vm.failing.items() if most is not None and n >= most)


def _count(nodes: Sequence[ExecutionNode]) -> int:
    return sum(1 + _count(node.children) for node in nodes)


def tab_title(vm: CockpitViewModel) -> str:
    """What the terminal's tab says (spec §14 row 18, §15 feature 3):
    ``O+V · jarvis · 1 job``, and while anything waits for the operator
    ``● O+V · jarvis · 1 job · 1 needs you``. The repo is its folder's name,
    whichever system's separators the daemon's path has."""
    repo = re.split(r"[\\/]", vm.repo_root.rstrip("\\/"))[-1]
    live, needs = len(vm.live_ops), int(vm.hints.needs_you)
    fields = ["O+V"] + ([repo] if repo else []) + ([_plural(live, "job", "jobs")] if live else [])
    if needs > 0:
        fields.append(f"{needs} needs you")
    return (f"{NEEDS_MARK} " if needs > 0 else "") + FIELD_SEP.join(fields)


def tree_shown(vm: CockpitViewModel) -> bool:
    """Whether the agent tree is under the prompt: while an op runs more
    than one worker, or while at least ``cockpit.agent_tree_min_ops`` ops run
    (the policy's, through the sources; unknown, only the first rule holds).
    At most one op with at most one worker: its Task block says it all."""
    tree = vm.execution_tree
    if any(_count(node.children) > 1 for node in tree):
        return True
    least = vm.agent_tree_min_ops
    return least is not None and len(tree) >= max(1, int(least))


# -- the left side -----------------------------------------------------------


def _needs_you(vm: CockpitViewModel, h: HintFacts) -> Fields:
    return (_plural(h.needs_you, "thing needs you", "things need you"), "tab to see it") if h.needs_you > 0 else ()


def _trouble(vm: CockpitViewModel, h: HintFacts) -> Fields:
    names = troubled(vm)
    return (" and ".join(names) + (" isn't" if len(names) == 1 else " aren't") + " answering", "retrying") if names else ()


def _waiting(vm: CockpitViewModel, h: HintFacts) -> Fields:
    """Jobs in line while none runs: what holds them, when it is known."""
    if not vm.waiting or vm.live_ops:
        return ()
    held = "waiting for memory" if h.memory_shed > 0 else "paused" if vm.paused else ""
    line = f"{_plural(vm.waiting, 'job', 'jobs')} in line"
    return (held, line) if held else (line,)


def _listening(vm: CockpitViewModel, h: HintFacts) -> Fields:
    return ("JARVIS is listening",) if h.talking else ()


def _away(vm: CockpitViewModel, h: HintFacts) -> Fields:
    if h.away_landed is None:
        return ()
    head = f"while you were away: {h.away_landed} landed"
    return (head, f"{h.away_needs_you} needs you") if h.away_needs_you else (head,)


def _agents_left(vm: CockpitViewModel, h: HintFacts) -> Fields:
    return ("↓ to view agents", "esc to steer") if tree_shown(vm) else ()


def _working_left(vm: CockpitViewModel, h: HintFacts) -> Fields:
    return ("esc to steer", "ctrl+o for details") if vm.live_ops else ()


def _idle_left(vm: CockpitViewModel, h: HintFacts) -> Fields:
    return ("watching for work", "? for help")


#: What each left-hand state says, in the order used where policy is silent.
LEFT_RULES: Mapping[str, Rule] = {
    "needs_you": _needs_you, "trouble": _trouble, "jarvis_listening": _listening, "away": _away,
    "agents": _agents_left, "working": _working_left, "waiting": _waiting, "idle": _idle_left,
}


# -- the right side ----------------------------------------------------------


def _credit(vm: CockpitViewModel, h: HintFacts) -> Fields:
    return ("credit low", h.credit_low) if h.credit_low else ()


def _spent(vm: CockpitViewModel, h: HintFacts) -> Fields:
    resumes = h.autonomous_spent_resumes
    return ("autonomous budget spent", f"resumes {resumes}") if resumes else ()


def _ceiling(vm: CockpitViewModel, h: HintFacts) -> Fields:
    until = h.grant_ceiling_until
    return ("grant ceiling reached", f"free lanes only until {until}") if until else ()


def _near_cap(vm: CockpitViewModel, h: HintFacts) -> Fields:
    m = h.near_cap
    return (f"{usd(m.spent)} of {usd(m.limit)}", "autonomous work pauses at the cap") if m else ()


def _memory(vm: CockpitViewModel, h: HintFacts) -> Fields:
    shed = h.memory_shed
    return ("memory tight", _plural(shed, "optional part", "optional parts") + " shed") if shed > 0 else ()


def _month(vm: CockpitViewModel, h: HintFacts) -> Fields:
    m = h.month_past_soft
    return (f"{usd(m.spent)} spent this month", f"paid calls stop at {usd(m.limit)}") if m else ()


def _grant(vm: CockpitViewModel, h: HintFacts) -> Fields:
    m = h.grant_in_use
    return (f"grant {usd(m.spent)} of {usd(m.limit)} this month",) if m else ()


def _hearing(vm: CockpitViewModel, h: HintFacts) -> Fields:
    return ("Hearing live",) if h.talking else ()


def _agents_right(vm: CockpitViewModel, h: HintFacts) -> Fields:
    return _models(vm) + (_plural(_count(vm.execution_tree), "agent", "agents"),) + _money(h) if tree_shown(vm) else ()


def _ops(vm: CockpitViewModel, h: HintFacts) -> Fields:
    live = len(vm.live_ops)
    in_line = (f"{vm.waiting} in line",) if vm.waiting else ()
    return _models(vm) + (_plural(live, "job", "jobs"),) + in_line + _money(h) if live else ()


def _failed(vm: CockpitViewModel, h: HintFacts) -> Fields:
    """Beside a provider that is not answering: how many jobs it cost so far."""
    lost = sum(1 for op in vm.ops if not op.live and gave_up(op))
    return (f"{lost} failed",) if lost and troubled(vm) else ()


def _idle_right(vm: CockpitViewModel, h: HintFacts) -> Fields:
    watching = (f"watching {_plural(h.senses_watched, 'sense', 'senses')}",) if h.senses_watched else ()
    backlog = (f"{int(vm.backlog)} in backlog",) if vm.backlog is not None else ()
    return _money(h, " today") + (watching + backlog if vm.expanded else ())


#: What each right-hand state says, in the order used where policy is silent.
RIGHT_RULES: Mapping[str, Rule] = {
    "credit_low": _credit, "autonomous_spent": _spent, "grant_ceiling": _ceiling,
    "close_to_cap": _near_cap, "memory_tight": _memory, "month_soft": _month, "grant": _grant,
    "failed": _failed, "hearing_live": _hearing, "agents": _agents_right, "ops": _ops, "idle": _idle_right,
}


# -- choosing ------------------------------------------------------------------


def ranked(rules: Mapping[str, Rule], declared: Sequence[str]) -> Tuple[str, ...]:
    """The policy's order of the states *rules* knows, then the rest in the
    rules' own order: a state the policy forgot still shows."""
    named = tuple(dict.fromkeys(name for name in declared if name in rules))
    return named + tuple(name for name in rules if name not in named)


def _badge(n: int) -> str:
    return f"+{n} alert" + ("" if n == 1 else "s")


def _side(vm: CockpitViewModel, rules: Mapping[str, Rule], declared: Sequence[str],
          alerts: Sequence[str]) -> Tuple[str, Fields]:
    applying = [(name, rules[name](vm, vm.hints)) for name in ranked(rules, declared)]
    applying = [(name, fields) for name, fields in applying if fields]
    if not applying:
        return "", ()
    (winner, fields), rest = applying[0], applying[1:]
    hidden = sum(1 for name, _ in rest if name in alerts)
    return winner, (fields[:1] + (_badge(hidden),) + fields[1:]) if hidden else fields


def hint_state(vm: CockpitViewModel) -> Tuple[str, Fields, str, Fields]:
    """``(left state, left fields, right state, right fields)``. The mode
    leads the left side when it is off its resting rung (fix 1)."""
    p = vm.hint_priority
    left_name, left = _side(vm, LEFT_RULES, p.left, p.left_alerts)
    if vm.mode and vm.mode != vm.resting_mode:
        left = (vm.mode, "shift+tab to cycle") + left
    right_name, right = _side(vm, RIGHT_RULES, p.right, p.right_alerts)
    return left_name, left, right_name, right


# -- the agent tree (§6) --------------------------------------------------------


def _doing(node: ExecutionNode, now: Optional[float]) -> str:
    phase = node.phase.replace("_", " ").strip().lower()
    verb = PHASE_VERBS.get(phase, phase).lower()
    took = duration(now - node.started_at) if now is not None and node.started_at is not None else ""
    return FIELD_SEP.join(f for f in (verb, took) if f)


def _row(lead: str, lead_style: str, what: str, right: str, width: int) -> List[Line]:
    """*lead* then *what*, wrapped at its text; *right* flush right on the
    first line, dropped before *what* is cut."""
    col = cells(lead)
    room = width - col - (cells(right) + 2 if right else 0)
    if right and room < 12:
        right, room = "", width - col
    rows = wrap(what, col + max(1, room), col)
    first: List[Tuple[str, str]] = [(lead_style, lead), ("text", rows[0])]
    if right:
        first += [("text", " " * (width - col - cells(rows[0]) - cells(right))), (MUTED, right)]
    return [tuple(first)] + [(("text", " " * col + row),) for row in rows[1:]]


#: How many cells of what an op is for its row of the tree always says, wrapped when it must be.
_SAY = 40


def _node_lines(node: ExecutionNode, width: int, now: Optional[float], selected: bool) -> List[Line]:
    """An op's row (``⏺ o-82  Body · what · 3 workers``) and, when it is
    selected, a ``⎿`` row for each of its workers. Not selected, its
    goal is cut to the row: one can run to a page, and its block has it."""
    badge = _plural(_count(node.children), "worker", "workers") if node.children else ""
    lead = " " * TEXT_COL + BLOCK_GLYPH + " " + node.ref + "  "
    doing = _doing(node, now)
    around = cells(lead + FIELD_SEP.join(f for f in (node.who, badge) if f)) + 2 * cells(FIELD_SEP)
    say = node.say if selected else clip_words(node.say, max(_SAY, width - around - cells(doing)))
    what = FIELD_SEP.join(f for f in (node.who, say, badge) if f)
    lines = _row(lead, "agent.selected" if selected else "glyph", what, doing, width)
    for child in node.children if selected else ():
        lines += _child_lines(child, width, now, depth=1)
    return lines


def _child_lines(node: ExecutionNode, width: int, now: Optional[float], depth: int) -> List[Line]:
    lead = " " * (RESULT_COL + 2 * (depth - 1)) + CHILD_GLYPH + " " + node.ref + "  "
    what = FIELD_SEP.join(f for f in (node.who, node.say) if f)
    lines = _row(lead, "glyph.dim", what, _doing(node, now), width)
    for child in node.children:
        lines += _child_lines(child, width, now, depth + 1)
    return lines


def agent_lines(vm: CockpitViewModel, width: int, now: Optional[float] = None) -> List[Line]:
    """The tree under the prompt: a blank line, then one row per running op,
    while :func:`tree_shown`."""
    if not tree_shown(vm):
        return []
    lines: List[Line] = [()]
    for node in vm.execution_tree:
        lines += _node_lines(node, width, now, selected=(node.ref == vm.agent_cursor))
    return lines


def _find(nodes: Sequence[ExecutionNode], ref: str) -> Optional[ExecutionNode]:
    for node in nodes:
        hit = node if node.ref == ref else _find(node.children, ref)
        if hit is not None:
            return hit
    return None


def _under(node: ExecutionNode) -> Tuple[str, ...]:
    return (node.ref,) + tuple(r for child in node.children for r in _under(child))


def pause_targets(vm: CockpitViewModel, ref: str) -> Tuple[str, ...]:
    """Every agent a pause (or stop) given to *ref* reaches: *ref* and every
    worker under it, parents first; () when no running agent is *ref*."""
    found = _find(vm.execution_tree, ref)
    return _under(found) if found is not None else ()


__all__ = ["CHILD_GLYPH", "LEFT_RULES", "NEEDS_MARK", "RIGHT_RULES", "agent_lines", "hint_state", "pause_targets",
           "ranked", "tab_title", "tree_shown", "troubled"]
