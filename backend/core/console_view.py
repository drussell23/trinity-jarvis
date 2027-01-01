"""
console_view - what the supervisor's terminal shows, decided in one place.

The terminal used to show every INFO record of a hundred modules (1,756 lines
in the 18:30 boot of 2026-10-14) above the status region, so what was going
on -- which phase, what JARVIS did with a command -- scrolled past inside
noise. The session log keeps all of it (``session_log.SessionLogHandler``);
the terminal shows a VIEW of it:

* **narrative lines**: what a person follows -- each boot phase as it
  finishes ("✓ Preflight  15.7s"), each command and what JARVIS did with it.
  They are log records of :data:`NARRATIVE_LOGGER` carrying a ``console_tone``,
  so the session log, the IPC viewer and the terminal all receive the same
  record;
* **records at or above the view's threshold**, set by the existing
  ``JARVIS_UI_VERBOSITY`` (``--verbosity``; ``--verbose`` means ``debug``):
  ``summary`` shows errors, ``ops`` (the default) warnings and errors,
  ``debug`` everything the loggers emit -- today's full stream.

The view can be changed while JARVIS runs (:func:`cycle_verbosity`, bound to
a key by the status region), so the full stream is one key away.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, List, Optional, Set, Tuple
from backend.core import ref_prefixes

#: Ordered quietest first; ``cycle_verbosity`` walks this order.
VERBOSITIES: Tuple[str, ...] = ("summary", "ops", "debug")
_DEFAULT = "ops"

#: The lowest record level each view shows (narrative lines always show).
_THRESHOLDS: Dict[str, int] = {
    "summary": logging.ERROR,
    "ops": logging.WARNING,
    "debug": logging.NOTSET,
}

#: What each view is called where it is shown to the user.
VIEW_NAMES: Dict[str, str] = {"summary": "quiet", "ops": "normal", "debug": "full log"}

#: The logger narrative lines are recorded under.
NARRATIVE_LOGGER = "jarvis.console"

#: tone -> (glyph, ANSI style). The glyphs follow Claude Code's transcript:
#: "›" what the user asked, "⏺" what JARVIS answered, "⎿" what it did.
_TONES: Dict[str, Tuple[str, str]] = {
    "done": ("✓", "\033[92m"),
    "failed": ("✗", "\033[91m"),
    "command": ("›", "\033[1m"),
    "reply": ("⏺", "\033[96m"),
    "detail": ("  ⎿", "\033[2m"),
    "note": ("·", "\033[2m"),
    "expanded": ("▾", "\033[2m"),
    # The session's own milestones: it began, JARVIS is ready, it is stopping.
    "title": ("✻", "\033[1;96m"),
    # The session's opening: the title with JARVIS's mark, boxed (render).
    "masthead": ("✻", "\033[1;96m"),
    # JARVIS is ready: boxed like the opening (render), so it cannot be missed.
    "online": ("●", "\033[1;92m"),
    "degraded": ("◐", "\033[1;93m"),
    "stopping": ("○", "\033[2m"),
    # What was heard and not acted on, and an interruption of JARVIS.
    "heard": ("🎙", "\033[2m"),
    "interrupted": ("⏹", "\033[93m"),
}

#: An ordinary record's glyph and style, by level (highest first): the same
#: line whoever logged it -- the kernel or a module.
_LEVELS: Tuple[Tuple[int, str, str], ...] = (
    (logging.ERROR, "✗", "\033[91m"),
    (logging.WARNING, "⚠", "\033[93m"),
    (logging.NOTSET, "·", "\033[2m"),
)
#: Loggers whose name says nothing a line's own text does not (the kernel's
#: lines carry their "[Kernel]"-style tag).
_UNNAMED_SOURCES = frozenset({"jarvis.kernel", "root", "__main__", "unified_supervisor"})
_RESET = "\033[0m"
_DIM = "\033[2m"

_lock = threading.Lock()
_override: Optional[str] = None


def _normalized(value: str) -> Optional[str]:
    value = (value or "").strip().lower()
    return value if value in VERBOSITIES else None


def verbosity() -> str:
    """The view in force: the one chosen at runtime, else the configured one."""
    with _lock:
        if _override is not None:
            return _override
    return _normalized(os.environ.get("JARVIS_UI_VERBOSITY", "")) or _DEFAULT


def set_verbosity(value: str) -> str:
    """Choose the view for the rest of this run; returns the one in force."""
    global _override
    chosen = _normalized(value)
    if chosen is not None:
        with _lock:
            _override = chosen
    return verbosity()


def cycle_verbosity() -> str:
    """Move to the next more detailed view (wrapping to the quietest)."""
    current = verbosity()
    return set_verbosity(VERBOSITIES[(VERBOSITIES.index(current) + 1) % len(VERBOSITIES)])


def threshold() -> int:
    return _THRESHOLDS[verbosity()]


def tone_of(record: logging.LogRecord) -> Optional[str]:
    """The narrative tone a record carries, or None for an ordinary record."""
    tone = getattr(record, "console_tone", None)
    return tone if tone in _TONES else None


def shows(levelno: int, tone: Optional[str] = None) -> bool:
    """Whether the terminal shows a record of *levelno* (or narrative *tone*)."""
    return tone is not None or levelno >= threshold()


def applies(stream=None) -> bool:
    """Is there a terminal for the view to shape? Only when *stream* (this
    process's stdout) is an interactive console. Output already going to a
    file, a pipe or a service manager (``--restart``'s detached runner,
    ``jarvis.ps1 start``) IS the record: nothing is withheld from it, and it
    is written as records, not as a terminal's view of them."""
    stream = sys.stdout if stream is None else stream
    try:
        return bool(stream) and os.isatty(stream.fileno())
    except Exception:  # noqa: BLE001 -- closed, detached, or no fileno: not a terminal
        return False


class ConsoleFilter(logging.Filter):
    """The view, applied to a terminal handler. Reads the view per record, so
    a change made while JARVIS runs takes effect on the next line."""

    def filter(self, record: logging.LogRecord) -> bool:
        return shows(record.levelno, tone_of(record))


# ---------------------------------------------------------------------------
# Folds: long text shows its head; the rest is one key away (Claude Code's
# "… +N lines"). The parked text lives in the cockpit's BoundedBodyStore --
# the substrate the ov cockpit's /expand serves -- under this view's own ref
# family; the session log always has the whole text.
# ---------------------------------------------------------------------------

#: Tones whose text folds when long ("command" is what the user typed).
_FOLDED_TONES = frozenset({"reply", "detail", "failed", "done", "note"})


def _env_int(name: str, default: int, floor: int = 0) -> int:
    try:
        return max(floor, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


def fold_lines() -> int:
    """Lines of a long text shown before its fold (``JARVIS_CONSOLE_FOLD_LINES``;
    0 shows everything)."""
    return _env_int("JARVIS_CONSOLE_FOLD_LINES", 4)


_store = None
_store_lock = threading.Lock()
_expanded: set = set()


def _fold_prefix() -> str:
    """The fold store's prefix: the registry's. ``JARVIS_CONSOLE_FOLD_PREFIX``
    no longer sets it -- a prefix chosen at run time could name another
    kind of reference -- and is said once when set."""
    if os.environ.get("JARVIS_CONSOLE_FOLD_PREFIX", "").strip():
        logging.getLogger(__name__).warning(
            "[console] JARVIS_CONSOLE_FOLD_PREFIX no longer sets anything: folded texts are %sN "
            "(backend/core/ref_prefixes.py)", ref_prefixes.CONSOLE_FOLD)
    return ref_prefixes.CONSOLE_FOLD


def fold_store():
    """This terminal's parked texts: a BoundedBodyStore with its own ref
    family (``ref_prefixes.CONSOLE_FOLD``: it used ``r-``, the operation
    timeline's) and capacity (``JARVIS_CONSOLE_FOLD_STORE_SIZE``), outside
    the cockpit's spine."""
    global _store
    with _store_lock:
        if _store is None:
            from backend.core.ouroboros.battle_test.tool_render_store import BoundedBodyStore
            _store = BoundedBodyStore(
                capacity=_env_int("JARVIS_CONSOLE_FOLD_STORE_SIZE", 50, floor=1),
                ref_prefix=_fold_prefix(),
                spine_kind=None)
        return _store


def _park(title: str, body: str) -> str:
    return fold_store().store(op_id="console", round_index=0, tool_name=title,
                              body=body, summary=title).ref


# ---------------------------------------------------------------------------
# Withheld lines: what the view leaves out, kept for a while so a finished
# boot phase can carry the lines logged while it ran, folded under its ✓.
# ---------------------------------------------------------------------------

_withheld: Deque[Tuple[float, str]] = deque(
    maxlen=_env_int("JARVIS_CONSOLE_WITHHELD_LINES", 5000, floor=1))


def withhold(plain: str, at: Optional[float] = None) -> None:
    """A line the view leaves out of the terminal: into the session log, and
    into the window a phase's fold is cut from."""
    from backend.core.session_log import log_only
    log_only(plain)
    _withheld.append((time.time() if at is None else at, plain))


def withheld_between(start: float, end: float) -> List[str]:
    """Withheld lines logged from *start* to *end* (wall-clock seconds)."""
    return [line for at, line in list(_withheld) if start <= at <= end]


class WithheldRecorder(logging.Handler):
    """Keeps the records the view leaves out of the terminal, for the phase
    folds (the session log has them through its own handler)."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if tone_of(record) is None and not shows(record.levelno):
                _withheld.append((record.created, self.format(record)))
        except Exception:  # noqa: BLE001 -- logging never raises into its caller
            self.handleError(record)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def render(text: str, tone: str, *, color: bool = True, suffix: str = "",
           body: str = "") -> str:
    """A narrative line as the terminal shows it. A long *text* folds after
    ``fold_lines()`` lines and a *body* (a phase's log lines) folds whole;
    either leaves one "… +N lines" line naming its ref."""
    if tone in _BOXED_TONES:
        if suffix:                                 # how long it took: under the title, in the box
            title, _, rest = text.partition("\n")
            text = "\n".join(part for part in (title, suffix, rest) if part)
        return _boxed(text, tone, color=color)
    glyph, style = _TONES.get(tone, _TONES["note"])
    lines = text.splitlines() or [text]
    hidden, ref = 0, ""
    limit = fold_lines()
    if tone in _FOLDED_TONES and limit and len(lines) > limit:
        hidden += len(lines) - limit
        ref = _park(lines[0], text + (("\n\n" + body) if body else ""))
        lines = lines[:limit]
    elif body:
        ref = _park(lines[0], body)
    if body:
        hidden += len(body.splitlines())
    indent = " " * (_cells(glyph) + 1)
    # The suffix (how long it took) belongs to the first line, where the
    # eye reads what happened; the rest of the text continues under it.
    head, rest = lines[0], lines[1:]
    folded_text = len(lines) < len(text.splitlines())
    if ref and not folded_text:
        # Only a body is folded (a phase's log lines): the count rides on
        # the line itself -- a second line under every phase of a boot was
        # half the checklist. The key that opens it is named once, in the
        # status region's footer.
        suffix = " · ".join(part for part in (suffix, f"+{hidden} line{'s' if hidden != 1 else ''} {ref}") if part)
    if suffix:
        head += f"  {_DIM}{suffix}{_RESET}" if color else f"  {suffix}"
    shown = ("\n" + indent).join([head] + rest)
    if not color:
        line = f"{glyph} {shown}"
    else:
        line = (f"{style}{glyph} {shown}{_RESET}" if tone in _DIM_TONES
                else f"{style}{glyph}{_RESET} {shown}")
    if tone in _OPENING_TONES:
        line = "\n" + line        # a turn, or a milestone, begins: set apart from what came before
    if ref and folded_text:
        key = expand_key()
        marker = f"… +{hidden} lines ({key} to expand · {ref})" if key else f"… +{hidden} lines ({ref})"
        line += "\n" + indent + (f"{_DIM}{marker}{_RESET}" if color else marker)
    return line


#: JARVIS's mark, drawn at the top of the session's opening box -- the logo
#: the boot opened with until the terminal got one writer (2026-11-14), now
#: drawn by that writer rather than printed around it.
MARK: Tuple[str, ...] = (
    "     ██╗ █████╗ ██████╗ ██╗   ██╗██╗███████╗",
    "     ██║██╔══██╗██╔══██╗██║   ██║██║██╔════╝",
    "     ██║███████║██████╔╝██║   ██║██║███████╗",
    "██   ██║██╔══██║██╔══██╗╚██╗ ██╔╝██║╚════██║",
    "╚█████╔╝██║  ██║██║  ██║ ╚████╔╝ ██║███████║",
    " ╚════╝ ╚═╝  ╚═╝╚═╝  ╚═╝  ╚═══╝  ╚═╝╚══════╝",
)
_BOLD = "\033[1m"


def _columns() -> int:
    """The width of the terminal this view is drawn on, read when drawn (a
    resized window, or an attached viewer's own terminal, gets its own) --
    asked of the terminal itself (``session_log.terminal_size``: descriptor
    1 may be the channel native output is read from, which has no width)."""
    from backend.core.session_log import terminal_size
    return terminal_size().columns


#: Tones drawn as a box centred on the terminal (:func:`_boxed`): the
#: session's opening, and the moment JARVIS is ready -- the two things a
#: person looks for in a boot. tone -> the mark drawn above its words.
_BOXED_TONES: Dict[str, Tuple[str, ...]] = {"masthead": MARK, "online": (), "degraded": ()}


def _boxed(text: str, tone: str, *, color: bool = True, columns: Optional[int] = None) -> str:
    """A milestone as a box in the transcript (the way Claude Code opens),
    centred on the terminal: the tone's mark, then *text* -- its first line
    the title (bold), the rest of its first paragraph as written, and any
    paragraph after a blank line quiet (dim) -- each line centred.

    The box is as wide as its widest line, so it fits whatever the kernel
    says. When the terminal is too narrow for the mark, the mark is
    dropped; when it is too narrow for the box too, the lines are drawn as
    ordinary lines: a box that wraps is worse than none. A terminal whose
    width is not known gets the box at the left edge.
    """
    paragraphs = [[line.strip() for line in part.splitlines() if line.strip()]
                  for part in text.split("\n\n")]
    paragraphs = [part for part in paragraphs if part] or [[text.strip()]]
    glyph, frame_style = _TONES[tone]
    lines = [line for part in paragraphs for line in part]
    columns = _columns() if columns is None else columns
    room = columns - 4 if columns > 0 else None          # "│ " and " │"
    words_width = max(_cells(line) for line in lines)
    art = _BOXED_TONES.get(tone, ())
    mark = list(art) if art and (room is None or max(map(_cells, art)) <= room) else []
    if room is not None and words_width > room:
        plain = "title" if tone == "masthead" else tone
        first = render_line(lines[0], plain, color=color)
        return "\n" + "\n".join([first] + [render_line(line, "detail", color=color) for line in lines[1:]])
    inner = max([words_width] + [_cells(m) for m in mark])
    mark_width = max(map(_cells, mark)) if mark else 0
    frame = frame_style if color else ""
    reset = _RESET if color else ""
    margin = " " * max(0, (columns - (inner + 4)) // 2) if columns > 0 else ""

    def row(content: str, width: int, style: str) -> str:
        left = (inner - width) // 2
        body = " " * left + (f"{style}{content}{reset}" if color and style else content) + " " * (inner - width - left)
        return f"{margin}{frame}│{reset} {body} {frame}│{reset}"

    rows = [f"{margin}{frame}╭{'─' * (inner + 2)}╮{reset}"]
    # The mark's rows share one left edge (their art is aligned to it): the
    # block is centred, not each row. Its colours are the title's own
    # (title_art): a still frame of the wave the status region animates.
    for m in mark:
        padded = m + " " * (mark_width - _cells(m))
        if color:
            from backend.core.title_art import paint
            rows.append(row(paint(padded, mark_width), mark_width, ""))
        else:
            rows.append(row(padded, mark_width, ""))
    if mark:
        rows.append(row("", 0, ""))
    for index, part in enumerate(paragraphs):
        if index:
            rows.append(row("", 0, ""))
        for position, line in enumerate(part):
            style = (frame_style if tone != "masthead" else _BOLD) if index == 0 and position == 0 \
                else "" if index == 0 else _DIM
            rows.append(row(line, _cells(line), style))
    rows.append(f"{margin}{frame}╰{'─' * (inner + 2)}╯{reset}")
    return "\n" + "\n".join(rows)


def render_line(text: str, tone: str, *, color: bool = True) -> str:
    """One line in *tone*, with no opening blank line and no folding."""
    glyph, style = _TONES.get(tone, _TONES["note"])
    if not color:
        return f"{glyph} {text}"
    return f"{style}{glyph} {text}{_RESET}" if tone in _DIM_TONES else f"{style}{glyph}{_RESET} {text}"


#: Tones that open something new (what the user asked; the session's own
#: milestones): shown with a blank line above, as a transcript sets turns apart.
_OPENING_TONES = frozenset({"command", "title", "masthead", "online", "degraded"})

#: Tones whose whole line is drawn in the tone's (dim) style.
_DIM_TONES = frozenset({"detail", "note", "expanded", "stopping", "heard"})


def _cells(text: str) -> int:
    """Terminal columns *text* takes: an emoji glyph is two; a combining
    mark, a joiner or a variation selector none."""
    import unicodedata
    return sum(0 if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf")
               else 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def source_of(record: logging.LogRecord) -> str:
    """Who logged *record*, as the terminal names it: the last part of the
    logger's name; nothing for the kernel's own lines."""
    name = record.name or ""
    return "" if name in _UNNAMED_SOURCES else name.rsplit(".", 1)[-1]


def render_plain(record: logging.LogRecord, *, color: bool = True) -> str:
    """An ordinary record as the terminal shows it: the level's glyph, what
    was said, then -- dim -- who said it (and, in the full-log view, when).
    One format for every writer. Continuation lines sit under the text."""
    glyph, style = next((g, st) for level, g, st in _LEVELS if record.levelno >= level)
    lines = record.getMessage().splitlines() or [""]
    indent = " " * (_cells(glyph) + 1)
    tail = [part for part in (source_of(record),
                              time.strftime("%H:%M:%S", time.localtime(record.created))
                              if verbosity() == "debug" else "") if part]
    head = lines[0]
    quiet = record.levelno < logging.WARNING
    if tail:
        head += (f"  {_DIM}{' · '.join(tail)}{_RESET}" if color and not quiet else f"  {' · '.join(tail)}")
    shown = ("\n" + indent).join([head] + lines[1:])
    if not color:
        return f"{glyph} {shown}"
    return f"{style}{glyph} {shown}{_RESET}" if quiet else f"{style}{glyph}{_RESET} {shown}"


def render_record(record: logging.LogRecord, *, color: bool = True) -> Optional[str]:
    """A narrative record rendered for the terminal; None for ordinary ones."""
    tone = tone_of(record)
    if tone is None:
        return None
    return render(record.getMessage(), tone, color=color,
                  suffix=str(getattr(record, "console_suffix", "") or ""),
                  body=str(getattr(record, "console_body", "") or ""))


def narrate(text: str, tone: str = "note", *, suffix: str = "", body: str = "",
            console_only: bool = False) -> None:
    """Put a line in the terminal's narrative -- and, like any record, in the
    session log and the IPC stream, unless *console_only* (a view action,
    such as an expansion, re-shows what the log already has). *body* is
    folded under the line. Never raises."""
    text = (text or "").strip()
    if not text:
        return
    try:
        logging.getLogger(NARRATIVE_LOGGER).info(
            text, extra={"console_tone": tone if tone in _TONES else "note",
                         "console_suffix": suffix, "console_body": body,
                         "console_only": console_only})
    except Exception:  # noqa: BLE001 -- narration never breaks what it narrates
        pass


def is_console_only(record: logging.LogRecord) -> bool:
    return bool(getattr(record, "console_only", False))


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------

def view_key() -> str:
    """The key that changes the view (``JARVIS_CONSOLE_VIEW_KEY``; empty: none)."""
    return os.environ.get("JARVIS_CONSOLE_VIEW_KEY", "v").strip()[:1]


def expand_key() -> str:
    """The key that opens a fold (``JARVIS_CONSOLE_EXPAND_KEY``; empty: none)."""
    return os.environ.get("JARVIS_CONSOLE_EXPAND_KEY", "e").strip()[:1]


def cycle_view() -> None:
    """Move the terminal to the next view and say so."""
    narrate(f"Terminal view: {VIEW_NAMES[cycle_verbosity()]}", "note", console_only=True)


def expand_latest() -> Optional[str]:
    """Open the newest fold not opened yet -- each press goes one further
    back. Returns its ref, or None when every fold is open or evicted."""
    store = fold_store()
    for ref in reversed(store.all_refs()):
        stored = store.lookup(ref)
        if ref in _expanded or stored is None:
            continue
        _expanded.add(ref)
        # The text heads itself when it is the line that folded (a reply);
        # a phase's lines are headed by the phase they belong to.
        header = ref if stored.body.startswith(stored.summary) else f"{stored.summary} · {ref}"
        narrate(f"{header}\n{stored.body}", "expanded", console_only=True)
        return ref
    narrate("Nothing folded is left to expand.", "note", console_only=True)
    return None


#: A key this terminal answers: which key (read when pressed, so its setting
#: is live), what it does, and what the footer calls it (also live: "view:
#: normal" changes with the view).
KeyBinding = Tuple[Callable[[], str], Callable[[], object], Callable[[], str]]

#: An OPERATOR key acts on JARVIS itself (a voice calibration session), not on
#: one terminal's view of it: a terminal attached to the running kernel
#: (``supervisor_ipc``) may press it, its keyboard being the operator's at the
#: Mac as much as the kernel's own. The view and expand keys stay each
#: terminal's own.

_KEYS_LOCK = threading.Lock()
#: The terminal's own keys, then what other parts of the process registered
#: (the voice calibration key, when the Mac's voice loop runs here).
_REGISTERED: List[KeyBinding] = [
    (view_key, cycle_view, lambda: f"view: {VIEW_NAMES[verbosity()]}"),
    (expand_key, expand_latest, lambda: "expand"),
]
#: The registered actions that are operator keys.
_OPERATOR: List[Callable[[], object]] = []
#: Keys an activity holds while it runs (a capture session's stop, keep,
#: discard): owner -> {key: (action, name)}. They take precedence over the
#: registered keys while held, and leave with their owner.
_MODAL: "Dict[str, Dict[str, Tuple[Callable[[], object], str]]]" = {}
#: Owners whose held keys are operator keys.
_OPERATOR_HOLDERS: Set[str] = set()
_listening = threading.Event()
#: Attached terminals answering this process's operator keys (supervisor_ipc).
_remote_listeners: Set[str] = set()
#: Told when the keys -- or what they are called -- may have changed.
_watchers: List[Callable[[], None]] = []
#: Who pressed the key being answered (an attached terminal's tty), for the
#: action that records it; empty for this process's own terminal.
_origin = threading.local()


def register_key(key: Callable[[], str], action: Callable[[], object], name: Callable[[], str],
                 *, operator: bool = False) -> None:
    """Answer *key* in this process's terminal (idempotent per action);
    *operator*: an attached terminal may press it too."""
    with _KEYS_LOCK:
        if all(a is not action for _, a, _ in _REGISTERED):
            _REGISTERED.append((key, action, name))
            if operator:
                _OPERATOR.append(action)
    keys_changed()


def hold_keys(owner: str, keys: Dict[str, Tuple[Callable[[], object], str]], *, operator: bool = False) -> None:
    """While *owner*'s activity runs, these keys mean what it says (replacing
    whatever *owner* held before); *operator* as for :func:`register_key`."""
    with _KEYS_LOCK:
        _MODAL[owner] = {k.lower(): v for k, v in keys.items() if k}
        (_OPERATOR_HOLDERS.add if operator else _OPERATOR_HOLDERS.discard)(owner)
    keys_changed()


def release_keys(owner: str) -> None:
    with _KEYS_LOCK:
        _MODAL.pop(owner, None)
        _OPERATOR_HOLDERS.discard(owner)
    keys_changed()


def watch_keys(callback: Callable[[], None]) -> None:
    """Call *callback* whenever the keys, or their names, may have changed."""
    with _KEYS_LOCK:
        if callback not in _watchers:
            _watchers.append(callback)


def unwatch_keys(callback: Callable[[], None]) -> None:
    with _KEYS_LOCK:
        if callback in _watchers:
            _watchers.remove(callback)


def keys_changed() -> None:
    """Tell the watchers (an activity whose key names follow its state calls
    this as its state changes). NEVER raises."""
    with _KEYS_LOCK:
        watchers = list(_watchers)
    for callback in watchers:
        try:
            callback()
        except Exception:  # noqa: BLE001 -- a watcher never breaks a key
            pass


def operator_keys() -> Dict[str, str]:
    """key -> name of the operator keys in force now (an attached terminal's footer)."""
    with _KEYS_LOCK:
        operator_actions = list(_OPERATOR)
        operator_held = {k for owner in _OPERATOR_HOLDERS for k in _MODAL.get(owner, {})}
    return {key: name for key, (action, name) in _resolved().items()
            if key in operator_held or any(action is a for a in operator_actions)}


def press_operator_key(key: str, *, origin: str = "") -> bool:
    """An attached terminal pressed *key*: answer it if it is an operator key
    in force now, with *origin* (its tty) readable by the action
    (:func:`key_origin`). True when answered. NEVER raises."""
    key = (key or "").lower()[:1]
    if key not in operator_keys():
        return False
    action = key_bindings().get(key)
    if action is None:
        return False
    _origin.value = origin
    try:
        action()
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        _origin.value = ""


def key_origin() -> str:
    """The terminal that pressed the key being answered ("" for this process's own)."""
    return getattr(_origin, "value", "") or ""


def set_remote_listener(listener: str, listening: bool) -> None:
    """An attached terminal started (or stopped) answering the operator keys."""
    with _KEYS_LOCK:
        (_remote_listeners.add if listening else _remote_listeners.discard)(listener)


def _resolved() -> "Dict[str, Tuple[Callable[[], object], str]]":
    """key -> (action, name): registered keys, then held ones over them."""
    with _KEYS_LOCK:
        registered = list(_REGISTERED)
        held = [dict(v) for v in _MODAL.values()]
    out: Dict[str, Tuple[Callable[[], object], str]] = {}
    for key_of, action, name_of in registered:
        try:
            key = (key_of() or "").lower()
            if key:
                out[key] = (action, name_of())
        except Exception:  # noqa: BLE001 -- one bad binding never takes the keys down
            continue
    for keys in held:
        out.update(keys)
    return out


def key_bindings() -> Dict[str, Callable[[], object]]:
    """The keys this terminal answers now (configured ones only)."""
    return {key: action for key, (action, _name) in _resolved().items()}


def key_hint() -> str:
    """The keys, as the status region's footer names them."""
    return " · ".join(f"{key} {name}" for key, (_action, name) in _resolved().items())


def keys_listening() -> bool:
    """Is this process's terminal answering keys (an interactive listener runs)?"""
    return _listening.is_set()


def operator_keys_listening() -> bool:
    """Can the operator press this process's operator keys anywhere: its own
    terminal, or a terminal attached to it?"""
    with _KEYS_LOCK:
        remote = bool(_remote_listeners)
    return keys_listening() or remote


class ConsoleKeys:
    """Answers single keys from an interactive terminal: ``msvcrt`` on
    Windows; cbreak mode on POSIX, which keeps Ctrl+C a signal and is put
    back however the listener ends. Keys without a binding are ignored."""

    def __init__(self, bindings: Optional[Dict[str, Callable[[], object]]] = None,
                 poll_s: float = 0.25) -> None:
        #: Fixed bindings (a caller's own), else None: the process's keys,
        #: resolved at each press -- a key registered or held later answers.
        self._bindings = {k.lower(): a for k, a in bindings.items()} if bindings is not None else None
        self._poll_s = poll_s
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        #: A stop reaches a listener that is waiting for a key (POSIX): a pipe
        #: the wait also watches, so stopping never costs a poll.
        self._wake: Optional[Tuple[int, int]] = None
        self._wake_lock = threading.Lock()           # the pipe is never written once closed

    def start(self) -> bool:
        stdin = sys.stdin
        try:
            interactive = bool(self._current()) and stdin is not None and stdin.isatty()
        except (ValueError, OSError):
            interactive = False
        if not interactive:
            return False
        self._stop.clear()
        self._wake = os.pipe() if os.name != "nt" else None
        self._thread = threading.Thread(target=self._run, name="console_keys", daemon=True)
        self._thread.start()
        if self._bindings is None:
            _listening.set()
        return True

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        with self._wake_lock:
            if self._wake is not None:
                _write_quietly(self._wake[1], b"x")
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, 2 * self._poll_s))
        if thread is not None and self._bindings is None:
            _listening.clear()
        self._thread = None

    def _current(self) -> Dict[str, Callable[[], object]]:
        return self._bindings if self._bindings is not None else key_bindings()

    def handle(self, char: str) -> None:
        action = self._current().get((char or "").lower())
        if action is not None:
            try:
                action()
            except Exception:  # noqa: BLE001 -- a key never breaks the terminal
                pass

    def _run(self) -> None:
        """Until stopped, or until the terminal is gone: then nothing answers
        keys here, and that is said (``keys_listening``)."""
        try:
            if os.name == "nt":
                self._listen_windows()
            else:
                self._listen_posix()
        except (OSError, ValueError):               # no terminal to listen on
            pass
        finally:
            with self._wake_lock:
                wake, self._wake = self._wake, None
                for fd in wake or ():
                    _close_quietly(fd)
            if self._bindings is None:
                _listening.clear()

    def _listen_windows(self) -> None:
        import msvcrt
        while not self._stop.is_set():
            if msvcrt.kbhit():
                self.handle(msvcrt.getwch())
            else:
                self._stop.wait(self._poll_s)

    def _listen_posix(self) -> None:
        import termios
        import tty
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        # NOW, both times, never "once the output has drained": a terminal
        # whose output nobody reads (paused with Ctrl-S; a pty left unread)
        # never drains, and this thread waited there for good -- no key was
        # answered, and stop() waited out its join and left the thread behind
        # (measured 2026-12-27; the other threads go on).
        try:
            tty.setcbreak(fd, termios.TCSANOW)
            while not self._stop.is_set() and self._answer(fd):
                pass
        finally:
            try:
                termios.tcsetattr(fd, termios.TCSANOW, saved)
            except (termios.error, OSError, ValueError):   # the terminal is gone: nothing to put back
                pass

    def _answer(self, fd: int) -> bool:
        """One wait for a key, answered. False when the terminal is gone (its
        window closed, the pty hung up): a read of it then returns nothing, at
        once, for ever -- until 2026-12-27 the listener asked again each time
        and held a core until the shutdown deadline ended the process."""
        import select
        wake = self._wake[0] if self._wake is not None else None
        try:
            ready, _, _ = select.select([fd] + ([wake] if wake is not None else []), [], [], self._poll_s)
            if fd not in ready:
                return True
            pressed = os.read(fd, 1)
        except (OSError, ValueError):
            return False
        if not pressed:
            return False
        self.handle(pressed.decode(errors="ignore"))
        return True


def _write_quietly(fd: int, data: bytes) -> None:
    try:
        os.write(fd, data)
    except (OSError, ValueError):
        pass


def _close_quietly(fd: int) -> None:
    try:
        os.close(fd)
    except (OSError, ValueError):
        pass


def seconds(value: float) -> str:
    """A duration as the narrative shows it."""
    if value < 10:
        return f"{value:.1f}s"
    if value < 90:
        return f"{value:.0f}s"
    return f"{value / 60:.1f}m"


def phase_title(phase: str) -> str:
    """A phase identifier as a person reads it ("clean_slate" -> "Clean slate")."""
    words = (phase or "").replace("-", " ").replace("_", " ").split()
    return " ".join(words).capitalize() if words else "Phase"


__all__ = [
    "ConsoleFilter", "ConsoleKeys", "NARRATIVE_LOGGER", "VERBOSITIES", "VIEW_NAMES",
    "WithheldRecorder", "cycle_verbosity", "cycle_view", "expand_key", "expand_latest",
    "KeyBinding", "fold_lines", "fold_store", "hold_keys", "is_console_only", "key_bindings", "key_hint",
    "key_origin", "keys_changed", "keys_listening", "narrate", "operator_keys", "operator_keys_listening",
    "press_operator_key", "register_key", "release_keys", "set_remote_listener", "unwatch_keys", "watch_keys",
    "phase_title", "render", "render_plain", "render_record", "seconds", "source_of", "set_verbosity", "shows", "threshold",
    "tone_of", "verbosity", "view_key", "withhold", "withheld_between",
]
