"""memory_tier_b -- the second tier: Python's allocation tracer, for a few settled turns, with a breaker.

The first tier (``memory_snapshot``) says what survived and who holds it, at Python's own speed.
It cannot say which line made a thing it found no holder for. ``tracemalloc`` can -- and costs
every allocation of the process while it is on: measured 2026-12-28, the first ``soupsieve``
selector took 0.05 s untraced, 1.5 s traced one frame deep and 21 s four deep, and a traced boot
of the web tool once held the event loop 43.5 s. So it is never on by itself:

* a **window** opens only after a look of the first tier found a settled block (one begun at or
  after ``min_settled_turn`` of its phase: first-use loads are over) that kept more than
  ``trigger_mb_per_turn``, with holders named for less than ``min_resolved_share`` of what it
  kept (:func:`refused` says which of these failed);
* it lasts ``max_turns`` turns of that phase, ``frame_depth`` frames deep, ``max_windows`` times
  a run at most;
* a **breaker** ends it at once (:func:`broken`): the event loop away longer than
  ``max_stall_ms`` at a time, or the worker's own work with the tracer on over
  ``max_overhead_ms``. After that no window opens again in the run.

What a window is read for is one thing: the stacks whose allocations are still alive when it ends
(:func:`alive`, then :func:`stacks`). The tracer's table is cleared as a window opens, so every
block in it was allocated inside the window; it is read in one call as the window ends and the
tracer is stopped before anything else is made -- a look that compared, sorted and walked with the
tracer still on measured 3.2 s against 0.7 s without it (2026-12-28), every one of its own
allocations traced. Asking the tracer about single objects needs it on for that whole look, so it
is not done: the stacks name the same lines.

This module is the tracer's side only: the settings, the two decisions, and the reading. Who opens
and closes a window is ``memory_attribution``'s recorder.
"""
from __future__ import annotations

import functools
import tracemalloc
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Tuple

from backend.core.memory_census import MB

SECTION = "tier_b"
_KEYS = ("min_settled_turn", "max_turns", "max_windows", "frame_depth", "trigger_mb_per_turn",
         "min_resolved_share", "max_stall_ms", "max_overhead_ms", "poll_ms")
#: The instrument's own code: its allocations are not the run's, its frames never a holder.
OWN_FILES = frozenset({tracemalloc.__file__, *(str(Path(__file__).with_name(f"memory_{name}.py"))
                                               for name in ("attribution", "census", "retainers", "snapshot", "tier_b"))})
#: One traced block as the tracer keeps it: (domain, bytes, frames newest first, ...).
Trace = Tuple[Any, ...]


@dataclass(frozen=True)
class Settings:
    min_settled_turn: int
    max_turns: int
    max_windows: int
    frame_depth: int
    trigger_mb_per_turn: float
    min_resolved_share: float
    max_stall_ms: float
    max_overhead_ms: float
    poll_ms: float


def parse(raw: Any) -> Settings:
    """``memory_attribution.tier_b``; ValueError names the first setting that is missing."""
    from backend.core.measured_run import positive

    n = positive(raw, *_KEYS)
    return Settings(int(n["min_settled_turn"]), int(n["max_turns"]), int(n["max_windows"]), int(n["frame_depth"]),
                    n["trigger_mb_per_turn"], n["min_resolved_share"], n["max_stall_ms"], n["max_overhead_ms"],
                    n["poll_ms"])


@dataclass
class Window:
    """One stretch of tracing."""

    began: float                # on the recorder's clock
    turns_left: int
    turns: int = 0
    spent_ms: float = 0.0       # the worker's own work with the tracer on: what the breaker bounds
    post_ms: float = 0.0        # the worker's work on the closing look after the tracer was stopped


def turns_needed(cfg: Settings, every: int) -> int:
    """The fewest turns a phase must have for a window to open and run its turns inside it, with a
    look every *every* turns: the first look that closes a settled block, then ``max_turns`` more."""
    blocks = -(-(cfg.min_settled_turn - 1) // every) + 1        # the first block that begins settled
    return blocks * every + cfg.max_turns


def refused(cfg: Settings, look: Mapping[str, Any], opened: int, tripped: bool) -> str:
    """Why no window opens after *look* (a first-tier look's row); '' when one does."""
    if tripped:
        return "the breaker ended a window earlier in this run"
    if opened >= cfg.max_windows:
        return f"{opened} window(s) were traced already (tier_b.max_windows)"
    if not look["settled"]:
        return f"the block began before turn {cfg.min_settled_turn} of its phase (tier_b.min_settled_turn)"
    if look["held_mb"] is None or look["held_mb"] / max(1, look["turns"]) <= cfg.trigger_mb_per_turn:
        return f"the block kept no more than {cfg.trigger_mb_per_turn} MB a turn (tier_b.trigger_mb_per_turn)"
    if look["named_mb"] / look["held_mb"] >= cfg.min_resolved_share:
        return "holders are named for most of what the block kept (tier_b.min_resolved_share)"
    return ""


def broken(cfg: Settings, stall_ms: float, spent_ms: float) -> str:
    """Why a window must end now; '' while it may go on."""
    if stall_ms > cfg.max_stall_ms:
        return f"the event loop was away {stall_ms:.0f} ms (over tier_b.max_stall_ms = {cfg.max_stall_ms:.0f})"
    if spent_ms > cfg.max_overhead_ms:
        return f"the worker's own work with the tracer on took {spent_ms:.0f} ms (over tier_b.max_overhead_ms = {cfg.max_overhead_ms:.0f})"
    return ""


def _ours(frames: Iterable[Tuple[str, int]]) -> bool:
    """Was this stack the instrument's own (one of its files anywhere in it)?"""
    return any(filename in OWN_FILES for filename, _ in frames)


def alive() -> List[Trace]:
    """Every traced block still alive, as the tracer keeps it, in one call. Not
    ``take_snapshot().statistics()``: that makes an object for each block -- measured at 10 s for
    1.4 million blocks, against about a second for this. Call it, then stop the tracer, then read."""
    return tracemalloc._get_traces()  # type: ignore[attr-defined]


@functools.lru_cache(maxsize=None)
def _short(filename: str) -> str:
    """A file as a turn's record names code. Remembered: there are as many as there are source files,
    and working it out asks the OS for the working directory every time."""
    from backend.core.turn_trace import short_path

    return short_path(filename)


def _place(frames: Iterable[Tuple[str, int]]) -> str:
    """A stack as text, *frames* newest first."""
    return " < ".join(f"{_short(filename)}:{lineno}" for filename, lineno in frames)


def stacks(traces: Iterable[Trace], top: int) -> List[Dict[str, Any]]:
    """The *top* stacks of *traces* (:func:`alive`) by the MB of their blocks, newest frame first;
    the instrument's own are left out."""
    held: Dict[Any, List[int]] = defaultdict(list)
    for block in traces:
        held[block[2]].append(block[1])
    ranked = sorted(((sum(sizes), len(sizes), frames) for frames, sizes in held.items() if not _ours(frames)),
                    key=lambda one: -one[0])[:top]
    return [{"mb": round(size / MB, 2), "blocks": blocks, "stack": _place(frames)}
            for size, blocks, frames in ranked if round(size / MB, 2) > 0]
