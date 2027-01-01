"""The cockpit's one renderer: ``render(view_model, width) -> lines``
(cockpit spec §10, slice 2).

Pure: the same view model at the same width gives the same lines, in the
in-process REPL and in ``ov attach``, so the two cannot differ. Nothing here
reads a clock, a file, the environment or the terminal.

A line is a tuple of ``(style, text)`` segments. Styles are semantic names
(``glyph``, ``who``, ``rule``, ``snake.head`` ...); the surface maps them to
the O+V palette. :func:`plain` gives a line's text.

The grid (spec §2) this renderer holds to:

* a ``⏺`` block has its glyph at column 0 and its text at column 2, and one
  blank line separates blocks; wrapped text returns to column 2, never 0;
* the operator's input is echoed once, dim, after ``> ``;
* who is speaking is the sentence's first word, styled -- never bracketed;
* paths inside the repository are shown relative to it, paths under home
  start with ``~``; a path too long for its line is shortened in the middle,
  its file name kept;
* the audio scope, when the cockpit has one, is the line just above the
  top rule: its trace at column 2, then who is speaking or its state;
* the bottom is the two purple rules with the snake on the top one, the
  input between them, and one hint line, its left side at column 2, whose
  two sides are cut at a field boundary, never mid-word;
* no line is wider than the terminal.
"""

from __future__ import annotations

import re
import math
from typing import Dict, List, Optional, Sequence, Tuple

from backend.core.ouroboros.ui.audio_scope import _ascii_cell, cell_for
from backend.core.ouroboros.ui.cockpit_view_model import (
    ACTIVE_VOICE, LISTENING_QUIET, MIC_OFF, STREAM_UNAVAILABLE, TURN_ENTRY, AudioScopeView, CockpitViewModel, Entry,
)
from backend.core.ouroboros.ui.theme import Token

Segment = Tuple[str, str]
Line = Tuple[Segment, ...]

BLOCK_GLYPH = "⏺"
RESULT_GLYPH = "⎿"
TEXT_COL = 2
RESULT_COL = 5
FIELD_SEP = " · "
_MIN_GAP = 2
_ELLIPSIS = "…"
_GLYPHS = {True: ("─", "◉", "●", "+"), False: ("-", "O", "o", "+")}
_ABSOLUTE = re.compile(r"(?<![\w.~])/[^\s'\"`),;:]+")

try:  # prompt_toolkit's own dependency, so present wherever the cockpit runs
    from wcwidth import wcswidth as _wcswidth
except ImportError:  # pragma: no cover -- exercised only without wcwidth
    _wcswidth = None


#: De-emphasised text in every cockpit block: the theme's muted token, never a Rich style.
MUTED = Token.MUTED.value

def cells(text: str) -> int:
    """Terminal cells *text* takes. A character the table does not know
    counts as one cell, never as zero, so a line is never under-measured."""
    if _wcswidth is not None:
        measured = _wcswidth(text)
        if measured >= 0:
            return measured
    return len(text)


def _cut(text: str, budget: int) -> str:
    """The longest prefix of *text* that fits in *budget* cells."""
    out, used = [], 0
    for ch in text:
        w = cells(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out)


def plain(line: Line) -> str:
    return "".join(text for _, text in line)


# -- paths --------------------------------------------------------------------


def _relative(path: str, repo_root: str, home: str) -> str:
    root, home = repo_root.rstrip("/"), home.rstrip("/")
    if root and (path == root or path.startswith(root + "/")):
        return path[len(root) + 1:] or "."
    if home and (path == home or path.startswith(home + "/")):
        return "~" + path[len(home):]
    return path


def relative_paths(text: str, repo_root: str, home: str) -> str:
    """*text* with every absolute path inside the repository made relative
    to it, and every one under home started with ``~``."""
    if not repo_root and not home:
        return text
    return _ABSOLUTE.sub(lambda m: _relative(m.group(0), repo_root, home), text)


def shorten_path(path: str, budget: int) -> str:
    """*path* in at most *budget* cells: the middle folders become ``…``,
    and the file name is kept whole while it fits at all."""
    if cells(path) <= budget:
        return path
    head, _, name = path.rpartition("/")
    tail = _ELLIPSIS + "/" + name
    if not head or cells(tail) > budget:
        return _cut(path, max(0, budget - 1)) + _ELLIPSIS if budget > 0 else ""
    first = head.split("/", 1)[0] if "/" in head else ""
    lead = first + "/" if first else ""
    return lead + tail if cells(lead + tail) <= budget else tail


# -- wrapping ----------------------------------------------------------------


def _pieces(word: str, room: int) -> List[str]:
    """*word* in chunks of at most *room* cells: a path is shortened, any
    other word is split."""
    if cells(word) <= room:
        return [word]
    if "/" in word:
        return [shorten_path(word, room)]
    chunks = []
    while word:
        chunk = _cut(word, room) or word[0]
        chunks.append(chunk)
        word = word[len(chunk):]
    return chunks


def wrap(text: str, width: int, col: int) -> List[str]:
    """*text* as lines of at most *width* cells, every line's text starting
    at column *col* (the caller draws what goes before it on the first)."""
    room = max(1, width - col)
    lines: List[str] = []
    current = ""
    for word in text.split():
        for piece in _pieces(word, room):
            joined = piece if not current else current + " " + piece
            if cells(joined) <= room:
                current = joined
                continue
            lines.append(current)
            current = piece
    if current or not lines:
        lines.append(current)
    return lines


# -- the transcript ----------------------------------------------------------


def _block_body(entry: Entry) -> str:
    ref = entry.ref + FIELD_SEP if entry.ref else ""
    return " ".join(p for p in (entry.who, ref + entry.text) if p)


def _first_line(entry: Entry, first: str) -> Line:
    """The block's first line: glyph at 0, the speaker styled as the
    sentence's first word."""
    segs: List[Segment] = [("glyph", BLOCK_GLYPH + " ")]
    if entry.who and first.startswith(entry.who):
        segs.append(("who", entry.who))
        first = first[len(entry.who):]
    if entry.ref and first.lstrip().startswith(entry.ref):
        lead = first[:len(first) - len(first.lstrip())]
        segs += [("text", lead), ("ref", entry.ref)]
        first = first.lstrip()[len(entry.ref):]
    segs.append(("text", first))
    return tuple(s for s in segs if s[1])


def _entry_lines(entry: Entry, width: int, vm: CockpitViewModel) -> List[Line]:
    if entry.kind == "op_end" and vm.op(entry.ref) is not None:
        from backend.core.ouroboros.ui import cockpit_blocks  # it builds on this module
        return cockpit_blocks.finished_task(vm.op(entry.ref), vm, width)
    if entry.kind == TURN_ENTRY:
        from backend.core.ouroboros.ui import cockpit_blocks  # it builds on this module
        return cockpit_blocks.turn_entry(entry, vm, width)
    if entry.kind == "echo":
        body = relative_paths(entry.text, vm.repo_root, vm.home)
        rows = wrap(body, width, TEXT_COL)
        return [(("echo", ("> " if i == 0 else " " * TEXT_COL) + row),) for i, row in enumerate(rows)]
    body = relative_paths(_block_body(entry), vm.repo_root, vm.home)
    rows = wrap(body, width, TEXT_COL)
    return [_first_line(entry, rows[0])] + [(("text", " " * TEXT_COL + row),) for row in rows[1:]]


def render_transcript(vm: CockpitViewModel, width: int) -> Tuple[Line, ...]:
    """Every block, one blank line between blocks."""
    lines: List[Line] = []
    for entry in vm.entries:
        if lines:
            lines.append(())
        lines.extend(_entry_lines(entry, width, vm))
    return tuple(lines)


# -- the frame and the hint line --------------------------------------------


def _snake_cells(vm: CockpitViewModel, width: int) -> Dict[int, str]:
    """Column -> style of every snake cell on the top rule. The body trails
    the head round the rule; segment *n* is lit while sense *n* reports."""
    snake, marks = vm.snake, {}
    if width <= 0:
        return marks
    head = int(snake.head) % width
    for n in range(1, max(0, int(snake.body)) + 1):
        lit = (int(snake.lit) >> (n - 1)) & 1
        marks[(head - n) % width] = "snake.body.lit" if lit else "snake.body"
    if snake.prey is not None and int(snake.prey) % width != head:
        marks[int(snake.prey) % width] = "snake.prey.alert" if snake.alert else "snake.prey"
    marks[head] = "snake.head"
    return marks


def top_rule(vm: CockpitViewModel, width: int, unicode: bool = True) -> Line:
    rule, head, body, prey = _GLYPHS[bool(unicode)]
    glyph = {"snake.head": head, "snake.body": body, "snake.body.lit": body,
             "snake.prey": prey, "snake.prey.alert": prey}
    marks = _snake_cells(vm, width)
    segs: List[Segment] = []
    for col in range(width):
        style = marks.get(col, "rule")
        text = glyph.get(style, rule)
        if segs and segs[-1][0] == style:
            segs[-1] = (style, segs[-1][1] + text)
        else:
            segs.append((style, text))
    return tuple(segs)


def _input_lines(vm: CockpitViewModel, width: int) -> List[Line]:
    rows = wrap(vm.draft, width, TEXT_COL) if vm.draft else [""]
    out: List[Line] = [(("prompt", "> "), ("input", rows[0]))]
    out += [(("input", " " * TEXT_COL + row),) for row in rows[1:]]
    return [tuple(s for s in line if s[1]) or (("prompt", "> "),) for line in out]


def hint_fields(vm: CockpitViewModel) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """The hint line's two sides, as fields in order of importance, from the
    §5 state table (:mod:`cockpit_hints`). The mode is named here and
    nowhere else in the live region (fix 1)."""
    from backend.core.ouroboros.ui import cockpit_hints  # it builds on this module
    _, left, _, right = cockpit_hints.hint_state(vm)
    return left, right


def _fit(fields: Sequence[str], budget: int) -> str:
    """The leading *fields* that fit in *budget* cells, whole."""
    text = ""
    for field in fields:
        joined = field if not text else text + FIELD_SEP + field
        if cells(joined) > budget:
            break
        text = joined
    return text


def _beside_an_alert(left: Sequence[str], right: Sequence[str], budget: int) -> Sequence[str]:
    """As much of *left* (all, its first field, none) as leaves an alert room
    for its first two fields, where the count of hidden alerts is."""
    alert = cells(FIELD_SEP.join(right[:2])) + _MIN_GAP
    return next((part for part in (left, left[:1]) if cells(FIELD_SEP.join(part)) + alert <= budget), ())


#: The left states drawn amber: something needs a person, or is wrong.
_ALERTS = ("needs_you", "trouble")


def hint_line(vm: CockpitViewModel, width: int) -> Line:
    """The hint line: its left side at column 2 (as Claude Code's), its
    right side ending at the last column."""
    from backend.core.ouroboros.ui import cockpit_hints  # it builds on this module
    indent = " " * min(TEXT_COL, width)
    state, left_fields, right_state, right_fields = cockpit_hints.hint_state(vm)
    if state not in _ALERTS and right_state in vm.hint_priority.right_alerts:
        left_fields = _beside_an_alert(left_fields, right_fields, width - len(indent))
    left = _fit(left_fields, width - len(indent))
    used = len(indent) + cells(left)
    right = _fit(right_fields, width - used - (_MIN_GAP if left else 0))
    if not left and not right:
        return ()
    gap = " " * (width - used - cells(right)) if right else ""
    style = "hint.alert" if state in _ALERTS else "hint"
    return tuple(s for s in (("text", indent), (style, left), ("text", gap), ("hint.right", right)) if s[1])


# -- the audio scope ---------------------------------------------------------

#: Each state's style and words; while someone speaks, the plane's.
_SCOPE_STATES = {MIC_OFF: ("scope.off", "mic off · /wake"), STREAM_UNAVAILABLE: ("scope.degraded", "no audio stream"),
                 LISTENING_QUIET: ("scope.quiet", "listening")}
_SCOPE_VOICES = {"user": ("scope.user", "you"), "system": ("scope.system", "JARVIS")}


def _scope_label(view: AudioScopeView) -> Tuple[str, str]:
    if view.state == ACTIVE_VOICE:
        return _SCOPE_VOICES.get(view.plane, _SCOPE_VOICES["user"])
    return _SCOPE_STATES.get(view.state, _SCOPE_STATES[STREAM_UNAVAILABLE])


def _trace(levels: Sequence[float], width: int, unicode: bool) -> str:
    """The newest ``2 * width`` levels as *width* cells, right-aligned on a
    flat baseline (two samples a cell)."""
    wanted = 2 * width
    samples = list(levels[-wanted:]) if wanted else []
    samples = [0.0] * (wanted - len(samples)) + samples
    cell = cell_for if unicode else _ascii_cell
    return "".join(cell(samples[i], samples[i + 1]) for i in range(0, wanted, 2))


def scope_segments(view: AudioScopeView, width: int, unicode: bool = True, reduced_motion: bool = False) -> Line:
    """The scope as one line at column 2: the trace, then who is speaking or
    what state it is in. Under reduced motion, or with no room for a trace, a
    still mark and the words."""
    style, label = _scope_label(view)
    indent = " " * min(TEXT_COL, width)
    words = " " + label
    room = width - len(indent) - cells(words)
    if reduced_motion or room < 1:
        mark = "●" if unicode else "*"
        return tuple(seg for seg in (("text", indent), (style, mark + words)) if seg[1])
    return (("text", indent), (style, _trace(view.levels, room, unicode)), (style, words))


def scope_line(vm: CockpitViewModel, width: int, unicode: bool = True) -> Optional[Line]:
    """The scope above the snake rule while the microphone listens or its
    stream is broken, or None: with the microphone off there is nothing to
    say, nor when the cockpit has no scope (no audio plane or policy)."""
    if vm.audio_scope is None or vm.audio_scope.state == MIC_OFF:
        return None
    return scope_segments(vm.audio_scope, width, unicode, vm.reduced_motion)


def _frame(vm: CockpitViewModel, width: int, unicode: bool,
           now: Optional[float]) -> Tuple[List[Line], List[Line], List[Line]]:
    """The frame in three parts: above the input (the spinner line while O+V
    works, the scope, the top rule with the snake); the input and its closing
    rule; below it (the hint line and the agent list, §6)."""
    from backend.core.ouroboros.ui import cockpit_blocks  # it builds on this module
    from backend.core.ouroboros.ui import cockpit_hints  # it builds on this module
    spinner = cockpit_blocks.spinner_line(vm, width, now)
    scope = scope_line(vm, width, unicode)
    bottom: Line = (("rule", _GLYPHS[bool(unicode)][0] * width),)
    above = [line for line in (spinner, scope) if line] + [top_rule(vm, width, unicode)]
    below = [hint_line(vm, width), *cockpit_hints.agent_lines(vm, width, now)]
    return above, [*_input_lines(vm, width), bottom], below


def _tasks(vm: CockpitViewModel, width: int, budget: Optional[int], now: Optional[float] = None) -> List[Line]:
    """Every live block -- the running ops' Task blocks and the spoken turns
    not yet whole (``cockpit_blocks.live_blocks``) -- a blank line after
    each, in at most *budget* lines: whole blocks if they fit, else one line
    of each, else the newest that fit after a count of the rest."""
    from backend.core.ouroboros.ui import cockpit_blocks  # it builds on this module
    for compact in (False, True):
        blocks = cockpit_blocks.live_blocks(vm, width, compact, now)
        if budget is None or sum(len(b) for b in blocks) <= budget:
            return [line for block in blocks for line in block]
    kept: List[List[Line]] = []
    while blocks and sum(len(b) for b in kept) + len(blocks[-1]) + 2 <= budget:
        kept.insert(0, blocks.pop())
    more = [((MUTED, " " * TEXT_COL + f"… +{len(blocks)} more running"),), ()] if blocks and budget >= 2 else []
    return more + [line for block in kept for line in block]


def live_parts(vm: CockpitViewModel, width: int, unicode: bool = True, *, rows: Optional[int] = None,
               now: Optional[float] = None) -> Tuple[Tuple[Line, ...], Tuple[Line, ...], Tuple[Line, ...]]:
    """The live region (:func:`render_live`) in three parts, for a screen that
    draws around its own prompt: what goes above the input, down to the top
    rule; the input and its closing rule; the hint line and what is under it."""
    above, own, below = _frame(vm, width, unicode, now)
    budget = None
    if rows is not None:
        frame = len(above) + len(own) + len(below)
        budget = max(0, math.floor(max(0, int(rows)) * float(vm.max_live_ratio)) - frame)
    return tuple(_tasks(vm, width, budget, now) + above), tuple(own), tuple(below)


def render_live(vm: CockpitViewModel, width: int, unicode: bool = True, *, rows: Optional[int] = None,
                now: Optional[float] = None, prompt: bool = True) -> Tuple[Line, ...]:
    """The live region: the running ops' Task blocks above the frame. With
    *rows*, it is at most ``floor(rows * vm.max_live_ratio)`` lines
    (L5); the frame is never cut, the Task blocks give way. With *prompt*
    false the input and its closing rule are left out, for a terminal whose
    own prompt draws them; their rows stay counted, since that prompt takes
    them."""
    above, own, below = live_parts(vm, width, unicode, rows=rows, now=now)
    return above + (own if prompt else ()) + below


def _clipped(line: Line, width: int) -> Line:
    """*line* cut to *width* cells: the last guard of the width rule."""
    out: List[Segment] = []
    room = width
    for style, text in line:
        part = text if cells(text) <= room else _cut(text, room)
        if part:
            out.append((style, part))
        room -= cells(part)
        if room <= 0:
            break
    return tuple(out)


def render(vm: CockpitViewModel, width: int, *, unicode: bool = True, rows: Optional[int] = None,
           now: Optional[float] = None) -> Tuple[Line, ...]:
    """The whole screen: the transcript, then the live region. *now* is the
    clock the spinner's elapsed time is read against; *rows* bounds the
    live region."""
    w = max(1, int(width))
    transcript = render_transcript(vm, w)
    live = render_live(vm, w, unicode, rows=rows, now=now)
    lines = transcript + ((),) + live if transcript else live
    return tuple(_clipped(line, w) for line in lines)


__all__ = ["MUTED", "BLOCK_GLYPH", "Line", "RESULT_COL", "RESULT_GLYPH", "Segment", "TEXT_COL", "cells",
           "hint_fields", "hint_line", "live_parts", "plain", "relative_paths", "render", "render_live",
           "render_transcript", "scope_line", "scope_segments", "shorten_path", "top_rule", "wrap"]
