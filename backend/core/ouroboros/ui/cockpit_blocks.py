"""Op blocks, ``Task(…)`` blocks, tool calls, diffs and the spinner line
(cockpit spec §2.1, §3, §4, §4.1; slice 3).

Pure, like :mod:`cockpit_render`: lines of ``(style, text)`` segments from a
view model, a width and, where time shows, a ``now`` the caller passes.

* A **live op** is a ``Task(o-N · what)`` block: its latest tool calls
  under ``⎿``, older ones counted, and the phase it is in now. With
  ``ctrl+o`` (``vm.expanded``) every kept call shows, and O+V's thinking for
  the current step, dim.
* A **finished op** (§4.1) is the same header, its steps with durations,
  its tool calls collapsed, the files it changed, and one totals line:
  outcome, elapsed, tokens in and out, cost. The cost is the CostGovernor's,
  read through ``vm.spend``, so the block and every other figure agree.
* A **tool call** (§2.1) is ``Name(argument)``; a long argument wraps
  inside the parentheses, under its first character. Output starts on its
  own line at ``  ⎿  ``; long output shows its first lines and
  ``… +N lines (ctrl+o to expand)``; a failure is ``Error (exit N)``.
* A **diff** is a one-line summary, then a fixed-width line-number gutter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Mapping, Optional, Sequence, Tuple

from backend.core.ouroboros.ui.cockpit_render import (
    MUTED,
    BLOCK_GLYPH, RESULT_COL, RESULT_GLYPH, TEXT_COL, Line, cells, relative_paths, wrap,
)
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, OpView, ToolCall

SPINNER_GLYPH = "✻"
RESULT_LEAD = "  " + RESULT_GLYPH + "  "
_MORE = "…"

#: The spinner's verb for the phase O+V is in: its own words (§3). A phase
#: not named here is said as itself.
PHASE_VERBS: Mapping[str, str] = {
    "classify": "Sensing", "route": "Routing", "context expansion": "Gathering",
    "plan": "Planning", "generate": "Weaving", "generate retry": "Reweaving",
    "validate": "Validating", "validate retry": "Revalidating", "gate": "Weighing",
    "approve": "Waiting", "apply": "Applying", "verify": "Verifying", "visual verify": "Looking",
}

#: The colour of an op's ⏺ by outcome (§3): landed green, failed red,
#: proposed amber (it needs the operator); O+V's own work purple.
_OUTCOME_GLYPH: Mapping[str, str] = {
    "landed": "glyph.landed", "failed": "glyph.failed", "proposed": "glyph.needs",
    "vetoed": "glyph.dim", "cancelled": "glyph.dim",
}


# -- numbers ----------------------------------------------------------------


def duration(seconds: Optional[float]) -> str:
    """``4s``, ``1m 12s``, ``2h 5m``; empty when unknown."""
    if seconds is None or seconds < 0:
        return ""
    whole = int(seconds)
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m {whole % 60}s"
    return f"{whole // 3600}h {whole % 3600 // 60}m"


def tokens(count: int) -> str:
    """``312``, ``8.4k``, ``1.2M``."""
    if count < 1000:
        return str(max(0, int(count)))
    if count < 1_000_000:
        return f"{count / 1000:.1f}k".replace(".0k", "k")
    return f"{count / 1_000_000:.1f}M".replace(".0M", "M")


def usd(amount: float) -> str:
    """``$0.00``, ``$0.014``, ``$0.21``, ``$3.00``: three places under a
    dime, so a cheap op does not read as free."""
    if amount <= 0:
        return "$0.00"
    return f"${amount:.3f}" if amount < 0.1 else f"${amount:.2f}"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


# -- results under ⎿ ---------------------------------------------------------



def result_lines(text: str, width: int, style: str = "result") -> List[Line]:
    """*text* as a ``⎿`` result: the glyph at column 2, the text at column
    5, wrapped lines back at column 5."""
    rows = wrap(text, width, RESULT_COL)
    first: Line = (("rail", RESULT_LEAD), (style, rows[0])) if rows[0] else (("rail", RESULT_LEAD),)
    return [first] + [((style, " " * RESULT_COL + row),) for row in rows[1:]]


def more_lines(hidden: int, what: str, width: int) -> List[Line]:
    """``… +N lines (ctrl+o to expand)`` at column 5."""
    if hidden <= 0:
        return []
    rows = wrap(f"{_MORE} +{hidden} {what} (ctrl+o to expand)", width, RESULT_COL)
    return [((MUTED, " " * RESULT_COL + row),) for row in rows]


# -- tool calls (§2.1) -------------------------------------------------------


def call_head(name: str, argument: str, width: int, glyph_style: str = "glyph") -> List[Line]:
    """``⏺ Name(argument)``. A long argument wraps inside the parentheses,
    each line under the argument's first character; on a terminal too
    narrow for that, ``Name(`` stands alone and the argument follows at
    column 2 -- never cut as if the call were one long word."""
    col = TEXT_COL + cells(name) + 1
    if width - col >= 12:
        rows = wrap(argument + ")", width, col)
        head: Line = ((glyph_style, BLOCK_GLYPH + " "), ("tool", name + "("), ("text", rows[0]))
        return [head] + [(("text", " " * col + row),) for row in rows[1:]]
    rows = wrap(argument + ")", width, TEXT_COL)
    return ([((glyph_style, BLOCK_GLYPH + " "), ("tool", name + "("))]
            + [(("text", " " * TEXT_COL + row),) for row in rows])


def output_lines(output: Sequence[str], width: int, shown: int, expanded: bool) -> List[Line]:
    """Tool output under the call: its first *shown* lines, then a count of
    the rest; every line, when expanded."""
    keep = list(output) if expanded else list(output)[:max(0, shown)]
    lines: List[Line] = []
    for i, row in enumerate(keep):
        body = wrap(row, width, RESULT_COL)
        lead = RESULT_LEAD if i == 0 else " " * RESULT_COL
        lines.append((("rail" if i == 0 else "text", lead), ("output", body[0])))
        lines += [(("output", " " * RESULT_COL + more),) for more in body[1:]]
    return lines + more_lines(len(output) - len(keep), "lines", width)


def error_line(exit_code: int, detail: str, width: int) -> List[Line]:
    text = f"Error (exit {exit_code})" + (f": {detail}" if detail else "")
    return result_lines(text, width, style="error")


def tool_block(name: str, argument: str, output: Sequence[str], width: int, *, shown: int = 3,
               expanded: bool = False, exit_code: Optional[int] = None) -> List[Line]:
    """A whole tool call as its own block (§2.1): the call, then its result
    on its own line -- never inline after the call. The caller passes the
    argument and output already redacted, paths already relative
    (:func:`~cockpit_render.relative_paths`)."""
    lines = call_head(name, argument, width, "glyph.failed" if exit_code else "glyph")
    if exit_code:
        detail = output[0] if output else ""
        return lines + error_line(exit_code, detail, width) + output_lines(output[1:], width, 0, expanded)
    if not output:
        return lines + result_lines("(no output)", width, style=MUTED)
    return lines + output_lines(output, width, shown, expanded)


# -- diffs (§2.1) ------------------------------------------------------------


@dataclass(frozen=True)
class DiffLine:
    """One line of a hunk: ``sign`` is ``+``, ``-`` or `` ``; the number is
    the new file's line, or the old file's for a removal."""

    number: int
    sign: str
    text: str


def diff_summary(path: str, added: int, removed: int) -> str:
    return (f"Updated {path} with {_plural(added, 'addition', 'additions')}"
            f" and {_plural(removed, 'removal', 'removals')}")


def diff_lines(lines: Sequence[DiffLine], width: int) -> List[Line]:
    """The gutter: numbers right-aligned to one width, then the sign, then
    the text; wrapped text aligned under the text column. The lines come
    from the diff archive (``d-N``) on ``ctrl+o``, never from the spine."""
    digits = max((len(str(max(0, d.number))) for d in lines), default=1)
    text_col = RESULT_COL + 2 + digits + 3
    out: List[Line] = []
    for d in lines:
        style = {"+": "diff.add", "-": "diff.remove"}.get(d.sign, "diff.context")
        gutter = " " * (RESULT_COL + 2) + str(d.number).rjust(digits) + " " + (d.sign if d.sign in "+-" else " ") + " "
        rows = wrap(d.text, width, text_col) if d.text.strip() else [""]
        out.append((("gutter", gutter), (style, rows[0])))
        out += [((style, " " * text_col + row),) for row in rows[1:]]
    return out


# -- op blocks (§4, §4.1) ----------------------------------------------------


def task_head(op: OpView, vm: CockpitViewModel, width: int, glyph_style: str = "glyph") -> List[Line]:
    """``⏺ Task(o-N · what it is for)``, paths made relative."""
    say = relative_paths(op.say, vm.repo_root, vm.home)
    return call_head("Task", f"{op.ref} · {say}" if say else op.ref, width, glyph_style)


def _tool_rows(call: ToolCall, width: int, vm: CockpitViewModel) -> List[Line]:
    say = relative_paths(call.say or call.tool, vm.repo_root, vm.home)
    lines = result_lines(say, width)
    if call.exit_code:
        lines += [(("error", " " * RESULT_COL + row),)
                  for row in wrap(f"Error (exit {call.exit_code})", width, RESULT_COL)]
    return lines


def _thinking(op: OpView, vm: CockpitViewModel, width: int) -> List[Line]:
    said = " ".join(str(vm.thinking.get(op.op_id) or "").split())
    if not said:
        return []
    return [(("thinking", " " * RESULT_COL + row),) for row in wrap(said, width, RESULT_COL)]


def _verb(op: OpView) -> str:
    return PHASE_VERBS.get(op.phase, op.phase.capitalize() if op.phase else "Starting")


def live_task(op: OpView, vm: CockpitViewModel, width: int, tail: int = 3, compact: bool = False) -> List[Line]:
    """A running op: its header, its latest tool calls, the phase it is in.
    Compact, only the header and the phase."""
    lines = task_head(op, vm, width)
    if not compact:
        calls = op.tools if vm.expanded else op.tools[-tail:] if tail > 0 else ()
        lines += more_lines(op.tool_count - len(calls), "tool calls", width)
        for call in calls:
            lines += _tool_rows(call, width, vm)
        if vm.expanded:
            lines += _thinking(op, vm, width)
    return lines + result_lines(_verb(op) + _MORE, width, style=MUTED)


def _step_durations(op: OpView) -> List[Tuple[str, str]]:
    out = []
    for i, step in enumerate(op.steps):
        until = op.steps[i + 1].at if i + 1 < len(op.steps) else op.ended_at
        took = until - step.at if until is not None and step.at is not None else None
        out.append((step.phase, duration(took)))
    return out


def outcome_text(op: OpView) -> str:
    """The outcome, as §4.1 words it."""
    kind = op.outcome or op.state
    if kind == "landed":
        held = " · held for restart" if op.held_for_restart else ""
        return f"landed {op.commit[:10]}".rstrip() + held
    if kind == "vetoed":
        return "vetoed — " + (f"{op.rung}: " if op.rung else "") + (op.reason or "no reason given")
    if kind == "undone":
        return "undone — " + (op.undone_why or "no reason given")
    if kind in ("failed", "cancelled"):
        return f"{kind} — " + (op.reason or "no reason given")
    return kind


def totals_text(op: OpView, vm: CockpitViewModel) -> str:
    """Outcome · elapsed · tokens in and out · cost."""
    fields = [outcome_text(op)]
    if op.started_at is not None and op.ended_at is not None:
        fields.append(duration(op.ended_at - op.started_at))
    if op.tokens_in or op.tokens_out:
        fields.append(f"↑ {tokens(op.tokens_in)} ↓ {tokens(op.tokens_out)} tokens")
    fields.append(usd(float(vm.spend.by_op.get(op.op_id, 0.0))))
    return " · ".join(f for f in fields if f)


def finished_task(op: OpView, vm: CockpitViewModel, width: int) -> List[Line]:
    """The block an op leaves in the transcript when it ends (§4.1)."""
    style = _OUTCOME_GLYPH.get(op.outcome or op.state, "glyph")
    lines = task_head(op, vm, width, style)
    for phase, took in _step_durations(op):
        lines += result_lines(f"{phase} ({took})" if took else phase, width, style=MUTED)
    if vm.expanded:
        for call in op.tools:
            lines += _tool_rows(call, width, vm)
    elif op.tool_count:
        lines += result_lines(f"{_plural(op.tool_count, 'tool call', 'tool calls')} (ctrl+o to expand)",
                              width, style=MUTED)
    for note in op.diffs:
        lines += result_lines(relative_paths(note.say, vm.repo_root, vm.home), width)
    return lines + result_lines(totals_text(op, vm), width, style="totals")


# -- the spinner line (§2, §3) ------------------------------------------------


def _spinner_fields(vm: CockpitViewModel, now: Optional[float]) -> List[Tuple[int, str]]:
    """``(priority, text)`` in display order; a lower priority is dropped
    first when the line is too narrow."""
    live = vm.live_ops
    starts = [op.started_at for op in live if op.started_at is not None]
    used = sum(int(vm.tokens.get(op.op_id, 0) or 0) for op in live)
    spent = sum(float(vm.spend.by_op.get(op.op_id, 0.0)) for op in live)
    fields = [(1, _plural(len(live), "op", "ops")) if len(live) > 1 else (0, "")]
    fields.append((4, duration(now - min(starts))) if now is not None and starts else (0, ""))
    fields.append((3, f"↓ {tokens(used)} tokens") if used else (0, ""))
    fields.append((2, usd(spent)))
    fields.append((5, "esc to steer"))
    return [f for f in fields if f[1]]


def spinner_line(vm: CockpitViewModel, width: int, now: Optional[float] = None) -> Line:
    """``✻ Weaving… (2 ops · 1m 12s · ↓ 8.4k tokens · $0.014 · esc to steer)``;
    nothing when no op is running."""
    live = vm.live_ops
    if not live:
        return ()
    verb = _verb(live[-1])
    head = f"{SPINNER_GLYPH} {verb}{_MORE}"
    fields = _spinner_fields(vm, now)
    while fields:
        text = f"{head} (" + " · ".join(f for _, f in fields) + ")"
        if cells(text) <= width:
            return (("spinner", SPINNER_GLYPH), ("spinner.verb", text[len(SPINNER_GLYPH):]))
        fields.remove(min(fields, key=lambda f: f[0]))
    return (("spinner", SPINNER_GLYPH), ("spinner.verb", f" {verb}{_MORE}"))


__all__ = ["DiffLine", "PHASE_VERBS", "SPINNER_GLYPH", "call_head", "diff_lines", "diff_summary",
           "duration", "error_line", "finished_task", "live_task", "more_lines", "outcome_text",
           "output_lines", "result_lines", "spinner_line", "task_head", "tokens", "tool_block",
           "totals_text", "usd"]
