"""Op blocks, ``Task(…)`` blocks, tool calls, diffs, spoken turns and the
spinner line (cockpit spec §2.1, §3, §4, §4.1, §18.1; slices 3 and 4b).

Pure, like :mod:`cockpit_render`: lines of ``(style, text)`` segments from a
view model, a width and, where time shows, a ``now`` the caller passes.

* A **live op** is a block headed by what it is for: its latest tool calls
  under ``⎿``, older ones counted, what it does now (or waits for), and the
  provider and model it asks, with its time, tokens and cost. With
  ``ctrl+o`` (``vm.expanded``) every kept call shows, and O+V's thinking for
  the current step, dim.
* A **finished op** (§4.1) is the same header with its outcome, why it
  failed in plain words when it did, its tool calls collapsed, the files it
  changed, and the same line of figures; with ``ctrl+o``, its steps too.
* A **tool call** (§2.1) is ``Name(argument)``; a long argument wraps
  inside the parentheses, under its first character. Output starts on its
  own line at ``  ⎿  ``; long output shows its first lines and
  ``… +N lines (ctrl+o to expand)``; a failure is ``Error (exit N)``.
* A **diff** is a one-line summary, then a fixed-width line-number gutter.
* A **spoken turn** (§18.1) is a first line derived from what it ran --
  never the words -- then one ``⎿`` line for each sense that said something,
  the sense's name in its own column, and one dim line folding the quiet
  senses (``Body ok · Promise —``). Which senses there are, and what each
  says, come from the model: no sense is named in this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Mapping, Optional, Sequence, Tuple

from backend.core.ouroboros.ui.cockpit_render import (
    MUTED,
    BLOCK_GLYPH, FIELD_SEP, RESULT_COL, RESULT_GLYPH, TEXT_COL, Line, cells, plain, relative_paths, wrap,
)
from backend.core.ouroboros.ui.text_bounds import clip_words, trim_model_id
from backend.core.ouroboros.ui.cockpit_view_model import (
    TURN_SHOWN, UNFINISHED, CockpitViewModel, Entry, OpView, SenseLine, Stage, ToolCall, TurnView, turn_said,
)

SPINNER_GLYPH = "✻"
FAILED_GLYPH = "✗"
RESULT_LEAD = "  " + RESULT_GLYPH + "  "
_MORE = "…"

#: The spinner's verb for the phase O+V is in: its own words (§3). A phase
#: not named here is said as itself.
PHASE_VERBS: Mapping[str, str] = {
    "classify": "Sizing it up", "route": "Choosing a model", "context expansion": "Reading the code",
    "plan": "Planning", "generate": "Writing the change", "generate retry": "Rewriting the change",
    "validate": "Testing", "validate retry": "Testing again", "gate": "Checking the risk",
    "approve": "Waiting for your answer", "apply": "Applying", "verify": "Checking", "visual verify": "Looking",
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
    """``⏺ what it is for``, paths made relative: one line, unless expanded
    (a goal's own words can run to a page)."""
    return _head(_title(op, vm, width), glyph_style, width)


def _title(op: OpView, vm: CockpitViewModel, width: int, after: str = "") -> str:
    say = relative_paths(op.say, vm.repo_root, vm.home) or op.ref
    if after:
        say = say.rstrip(" .:;,")                                # its outcome follows a colon
    if not vm.expanded:
        say = clip_words(say, max(_MIN_ROOM, width - TEXT_COL - cells(after)))
    return say + after


def model_label(op: OpView, vm: CockpitViewModel) -> str:
    """``DoubleWord · Qwen3.5-35B-A3B``: who *op* asks, or asked last; "" before it asked anyone."""
    name = trim_model_id(op.model)
    if name.lower().startswith(op.provider.lower() + "-"):
        name = name[len(op.provider) + 1:]                       # "Claude · sonnet-5-6", not "Claude · claude-…"
    return FIELD_SEP.join(f for f in (provider_name(op.provider, vm), name) if f)


def provider_name(provider: str, vm: CockpitViewModel) -> str:
    return str(vm.provider_names.get(provider) or provider)


def cost_of(op: OpView, vm: CockpitViewModel) -> float:
    """What *op* cost: its calls' own reports, else the governor's figure."""
    return op.usd or float(vm.spend.by_op.get(op.op_id, 0.0))


def quiet_for(op: OpView, vm: CockpitViewModel, now: Optional[float]) -> Optional[float]:
    """Seconds since anything happened in *op*, once that is past the
    policy's ``quiet_s``; None while it moves, or when it cannot be told."""
    if now is None or op.last_at is None or vm.limits.quiet_s is None:
        return None
    still = now - op.last_at
    return still if still >= vm.limits.quiet_s else None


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


def _doing(op: OpView, vm: CockpitViewModel, now: Optional[float]) -> str:
    """What *op* does now: waits for a model's answer, or works in its
    phase; and, when nothing has happened for too long, that."""
    still = quiet_for(op, vm, now)
    if op.asking_since is not None:
        waited = duration(now - op.asking_since) if still is not None and now is not None else ""
        return f"Waiting for {provider_name(op.provider, vm) or 'the model'} to answer" + (f" ({waited})" if waited else _MORE)
    return f"{_verb(op)}: no progress for {duration(still)}" if still is not None else _verb(op) + _MORE


def _figures(op: OpView, vm: CockpitViewModel, until: Optional[float], width: int) -> List[Line]:
    """``DoubleWord · Qwen3.5-35B · 48s · 8.2k tokens · $0.01`` under the block, at column 2."""
    took = duration(until - op.started_at) if until is not None and op.started_at is not None else ""
    used = f"{tokens(op.tokens_in + op.tokens_out)} tokens" if op.tokens_in or op.tokens_out else ""
    fields = [f for f in (model_label(op, vm), took, used, usd(cost_of(op, vm))) if f]
    return [(("totals", " " * TEXT_COL + row),) for row in _field_rows(fields, width, TEXT_COL)]


def _why(op: OpView, width: int) -> List[Line]:
    """``⎿ Why: a test is failing``: what started the job, when it is known."""
    from backend.core.ouroboros.ui import op_voice
    why = op_voice.source(op.source)
    return result_lines(f"Why: {why}", width, style=MUTED) if why else []


def live_task(op: OpView, vm: CockpitViewModel, width: int, tail: int = 3, compact: bool = False,
              now: Optional[float] = None) -> List[Line]:
    """A running op: its header, its latest tool calls, what it does now and
    who it asks. Compact, only the header and what it does."""
    lines = task_head(op, vm, width)
    if not compact:
        lines += _why(op, width)
        calls = op.tools if vm.expanded else op.tools[-tail:] if tail > 0 else ()
        lines += more_lines(op.tool_count - len(calls), "tool calls", width)
        for call in calls:
            lines += _tool_rows(call, width, vm)
        if vm.expanded:
            lines += _thinking(op, vm, width)
    lines += result_lines(_doing(op, vm, now), width, style=MUTED)
    return lines if compact or not op.provider else lines + _figures(op, vm, now, width)


def _step_durations(op: OpView) -> List[Tuple[str, str]]:
    out = []
    for i, step in enumerate(op.steps):
        until = op.steps[i + 1].at if i + 1 < len(op.steps) else op.ended_at
        took = until - step.at if until is not None and step.at is not None else None
        out.append((step.phase, duration(took)))
    return out


def reason_text(op: OpView) -> str:
    """Why *op* ended as it did, in the voice's words (``op_voice.reason``):
    the cause the failing code named, else the ending's own reason."""
    from backend.core.ouroboros.ui import op_voice
    return op_voice.reason(op.cause or op.reason) or op_voice.unspecified()


def outcome_text(op: OpView) -> str:
    """The outcome in a few words; why is :func:`reason_text`'s."""
    kind = op.outcome or op.state
    if kind == "landed":
        held = " · held for restart" if op.held_for_restart else ""
        return f"landed {op.commit[:10]}".rstrip() + held
    if kind == "vetoed":
        return "not allowed" + (f" in {op.rung}" if op.rung else "")
    if kind == "undone":
        return "undone — " + (op.undone_why or "no reason given")
    if gave_up(op):
        return "failed" + ("" if op.diffs else ", no code written")
    return "stopped" if kind == "cancelled" else kind


def gave_up(op: OpView) -> bool:
    """*op* ended without doing its job: the pipeline calls an op that got no
    answer "cancelled" too, and only its cause or reason tells it from one a person stopped."""
    kind = op.outcome or op.state
    return kind == "failed" or (kind == "cancelled" and not op.reason.startswith(_STOPPED))


#: Reasons of an op that was stopped, by a person or with its task: not a failure.
_STOPPED = ("user_cancelled", "task_cancelled", "operator_")
#: The endings that were a decision, so ``/why`` has something to answer.
_DECIDED = frozenset({"landed", "proposed", "vetoed", "undone", "failed"})


def next_commands(op: OpView) -> str:
    """What may be typed about a finished op: ``/undo`` for a landing that is
    on the branch (one held for a restart is not there yet), ``/why`` for any
    decision. Words to type, never keys: reading a block runs nothing."""
    kind = op.outcome or op.state
    offered = []
    if kind == "landed" and op.commit and not op.held_for_restart:
        offered.append(f"/undo {op.ref}")
    if kind in _DECIDED or gave_up(op):
        offered.append(f"/why {op.ref}")
    return " · ".join(offered)


def _ended_head(op: OpView, vm: CockpitViewModel, width: int) -> List[Line]:
    """``⏺ what it was for: landed 1a2b3c4d5e``; ``✗`` for a failure."""
    failed = gave_up(op)
    style = "glyph.failed" if failed else _OUTCOME_GLYPH.get(op.outcome or op.state, "glyph")
    return _head(_title(op, vm, width, ": " + outcome_text(op)), style, width, FAILED_GLYPH if failed else BLOCK_GLYPH)


def finished_task(op: OpView, vm: CockpitViewModel, width: int) -> List[Line]:
    """The block an op leaves in the transcript when it ends (§4.1)."""
    lines = _ended_head(op, vm, width)
    if gave_up(op) or op.outcome == "vetoed":
        lines += result_lines(reason_text(op), width, style="text")
    if vm.expanded:
        lines += _why(op, width)
        for phase, took in _step_durations(op):
            lines += result_lines(f"{phase} ({took})" if took else phase, width, style=MUTED)
        for call in op.tools:
            lines += _tool_rows(call, width, vm)
    elif op.tool_count:
        lines += result_lines(f"{_plural(op.tool_count, 'tool call', 'tool calls')} (ctrl+o to expand)",
                              width, style=MUTED)
    for note in op.diffs:
        lines += result_lines(relative_paths(note.say, vm.repo_root, vm.home), width)
    offered = next_commands(op)
    lines += result_lines(offered, width, style=MUTED) if offered else []
    return lines + _figures(op, vm, op.ended_at, width)


# -- a spoken turn (§18.1) ----------------------------------------------------

#: Blank cells between the longest sense's name and what the senses say.
LABEL_GAP = 3
#: The least room worth a column of its own (as a call's argument, §2.1):
#: on a narrower terminal a sense's words follow its name at column 5.
_MIN_ROOM = 12
#: How a turn that did not simply end, ended: its line's glyph.
ENDING_GLYPH = "↳"
ENDING_LEAD = "  " + ENDING_GLYPH + "  "
#: The quiet senses' words: it watched the turn and had nothing in it; it has no turn line.
QUIET, NO_LINE = "ok", "—"
_STAGE_GAP = 2


def _seconds(ms: float) -> str:
    return f"{ms / 1000.0:.1f}s"


def _label(sense: str) -> str:
    """A sense's name as the sentence's first word."""
    return sense.capitalize()


def label_width(turn: TurnView, vm: CockpitViewModel) -> int:
    """The name column's width: the longest name among the declared senses
    and the turn's own, so every turn's lines start in the same column."""
    names = set(vm.senses) | {line.sense for line in turn.lines}
    return max((cells(_label(name)) for name in names), default=0) + LABEL_GAP


def _head(text: str, glyph_style: str, width: int, glyph: str = BLOCK_GLYPH) -> List[Line]:
    """``⏺ text``, wrapped at column 2."""
    rows = wrap(text, width, TEXT_COL)
    first: Line = ((glyph_style, glyph + " "), ("text", rows[0]))
    return [first] + [(("text", " " * TEXT_COL + row),) for row in rows[1:]]


def _said_and_usual(line: SenseLine) -> Tuple[str, str]:
    """A sense's words, and the "(usually …)" that closes them -- set apart
    only when its event says the turn is a surprise."""
    head, sep, tail = line.said.rpartition(" (")
    if line.surprise and sep and head and tail.endswith(")"):
        return head, "(" + tail
    return line.said, ""


def _with_usual(lines: List[Line], usual: str, width: int, col: int) -> List[Line]:
    """*lines* closed by *usual*: on the last line when it fits there whole,
    else on lines of its own at the words' column."""
    if not usual:
        return lines
    if cells(plain(lines[-1])) + 1 + cells(usual) <= width:
        return lines[:-1] + [lines[-1] + (("turn.usual", " " + usual),)]
    return lines + [(("turn.usual", " " * col + row),) for row in wrap(usual, width, col)]


def sense_line(line: SenseLine, width: int, pad: int) -> List[Line]:
    """``  ⎿  Sight     looked in 2.3s (usually 1.2s in Calendar)``: the
    sense's name in a column *pad* cells wide, its own words wrapped under
    their first character."""
    label, col = _label(line.sense), RESULT_COL + pad
    said, usual = _said_and_usual(line)
    if width - col < _MIN_ROOM:
        return result_lines(" ".join(part for part in (label, said, usual) if part), width, style="text")
    rows = wrap(said, width, col)
    first: Line = (("rail", RESULT_LEAD), ("who", label), ("text", " " * (pad - cells(label)) + rows[0]))
    return _with_usual([first] + [(("text", " " * col + row),) for row in rows[1:]], usual, width, col)


def _stage_row(rail: str, stage: Stage, name_width: int, width: int, col: int) -> List[Line]:
    gap = " " * (name_width - cells(stage.name) + _STAGE_GAP)
    text = f"{rail} {stage.name}{gap}{_seconds(stage.ms)}"
    if col + cells(text) <= width:
        return [((MUTED, " " * col + text),)]
    return [((MUTED, " " * RESULT_COL + row),) for row in wrap(text, width, RESULT_COL)]


def timeline(turn: TurnView, sense: str, width: int, pad: int) -> List[Line]:
    """ctrl+o: under a sense's line, the stages of the turn that are its
    own, each with how long it took."""
    own = [stage for stage in turn.stages if stage.sense == sense]
    name_width = max((cells(stage.name) for stage in own), default=0)
    lines: List[Line] = []
    for n, stage in enumerate(own):
        lines += _stage_row("└" if n == len(own) - 1 else "├", stage, name_width, width, RESULT_COL + pad)
    return lines


def _quiet_fields(turn: TurnView, vm: CockpitViewModel) -> List[str]:
    """``Body ok``, ``Promise —``: each sense with no line of its own in
    *turn*, in the order the senses are declared."""
    by = {line.sense: line for line in turn.lines}
    order = list(vm.senses) + [sense for sense in by if sense not in vm.senses]
    return [f"{_label(sense)} {QUIET if sense in by else NO_LINE}" for sense in order
            if sense not in by or not by[sense].spoke]


def _field_rows(fields: Sequence[str], width: int, col: int) -> List[str]:
    """*fields* joined by `` · `` into rows that fit from column *col*,
    broken only between fields."""
    rows: List[str] = []
    for field in fields:
        joined = rows[-1] + FIELD_SEP + field if rows else field
        if rows and col + cells(joined) <= width:
            rows[-1] = joined
        else:
            rows.append(field)
    return rows


def quiet_line(turn: TurnView, vm: CockpitViewModel, width: int) -> List[Line]:
    """The quiet senses folded into one dim line (operator, 2026-12-12):
    ``  ⎿  Body ok · Promise —``; on a terminal too narrow for it, wrapped at
    column 5 between fields, or inside one that is still too long."""
    fields = _quiet_fields(turn, vm)
    if not fields:
        return []
    rows = _field_rows(fields, width, RESULT_COL)
    if any(RESULT_COL + cells(row) > width for row in rows):
        rows = wrap(FIELD_SEP.join(fields), width, RESULT_COL)
    first: Line = (("rail", RESULT_LEAD), (MUTED, rows[0]))
    return [first] + [((MUTED, " " * RESULT_COL + row),) for row in rows[1:]]


def _endings(turn: TurnView) -> List[str]:
    """How the turn ended, when it did not simply end: cut in on (with its
    own id, which the turn that goes on from it names), left unfinished by a
    kernel that restarted, or going on from an earlier turn."""
    said = []
    if turn.cut_at_ms is not None:
        said.append(f"you cut in at {_seconds(turn.cut_at_ms)}{FIELD_SEP}{turn.ref}")
    if turn.outcome == UNFINISHED:
        said.append(UNFINISHED)
    if turn.continues:
        said.append(f"continues {turn.continues}")
    return said


def ending_lines(turn: TurnView, width: int) -> List[Line]:
    """``  ↳  you cut in at 3.1s · v-12``: one dim line for each ending."""
    lines: List[Line] = []
    for said in _endings(turn):
        rows = wrap(said, width, RESULT_COL)
        lines.append((("rail", ENDING_LEAD), (MUTED, rows[0])))
        lines += [((MUTED, " " * RESULT_COL + row),) for row in rows[1:]]
    return lines


def turn_block(turn: TurnView, vm: CockpitViewModel, width: int, compact: bool = False) -> List[Line]:
    """A spoken turn: its derived first line, a ``⎿`` line for each sense
    that said something (with ``ctrl+o``, its stages under it) and, once the
    block is in the transcript, the quiet senses folded into one dim line
    and how the turn ended. A speaker who was not let through gets the
    senses' lines only. Compact, the first line alone."""
    lines = _head(turn_said(turn), "glyph" if turn.admitted else "glyph.dim", width)
    if compact:
        return lines
    pad = label_width(turn, vm)
    for line in turn.lines:
        if line.spoke:
            lines += sense_line(line, width, pad)
            lines += timeline(turn, line.sense, width, pad) if vm.expanded else []
    if turn.state != TURN_SHOWN:
        return lines
    return lines + (quiet_line(turn, vm, width) if turn.admitted else []) + ending_lines(turn, width)


def turn_entry(entry: Entry, vm: CockpitViewModel, width: int) -> List[Line]:
    """The block a whole turn left in the transcript; once the turn itself
    is no longer kept, its first line alone (the entry's own text)."""
    turn = vm.turn(entry.ref)
    return turn_block(turn, vm, width) if turn is not None else _head(entry.text, "glyph", width)


def live_blocks(vm: CockpitViewModel, width: int, compact: bool = False,
                now: Optional[float] = None) -> List[List[Line]]:
    """The live region's blocks, a blank line after each, in spine order:
    every running op's Task block and every turn not yet whole. Each block
    is drawn whole, so a turn never splits an op's Task block."""
    blocks = [(op.seq, live_task(op, vm, width, compact=compact, now=now)) for op in vm.live_ops]
    blocks += [(turn.seq, turn_block(turn, vm, width, compact=compact)) for turn in vm.live_turns]
    return [block + [()] for _, block in sorted(blocks, key=lambda found: found[0])]


# -- the spinner line (§2, §3) ------------------------------------------------


def _spinner_fields(vm: CockpitViewModel, now: Optional[float]) -> List[Tuple[int, str]]:
    """``(priority, text)`` in display order; a lower priority is dropped
    first when the line is too narrow."""
    live = vm.live_ops
    starts = [op.started_at for op in live if op.started_at is not None]
    used = sum(op.tokens_out for op in live)
    fields = [(4, duration(now - min(starts))) if now is not None and starts else (0, "")]
    fields.append((3, f"↓ {tokens(used)} tokens") if used else (0, ""))
    fields.append((5, "esc to steer"))
    return [f for f in fields if f[1]]


def spinner_line(vm: CockpitViewModel, width: int, now: Optional[float] = None) -> Line:
    """``✻ Writing the change… (1m 12s · ↓ 8.4k tokens · esc to steer)``, or, once
    nothing has happened in any op for too long, ``no progress for 60s``;
    nothing when no op is running."""
    live = vm.live_ops
    if not live:
        return ()
    quiet = [quiet_for(op, vm, now) for op in live]
    still = min((q for q in quiet if q is not None), default=None) if all(q is not None for q in quiet) else None
    verb = f"{_verb(live[-1])}{_MORE}" + (f" no progress for {duration(still)}" if still is not None else "")
    head = f"{SPINNER_GLYPH} {verb}"
    fields = _spinner_fields(vm, now)
    while fields:
        text = f"{head} (" + " · ".join(f for _, f in fields) + ")"
        if cells(text) <= width:
            return (("spinner", SPINNER_GLYPH), ("spinner.verb", text[len(SPINNER_GLYPH):]))
        fields.remove(min(fields, key=lambda f: f[0]))
    return (("spinner", SPINNER_GLYPH), ("spinner.verb", f" {verb}"))


__all__ = ["DiffLine", "ENDING_GLYPH", "LABEL_GAP", "NO_LINE", "FAILED_GLYPH", "PHASE_VERBS", "QUIET", "SPINNER_GLYPH",
           "call_head", "cost_of", "gave_up", "model_label", "provider_name", "quiet_for", "reason_text", "diff_lines", "diff_summary", "duration", "ending_lines", "error_line", "finished_task",
           "label_width", "live_blocks", "live_task", "more_lines", "outcome_text", "output_lines",
           "quiet_line", "result_lines", "sense_line", "spinner_line", "task_head", "timeline", "tokens",
           "tool_block", "turn_block", "turn_entry", "usd"]
