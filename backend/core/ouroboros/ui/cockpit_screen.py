"""The view-model cockpit on a terminal (``cockpit.mode: v2``).

One screen for both places the operator looks -- ``ov attach`` and the
daemon's own REPL -- fed the same model (``cockpit_view_model``) and drawn by
the same pure renderer (``cockpit_render``), so the two cannot differ. Each
renderer style is spelled as a theme token here (``theme.Token``); nothing in
this module chooses a colour.

The transcript is append-only scrollback: a block is printed once, when it
first reaches the screen, and never redrawn. The live region -- the running
ops' Task blocks, the spinner, the snake's rule and the hint line -- is handed
to whatever owns the bottom of the terminal, less the input and its closing
rule, which that terminal's own prompt draws.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
from typing import Any, Callable, List, Mapping, Optional, Tuple

from rich.markup import escape

from backend.core.ouroboros.ui.cockpit_hints import tab_title
from backend.core.ouroboros.ui.cockpit_render import Line, live_parts, render_live, render_transcript
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, from_wire
from backend.core.ouroboros.ui.theme import Token

logger = logging.getLogger(__name__)

#: Every style the renderer draws, as the theme token that colours it. A
#: style missing here is drawn as body text (``test_cockpit_screen`` holds
#: the renderer to this table, so a new style cannot go unthemed).
STYLE_TOKENS: Mapping[str, Token] = {
    "text": Token.BODY, "input": Token.BODY, "echo": Token.MUTED, "muted": Token.MUTED,
    "glyph": Token.ACCENT, "who": Token.HEADING, "ref": Token.ACCENT, "prompt": Token.ACCENT,
    # The colour of ⏺ carries meaning (spec §3): O+V's own work, landed, needs you, failed.
    "glyph.dim": Token.MUTED, "glyph.landed": Token.SUCCESS, "glyph.needs": Token.WARNING,
    "glyph.failed": Token.DANGER, "failed": Token.DANGER, "error": Token.DANGER,
    "tool": Token.HEADING, "rail": Token.MUTED, "gutter": Token.MUTED, "output": Token.BODY,
    "result": Token.MUTED, "totals": Token.MUTED, "thinking": Token.MUTED,
    "diff.add": Token.SUCCESS, "diff.remove": Token.DANGER, "diff.context": Token.MUTED,
    "spinner": Token.ACCENT, "spinner.verb": Token.ACCENT,
    "rule": Token.RULE, "snake.head": Token.ACCENT, "snake.body": Token.ACCENT, "snake.body.lit": Token.HEADING,
    "snake.prey": Token.ACCENT, "snake.prey.alert": Token.WARNING,
    "hint": Token.MUTED, "hint.right": Token.MUTED, "hint.alert": Token.WARNING,   # needs you: amber (§5)
    "agent.selected": Token.ACCENT,
    # A sense's "(usually …)" in a turn block: drawn only when its turn is a surprise (spec §18.1).
    "turn.usual": Token.WARNING,
    # The audio scope: who is speaking, or the state it is in (spec §2/§3).
    "scope.user": Token.ACCENT, "scope.system": Token.SUCCESS, "scope.degraded": Token.WARNING,
    "scope.quiet": Token.MUTED, "scope.off": Token.MUTED,
}


def markup(line: Line) -> str:
    """One rendered line as theme-token Rich markup; the text is inert."""
    return "".join(f"[{STYLE_TOKENS.get(style, Token.BODY).value}]{escape(text)}[/]" for style, text in line if text)


class Screen:
    """What one terminal has shown of the model, and what it shows next."""

    def __init__(self, emit: Callable[[str], Any], width: Callable[[], int],
                 ask_snapshot: Optional[Callable[[], Any]] = None, *,
                 rows: Optional[Callable[[], int]] = None, clock: Callable[[], float] = time.time,
                 local: Optional[Callable[[CockpitViewModel], CockpitViewModel]] = None,
                 title: Optional[Callable[[str], Any]] = None) -> None:
        self._emit, self._width, self._rows, self._clock = emit, width, rows, clock
        #: Writes this terminal's tab title (None: the tab is not this screen's
        #: to name), and the title it last wrote.
        self._title, self._titled = title, None
        #: This terminal's own facts laid over the daemon's model before the
        #: live region is drawn (the audio scope: what THIS cockpit hears).
        self._local = local
        #: Called after a frame changed what this screen shows (the prompt's repaint).
        self.redraw: Optional[Callable[[], Any]] = None
        #: How to ask the daemon for a whole model; bound once a connection exists.
        self.ask = ask_snapshot
        self._lock = threading.Lock()
        self.vm: Optional[CockpitViewModel] = None
        self.printed = 0                  # the model's ``appended`` already on screen

    def on_frame(self, frame: Mapping[str, Any]) -> bool:
        """A ``view`` frame from the daemon. A patch that does not follow what
        this screen has is dropped and a snapshot asked for. NEVER raises."""
        try:
            with self._lock:
                vm = from_wire(frame.get("view"), self.vm)
                if vm is None:
                    asked = self.ask
                else:
                    asked = self.redraw
                    self._take(vm)
            if asked is not None:
                asked()
            return vm is not None
        except Exception:  # noqa: BLE001
            logger.debug("[cockpit] a view frame was not drawn", exc_info=True)
            return False

    def show(self, vm: CockpitViewModel) -> None:
        """The model itself (the daemon's own REPL). NEVER raises."""
        try:
            with self._lock:
                self._take(vm)
        except Exception:  # noqa: BLE001
            logger.debug("[cockpit] the model was not drawn", exc_info=True)

    def _take(self, vm: CockpitViewModel) -> None:
        fresh = min(len(vm.entries), max(0, vm.appended - self.printed))
        if fresh:
            width = max(1, int(self._width()))
            lines = render_transcript(dataclasses.replace(vm, entries=vm.entries[-fresh:]), width)
            for line in ([()] if self.printed else []) + list(lines):
                self._emit(markup(line))
        self.vm, self.printed = vm, vm.appended
        self._name_tab(vm)

    def _name_tab(self, vm: CockpitViewModel) -> None:
        """The tab's title (``cockpit_hints.tab_title``), written when it changed."""
        said = tab_title(vm) if self._title is not None else None
        if said is not None and said != self._titled:
            self._titled = said
            self._title(said)

    def around_prompt(self) -> Optional[Tuple[List[str], List[str]]]:
        """The live region as markup lines for a screen that draws around its
        own prompt: ``(above it, below it)``; None before the first model."""
        with self._lock:
            vm = self.vm
        if vm is None:
            return None
        if self._local is not None:
            vm = self._local(vm)
        rows = max(0, int(self._rows())) if self._rows is not None else None
        above, _own, below = live_parts(vm, max(1, int(self._width())), rows=rows, now=self._clock())
        return [markup(line) for line in above], [markup(line) for line in below]

    def toolbar(self, taken: int = 0) -> str:
        """The live region as markup lines, less what the prompt draws; ""
        before the first model. *taken* is how many rows under the prompt
        something else has drawn (the command list): the Task blocks give way
        to them."""
        with self._lock:
            vm = self.vm
        if vm is None:
            return ""
        if self._local is not None:
            vm = self._local(vm)
        rows = max(0, int(self._rows()) - max(0, int(taken))) if self._rows is not None else None
        lines = render_live(vm, max(1, int(self._width())), rows=rows, now=self._clock(), prompt=False)
        return "\n".join(markup(line) for line in lines)


__all__ = ["STYLE_TOKENS", "Screen", "markup"]
