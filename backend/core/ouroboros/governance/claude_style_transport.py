"""Claude-style CommProtocol transport — terse one-line-per-op rendering.

Closes the "O+V's flowing-CLI metaphor doesn't match CC's tool-call
metaphor" UX gap. CC shows discrete actions as single-line blocks
with bullet markers (●/✓/✗); each tool call is one visible unit
that fades to the scroll area when complete. O+V's :class:`Serpent-
Transport` builds multi-line per-op blocks (`┌ ... │ sensed │ route
│ planning │ routing │ synthesizing`) which scroll quickly into
unreadable cascades.

This transport is a **parallel implementation** of the same
:class:`CommProtocol` transport contract that :class:`Serpent-
Transport` satisfies. Operator picks via ``JARVIS_RENDER_MODE``
(``claude`` | ``serpent``). Both transports remain available; the
default flips to ``claude`` for the cleaner look.

Architectural pillars:

  1. **Same contract, different idiom** — implements ``async send(msg)``
     consuming :class:`CommMessage` events (INTENT / HEARTBEAT /
     DECISION / POSTMORTEM). No new message types needed; no
     producer-side changes required. The transport IS the rendering
     surface.
  2. **One line per op transition** — INTENT prints a single
     ``⏺ <Sensor> · <summary>`` line; DECISION prints
     ``✓ <Sensor> · <summary> · Xs`` (success), ``✗ … · shed: <reason>``
     (failure) or ``⎿ … · no change`` with the model's own reason
     beneath. No per-phase emoji cascade; no multi-line block per op;
     no truncated ids (OV_DESIGN_LANGUAGE §3 — a hash earns its place
     only as an ``/expand``-able ref, and these are not).
  3. **Status marks from a closed taxonomy** — :class:`OpStatusGlyph`,
     six STATUSES whose marks are NAMES in the design-language ration
     (``theme.mark``): one glyph table for every surface, one ASCII
     degradation. AST-pinned on the member names.
  3b. **The organism narrates** (2026-09-06) — this transport is the
     default renderer, and until now it was the one surface with no
     voice: the 💭 intent SerpentFlow requests on ``op_started`` and the
     🗣 preamble it prints on ``op_tool_start`` are SerpentFlow methods,
     which the default mode never calls. The transport now uses the SAME
     producers (``intent_prompter``, ``tool_preamble_synthesizer``) and
     renders every frame that commits to the ``NarrativeChannel`` through
     the same renderer, so plan prose, repair prose and postmortems
     arrive too — one subscription, one seam (``_safe_print``), mirrored
     to every attached cockpit.
  4. **Boot-recovery suppression preserved** — same logic as
     SerpentTransport: the first ``boot_recovery_*`` reason starts
     a counter; subsequent ones increment; on first non-recovery
     INTENT, flush a single summary line ``boot recovery │ N stale
     entries reconciled``. Operator sees ONE line for all 75 stale
     entries instead of 75 individual ones.
  5. **No hardcoded colors at the print site** — every color tag
     resolves through the existing :class:`ColorRole` + theme
     substrate. Operators flip themes via
     ``JARVIS_RENDER_CONDUCTOR_PALETTE_OVERRIDE`` and the per-op
     bullet/state colors update accordingly.
  6. **Defensive everywhere** — every send/render method swallows
     exceptions. A misbehaving message cannot crash the comm-
     protocol pipeline. Mirrors SerpentTransport's never-raise
     contract.

Authority invariants (AST-pinned via
``register_shipped_invariants``):

  * No imports of ``rich`` / ``rich.*`` at module top (lazy import
    inside render methods is allowed — Rich is a hard dep of the
    underlying console regardless).
  * No imports of orchestrator / policy / iron_gate / risk_tier /
    change_engine / candidate_generator / gate / semantic_guardian /
    semantic_firewall / providers / doubleword_provider /
    urgency_router / cancel_token / conversation_bridge.
  * :class:`OpStatusGlyph` enum members match the documented closed
    set.
  * :class:`RenderMode` enum members match the documented closed
    set.
  * ``register_flags`` + ``register_shipped_invariants`` symbols
    present (auto-discovery contract).

Kill switches:

  * ``JARVIS_RENDER_MODE`` — ``claude`` (default) or ``serpent``
    (legacy SerpentFlow per-op blocks). Hot-revert via env preserved.
  * ``JARVIS_CLAUDE_STYLE_SHOW_HEARTBEATS`` — bool, default ``false``.
    When true, HEARTBEAT messages emit phase ticks. Default is
    deliberately silent (the active line carries enough state).
"""
from __future__ import annotations

import asyncio
import enum
import logging
import os
import textwrap
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

# The UI modules every render touches, loaded with this module rather than on
# first use: a first-use import on the render path ran on the event loop and
# waited on the import lock another thread held (580 ms at boot, measured
# 2026-10-20). All stdlib-only, so this costs the import of the transport.
from backend.core.ouroboros.ui import block_protocol as _bp  # noqa: F401
from backend.core.ouroboros.ui import deck_grammar as _deck
from backend.core.ouroboros.ui import op_voice as _voice
from backend.core.ouroboros.ui import pipeline_view as _pv
from backend.core.ouroboros.ui import theme as _theme
from backend.core.ouroboros.ui.semantic_tokens import (  # noqa: E402
    role_palette as _role_palette,
)

#: Semantic colour roles — the SAME name and access pattern as every
#: other module. One vocabulary, one spelling, one owner.
_SEM = _role_palette()

logger = logging.getLogger(__name__)


CLAUDE_STYLE_TRANSPORT_SCHEMA_VERSION: str = "claude_style_transport.1"


_FLAG_RENDER_MODE = "JARVIS_RENDER_MODE"
_FLAG_CLAUDE_SHOW_HEARTBEATS = "JARVIS_CLAUDE_STYLE_SHOW_HEARTBEATS"
#: Characters of goal summary on an op line, and the wrap width of the
#: organism's narration beneath it. One budget, so the block reads as one.
_FLAG_LINE_CHARS = "JARVIS_CLAUDE_STYLE_LINE_CHARS"
_DEFAULT_LINE_CHARS = 72
_MIN_LINE_CHARS = 24
#: Lines of the model's own words shown under an outcome before the rest
#: is elided (OV_DESIGN_LANGUAGE §5: past ~8 lines it wants an /expand).
_FLAG_DETAIL_LINES = "JARVIS_CLAUDE_STYLE_DETAIL_LINES"
_DEFAULT_DETAIL_LINES = 3
#: Bound on remembered (op, round) preamble keys — a memory bound, not a
#: behaviour; the same figure SerpentFlow keeps for the same dedup.
_PREAMBLE_MEMORY = 512
#: Coalescing window for in-flight stream frames: tokens arriving inside
#: it ride one frame. The figure the stream renderer batches at.
_FLAG_STREAM_FLUSH_MS = "JARVIS_CLAUDE_STYLE_STREAM_FLUSH_MS"
_DEFAULT_STREAM_FLUSH_MS = 16
#: Per-tool durations on tool headers (``● Read(x)  13ms``). Off by default:
#: Claude Code's transcript does not time each call, and a column of
#: millisecond figures is the event log the voice replaced.
_FLAG_TOOL_TIMING = "JARVIS_CLAUDE_STYLE_TOOL_TIMING"
#: Seconds an op past its terminal transition may wait for its decision.
_FLAG_CLOSE_GRACE_S = "JARVIS_CLAUDE_STYLE_CLOSE_GRACE_S"
_DEFAULT_CLOSE_GRACE_S = 30
#: Characters of a generation kept in memory per op while it streams — a
#: memory bound (the wire frame carries only the renderer's tail cap).
_STREAM_BUFFER_CHARS = 4096


# ---------------------------------------------------------------------------
# Closed taxonomies — AST-pinned
# ---------------------------------------------------------------------------


class RenderMode(str, enum.Enum):
    """Closed taxonomy of operator-selectable render modes.

    CLAUDE: terse one-line-per-op rendering (this transport). The
    default — graduated immediately because the user explicitly asked
    for the cleaner look.

    SERPENT: legacy SerpentTransport with multi-line per-op blocks
    (``┌ … │ sensed │ route │ planning │ routing │ synthesizing``).
    Hot-revert escape hatch for operators who prefer the verbose
    flow."""

    CLAUDE = "CLAUDE"
    SERPENT = "SERPENT"


class OpStatusGlyph(enum.Enum):
    """Closed taxonomy of per-op status marks — six STATUSES.

    Each value is ``(mark, colour role, status)``. The mark is a NAME in
    the design-language ration (``theme.mark``), so this transport draws
    from the same six-glyph table as every other surface and degrades to
    ASCII with it; the colour role is a name in the semantic palette. Two
    statuses may share a mark — outcomes are told apart by colour and copy
    (OV_DESIGN_LANGUAGE §3.4), never by inventing a seventh glyph. Before
    this the transport kept bullets of its own (``· ● ◌ ⏭``): the middle
    dot is the language's SEPARATOR, and the other three are outside the
    ration, so the presentation router scrubbed them and the op lines read
    as noise on the very surface that is the default.

    Every status opens a block with the ACTION mark (2026-10-20, the
    first-person layout): each line is O+V saying something -- "Done. ...",
    "I couldn't finish ...", "I want to change ..., but ..." -- and Claude
    Code's transcript opens every such block with ``●`` at column 0, told
    apart by colour and by the sentence. A ``✓``/``⎿`` lead made an outcome
    a different shape from the opening it answers."""

    ACTIVE = ("action", "neural", "active")       # ● an op begins
    RUNNING = ("action", "heal", "running")       # ● the gate speaks, the op goes on
    DONE = ("action", "success", "done")          # ● Done. ...
    FAILED = ("action", "death", "failed")        # ● I couldn't finish ...
    CANCELLED = ("action", "dim", "cancelled")    # ● Stopped ...
    NOOP = ("action", "dim", "noop")              # ● Nothing to change ...

    @property
    def mark(self) -> str:
        return self.value[0]

    @property
    def role(self) -> str:
        return self.value[1]

    @property
    def glyph(self) -> str:
        """The rendered glyph, from the one theme table, for the terminal
        that will display it."""
        return _theme.mark(self.mark)


# ---------------------------------------------------------------------------
# Flag accessors
# ---------------------------------------------------------------------------


def _get_registry() -> Any:
    try:
        from backend.core.ouroboros.governance import flag_registry as _fr
        return _fr.ensure_seeded()
    except Exception:  # noqa: BLE001 — defensive
        return None


def resolve_render_mode() -> RenderMode:
    """Read the operator-selected render mode. Default ``CLAUDE``.
    Unknown values fall back to ``CLAUDE`` (operator typo doesn't
    accidentally restore the noisy legacy)."""
    reg = _get_registry()
    if reg is None:
        return RenderMode.CLAUDE
    raw = reg.get_str(_FLAG_RENDER_MODE, default="CLAUDE").strip().upper()
    try:
        return RenderMode(raw)
    except ValueError:
        logger.debug(
            "[claude_style_transport] unknown render mode %r, "
            "falling back to CLAUDE", raw,
        )
        return RenderMode.CLAUDE


def show_heartbeats() -> bool:
    """Whether HEARTBEAT messages emit phase ticks. Default false —
    operators get the cleaner one-line-per-op view; the active line
    carries enough state without per-tick chatter."""
    reg = _get_registry()
    if reg is None:
        return False
    return reg.get_bool(_FLAG_CLAUDE_SHOW_HEARTBEATS, default=False)


def _read_int_flag(name: str, default: int, floor: int) -> int:
    reg = _get_registry()
    if reg is None:
        return default
    try:
        return max(floor, int(str(reg.get_str(name, default=str(default))).strip()))
    except Exception:  # noqa: BLE001 — a typo in a knob never blanks a line
        return default


def line_chars() -> int:
    """Goal-summary budget and narration wrap width (``JARVIS_CLAUDE_STYLE_LINE_CHARS``)."""
    return _read_int_flag(_FLAG_LINE_CHARS, _DEFAULT_LINE_CHARS, _MIN_LINE_CHARS)


def _line_chars_pinned() -> bool:
    """Whether the operator explicitly fixed the narration column. When they
    have, that pin wins over the dynamic viewport reflow."""
    try:
        import os  # noqa: PLC0415
        if os.environ.get(_FLAG_LINE_CHARS):
            return True
        reg = _get_registry()
        return bool(reg is not None and reg.get_str(_FLAG_LINE_CHARS, default=""))
    except Exception:  # noqa: BLE001
        return False


def narration_viewport() -> int:
    """The width the organism's narration (💭 / 🗣 prose) reflows to fill —
    the ATTACHED cockpit's actual terminal width, resolved from its declared
    caps through the one geometry authority (``terminal_capabilities.
    effective_width``), so a 200-column terminal gets 200-column prose and a
    resize is honoured on the next line. Returns 0 when the operator pinned a
    fixed column (``JARVIS_CLAUDE_STYLE_LINE_CHARS``) — then ``line_chars``
    stands — or when no display has ever declared a width. NEVER raises."""
    if _line_chars_pinned():
        return 0
    try:
        from backend.core.ouroboros.battle_test.terminal_capabilities import (
            effective_width,
        )
        return int(effective_width())
    except Exception:  # noqa: BLE001
        return 0


def detail_lines() -> int:
    """Lines of the model's words under an outcome (``JARVIS_CLAUDE_STYLE_DETAIL_LINES``)."""
    return _read_int_flag(_FLAG_DETAIL_LINES, _DEFAULT_DETAIL_LINES, 1)


def stream_flush_ms() -> int:
    """Coalescing window for in-flight frames (``JARVIS_CLAUDE_STYLE_STREAM_FLUSH_MS``)."""
    return _read_int_flag(_FLAG_STREAM_FLUSH_MS, _DEFAULT_STREAM_FLUSH_MS, 1)


def close_grace_s() -> float:
    """``JARVIS_CLAUDE_STYLE_CLOSE_GRACE_S``: how long after its terminal
    transition an op may still receive the decision that says how it ended
    (default 30 s) before the transcript lets it go."""
    return float(_read_int_flag(_FLAG_CLOSE_GRACE_S, _DEFAULT_CLOSE_GRACE_S, 1))


def tool_timing() -> bool:
    """Whether tool headers carry their duration (``JARVIS_CLAUDE_STYLE_TOOL_TIMING``)."""
    reg = _get_registry()
    if reg is None:
        return False
    return reg.get_bool(_FLAG_TOOL_TIMING, default=False)


# ---------------------------------------------------------------------------
# Per-op state
# ---------------------------------------------------------------------------


@dataclass
class _OpState:
    """In-flight op state. The transport tracks one per op_id; clears
    on DECISION/POSTMORTEM."""

    op_id: str
    short_id: str
    sensor: str            # "TestFailure" / "Operation" / "GitHub Issue" / etc.
    summary: str           # the goal text from INTENT
    started_monotonic: float = field(default_factory=time.monotonic)
    risk_tier: str = ""
    target_files: tuple = ()
    goal: str = ""         # the full goal — the intent prompt wants all of it
    opening: str = ""      # what O+V said, in the first person, when it began
    ref: str = ""          # its ``o-N`` (op_block_buffer): ``/expand`` recovers it


@dataclass
class _StreamState:
    """One generation being WRITTEN, as far as the cockpit has seen it."""

    op_id: str
    provider: str = ""
    text: str = ""
    last_flush: float = 0.0
    flush_handle: Any = None
    tokens: int = 0


def _short_id(op_id: str) -> str:
    """Produce a 6-char short id mirroring SerpentFlow's
    convention. Defensive — empty input yields ``"......"``."""
    if not isinstance(op_id, str) or not op_id:
        return "......"
    if "-" in op_id:
        head, _, rest = op_id.partition("-")
        return (head + rest)[:6] or "......"
    return op_id[:6] or "......"


def _format_duration(seconds: float) -> str:
    """Render a duration in SECONDS as ``Xs`` / ``Xm Ys`` / ``Xh Ym``.
    The single formatter for every elapsed value the transport prints;
    clamps negative or absurd inputs to ``[0, 24h]`` so a bad clock can
    never corrupt the line. NEVER raises."""
    try:
        elapsed = max(0.0, min(float(seconds or 0.0), 86400.0))
    except (TypeError, ValueError):
        return "0.0s"
    if elapsed < 60:
        return f"{elapsed:.1f}s"
    if elapsed < 3600:
        return f"{int(elapsed // 60)}m {int(elapsed % 60)}s"
    return f"{int(elapsed // 3600)}h {int((elapsed % 3600) // 60)}m"


def _format_elapsed(started_monotonic: float) -> str:
    """Elapsed since a monotonic start. ``<= 0`` means this cockpit never
    observed the op's start (it was recovered at its terminal state, or the
    client attached mid-flight); the caller supplies the authoritative
    lifecycle duration instead of this local reading."""
    if started_monotonic <= 0.0:
        return "0.0s"
    return _format_duration(time.monotonic() - started_monotonic)


def _escape(s: object) -> str:
    """Neutralise model-controlled text for Rich markup without importing
    ``rich`` (an authority invariant of this module, AST-pinned). Escaping
    every "[" is a strict superset of what ``rich.markup.escape`` does, so
    no text can open a tag."""
    return str(s).replace("[", "\\[")


def _clip_words(text: object, limit: int) -> str:
    """Prose cut to ``limit`` at a word boundary (``ui.text_bounds``, the one
    definition the voice uses too)."""
    from backend.core.ouroboros.ui.text_bounds import clip_words
    return clip_words(text, limit)


def _short_path(path: object, budget: int) -> str:
    """``…/parent/file.py`` once a path outgrows its budget."""
    p = str(path or "")
    if len(p) <= budget:
        return p
    parts = [x for x in p.replace("\\", "/").split("/") if x]
    if len(parts) < 2:
        return p
    return f"{_theme.mark('ellipsis')}/{'/'.join(parts[-2:])}"


def _humanise(code: object) -> str:
    """A reason CODE as words: ``background_dw_blocked`` → ``background dw
    blocked``. The code is information; its spelling is a field name, and
    the operator never sees a field name (§3.1)."""
    return " ".join(str(code or "").strip().split("_")).strip()


#: Outcomes that end an op, and the ones O+V speaks about. ``notify_apply``
#: and a waiting ``escalated`` speak without ending it; ``written`` and a
#: route do neither (the op's next message resolves them).
_ENDING_OUTCOMES = frozenset({
    "completed", "applied", "auto_approved", "failed", "postmortem", "noop", "cancelled",
})
_SPOKEN_OUTCOMES = _ENDING_OUTCOMES | {"notify_apply", "escalated"}


def _split_names(raw: object) -> List[str]:
    """The path-shaped tokens of a ``diff_summary`` -- a bare path, a list, or
    change_engine's ``Applied change to <worktree path>`` (an applied op's
    worktree is gone; its repo-relative tail is the file)."""
    out = []
    for token in str(raw or "").replace(",", " ").split():
        if "/" not in token and "." not in token.strip("."):
            continue
        head, sep, tail = token.partition("/.worktrees/")
        out.append(tail.split("/", 1)[1] if sep and "/" in tail else token)
    return out


# ---------------------------------------------------------------------------
# ClaudeStyleTransport — terse per-op rendering
# ---------------------------------------------------------------------------


def _weak_phase_observer(transport: "ClaudeStyleTransport") -> Callable[[str, str], None]:
    """A phase observer that does not keep its transport alive. The observer
    list is process-global; a transport that is gone unregisters itself on
    the next transition instead of being pinned forever."""
    import weakref
    ref = weakref.ref(transport)

    def _observe(op_id: str, phase_name: str) -> None:
        t = ref()
        if t is None:
            try:
                from backend.core.ouroboros.governance.op_context import (
                    unregister_phase_transition_observer,
                )
                unregister_phase_transition_observer(_observe)
            except Exception:  # noqa: BLE001
                pass
            return
        t._pipeline_phase(op_id, phase_name)

    return _observe


def _live_tool_keys_max() -> int:
    """``JARVIS_CLAUDE_STYLE_LIVE_TOOLS_MAX``: tool starts held awaiting
    their completion (default 256). A start whose completion never comes
    must not be held forever."""
    try:
        return max(8, int(os.environ.get("JARVIS_CLAUDE_STYLE_LIVE_TOOLS_MAX", "") or 256))
    except ValueError:
        return 256


class ClaudeStyleTransport:
    """Drop-in alternative to :class:`SerpentTransport`. Renders
    CommProtocol messages in Claude Code's idiom: one line per op
    transition, bullet markers from a closed taxonomy, restrained
    palette via the existing theme.

    Wire into ``CommProtocol._transports`` exactly like
    SerpentTransport. Both transports cannot be active simultaneously
    on the same console — the harness picks one based on
    ``JARVIS_RENDER_MODE``.
    """

    def __init__(self, console: Any) -> None:
        """``console`` is a Rich Console (or duck-typed equivalent
        with a ``print`` method). The transport prints directly to
        it; never calls SerpentFlow methods. Bottom-toolbar/REPL
        state remains owned by SerpentFlow regardless of transport
        choice."""
        self._console = console
        self._op_state: Dict[str, _OpState] = {}
        self._boot_recovery_count: int = 0
        self._boot_recovery_flushed: bool = False
        # THE COCKPIT MIRROR — same name and contract as
        # ``SerpentFlow.markup_mirror``, so the harness wires both with one
        # idiom (``transport.markup_mirror = bridge.publish_markup``).
        #
        # Why it exists, measured 2026-09-06: this transport is the DEFAULT
        # (``JARVIS_RENDER_MODE=CLAUDE``) and every line it rendered went to
        # ``self._console`` alone. On a headless daemon that console is the
        # log file. An attached cockpit therefore showed a live prompt, a
        # live status line and an EMPTY transcript while the organism ran
        # forty-seven generations — the operator was watching a process
        # that had no channel to them. SerpentFlow had a mirror; the
        # transport that replaced it as default did not.
        #
        # ``None`` until wired. Every rendered line passes through
        # ``_safe_print``, so that one seam is where the mirror fires.
        self.markup_mirror: Optional[Callable[[str], None]] = None
        # THE COCKPIT TELEMETRY MIRROR — a DIRECT ``bridge.publish_telemetry``
        # reference, wired at the same attach-arming seam as ``markup_mirror``.
        # The in-flight token stream rides the telemetry lane; it must NOT go
        # through the module-global ``publish_telemetry_global``, whose
        # ``_ACTIVE_BRIDGE`` is cleared on some mount paths while the live
        # bridge keeps its clients (measured 2026-09-06: 4641 stream frames
        # saw cockpits=0 through the global while a cockpit was attached and
        # receiving heartbeats over the very same bridge). ``None`` until
        # wired; then it is the sink the stream publishes through.
        self.telemetry_mirror: Optional[Callable[[dict], None]] = None
        # CC2.1 — running counters for TASK_LIST composer field
        self._done_count: int = 0
        self._failed_count: int = 0
        # Narration. Intent requests run as tasks off the render path (a
        # transport must never await a model); the set keeps them
        # referenced until done. Preamble keys dedupe a parallel tool batch
        # to one 🗣 line per (op, round), exactly as SerpentFlow does.
        self._narration_tasks: Set[Any] = set()
        self._preamble_keys: "OrderedDict[tuple, None]" = OrderedDict()
        # Token streams in flight, by op. Fed by the render conductor's
        # PHASE_BEGIN / REASONING_TOKEN / PHASE_END triplet; carried to
        # cockpits as `stream_inflight` frames through the ONE producer in
        # stream_renderer, coalesced to `stream_flush_ms()`.
        self._streams: Dict[str, _StreamState] = {}
        # An op's file changes: each file renders once, a file whose diff
        # never arrived gets its header at completion. The SAME rule
        # SerpentTransport uses (battle_test/file_updates.py).
        from backend.core.ouroboros.battle_test.file_updates import FileUpdates
        self._file_updates = FileUpdates()
        # THE BLOCK SINK (ui/block_protocol). Wired by the harness to
        # ``bridge.publish_block`` beside ``markup_mirror``. A tool call is one
        # block: LIVE from its start (it re-renders in place on the cockpit),
        # FINAL at its completion. ``None`` until wired: then completed blocks
        # travel as plain mirrored lines, as before.
        self.block_sink: Optional[Callable[[Any], None]] = None
        from backend.core.ouroboros.ui.block_protocol import BlockClock
        self._block_clock = BlockClock()
        self._live_tools: "OrderedDict[tuple, List[Any]]" = OrderedDict()
        # Every in-flight op as ONE live pipeline block (ui/pipeline_view):
        # stages from the state machine's own transitions, the agents working
        # in it, the gate's verdict. Freezes empty when the op ends; the
        # closure line printed by DECISION/POSTMORTEM stays the record.
        import threading as _threading
        self._pipelines: Dict[str, List[Any]] = {}   # op_id -> [state, block]
        self._pipelines_lock = _threading.Lock()
        # Several ops at once (ui/op_focus): the op in focus renders flat and
        # talks; every other op is ONE live task block (its pipeline block's
        # task form) until it ends, then one summary line. `/follow` steers it.
        from backend.core.ouroboros.ui import op_focus as _op_focus
        from backend.core.ouroboros.ui.op_voice import Repeats
        self._focus = _op_focus.OpFocus()
        _op_focus.set_active(self._focus)
        # A hold already announced for the same reason on the same files is
        # not news (ui/op_voice.Repeats); the last thing said, so a run of
        # holds for one reason states the reason once.
        self._said = Repeats()
        self._last_said: Any = None
        # The loop messages arrive on (first `send`): where a transition seen
        # on another thread arms its backstop.
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        # The pipeline's stage and tier tables are derived once (cached) from
        # the state machine and RiskTier; derive them here, at construction,
        # not inside the first op's first render.
        _pv.stages()
        _pv.tiers()
        self._phase_observer = _weak_phase_observer(self)
        try:
            from backend.core.ouroboros.governance.op_context import (
                register_phase_transition_observer,
            )
            register_phase_transition_observer(self._phase_observer)
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] phase observer unavailable",
                         exc_info=True)
        self._subscribe_narrative()

    # -- composer feed (CC2.1) --------------------------------------

    def _feed_composer(self) -> None:
        """Push current state into the StatusLineComposer (D5).
        Sets ACTIVE_OP + TASK_LIST fields. NEVER raises — composer
        unavailable is a no-op."""
        try:
            from backend.core.ouroboros.governance.status_line_composer import (  # noqa: E501
                StatusField,
                update_field,
            )
        except Exception:  # noqa: BLE001 — defensive
            return
        try:
            # ACTIVE_OP = most recent INTENT (newest started)
            active_label = ""
            if self._op_state:
                latest = max(
                    self._op_state.values(),
                    key=lambda s: s.started_monotonic,
                )
                active_label = f"{latest.sensor}({latest.short_id})"
            update_field(StatusField.ACTIVE_OP, active_label)
            # TASK_LIST = compact counts
            update_field(StatusField.TASK_LIST, {
                "active": len(self._op_state),
                "queued": 0,  # populated by TaskListObserver (CC2.3)
                "done": self._done_count + self._failed_count,
            })
        except Exception:  # noqa: BLE001 — defensive
            pass

    # -- transport contract -----------------------------------------

    async def send(self, msg: Any) -> None:
        """Handle one :class:`CommMessage`. NEVER raises — defensive
        everywhere; misbehaving messages don't crash the comm pipeline.
        """
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        try:
            payload = getattr(msg, "payload", {}) or {}
            op_id = getattr(msg, "op_id", "") or ""
            msg_type = ""
            mt = getattr(msg, "msg_type", None)
            if mt is not None:
                msg_type = (
                    mt.value if hasattr(mt, "value") else str(mt)
                )
            if msg_type == "INTENT":
                self._handle_intent(op_id, payload)
            elif msg_type == "HEARTBEAT":
                # Not pre-gated here. Two kinds of message share this type
                # -- phase ticks and tool calls -- and they have different
                # gates. Deciding on `show_heartbeats()` at the dispatch
                # silenced tool activity along with the ticks; the handler
                # reads the payload and applies the gate that fits it.
                self._handle_heartbeat(op_id, payload)
            elif msg_type == "DECISION":
                self._handle_decision(op_id, payload)
            elif msg_type == "POSTMORTEM":
                self._handle_postmortem(op_id, payload)
            # Unknown msg_types silently dropped — comm protocol
            # may add new types and this transport degrades cleanly.
        except Exception:  # noqa: BLE001 — defensive
            logger.debug(
                "[claude_style_transport] send raised for msg_type=%s",
                getattr(getattr(msg, "msg_type", None), "value", "?"),
                exc_info=True,
            )

    # -- handlers ----------------------------------------------------

    def _handle_intent(
        self, op_id: str, payload: Dict[str, Any],
    ) -> None:
        """INTENT message — op begins. Render one line:
        ``· <Sensor>(<short_id>) <summary>``"""
        # Boot-recovery suppression (mirrors SerpentTransport).
        reason_code = str(payload.get("reason_code", "") or "")
        risk_tier = str(payload.get("risk_tier", "") or "")
        sep = _theme.mark("dot")
        if reason_code.startswith("boot_recovery_"):
            self._boot_recovery_count += 1
            if self._boot_recovery_count == 1:
                self._safe_print(
                    f"[dim]{_theme.mark('detail')} boot recovery {sep} "
                    f"reconciling stale ledger entries{_theme.mark('ellipsis')}[/dim]"
                )
            return
        if risk_tier == "routing":
            return  # internal routing decision, not an op start
        if op_id in self._op_state:
            # The pipeline restates an op's INTENT when its change reaches the
            # apply stage. Treating that as a new op drew the header twice and
            # reset the op's clock, so a two-minute landing read 0.0s.
            return

        # Flush boot recovery summary on first real INTENT
        if self._boot_recovery_count > 0 and not self._boot_recovery_flushed:
            self._boot_recovery_flushed = True
            self._safe_print(
                f"[dim]{_theme.mark('detail')} boot recovery {sep} "
                f"{self._boot_recovery_count} stale entries reconciled[/dim]"
            )
            self._safe_print("")

        sensor = self._infer_sensor(payload)
        summary = self._summarize(payload)
        state = _OpState(
            op_id=op_id,
            short_id=_short_id(op_id),
            sensor=sensor,
            summary=summary,
            risk_tier=str(payload.get("risk_tier", "") or "").upper(),
            target_files=tuple(payload.get("target_files", []) or []),
            goal=str(payload.get("goal", "") or "").strip(),
        )
        # What O+V says it is doing, from the goal it was given and the kind
        # of signal that raised it (ui/op_voice). The sensor and the tier stay
        # on the op's live pipeline block; the transcript is the voice.
        ctx = self._ctx_of(op_id)
        state.opening = _voice.opening(
            state.goal or summary,
            source=str(getattr(ctx, "signal_source", "") or ""),
            targets=state.target_files,
        )
        self._op_state[op_id] = state
        self._focus.open(op_id)
        state.ref = self._buffer_start(op_id)

        def _named(p: Any) -> bool:
            # A block title is one line: the opening at the line budget.
            p.sensor, p.summary = state.sensor, state.summary
            p.opening = _clip_words(state.opening, line_chars())
            # INTENT is sent from inside CLASSIFY: it is that stage's own
            # announcement, and the tier it settled on.
            p.classified(state.risk_tier, str(payload.get("risk_reason", "") or ""))
            return True
        self._pipeline_update(op_id, _named)
        # CC2.1 — feed composer with current ACTIVE_OP + TASK_LIST
        self._feed_composer()
        self._op_line(op_id, self._spoken(OpStatusGlyph.ACTIVE,
                                          state.opening or state.summary or state.sensor))
        self._narrate_intent(state)

    def _handle_heartbeat(
        self, op_id: str, payload: Dict[str, Any],
    ) -> None:
        """HEARTBEAT — a phase tick, or a TOOL CALL riding the same type.

        Two different things arrive here and they were treated as one.
        ``ToolNarrationChannel`` emits every Venom tool call as a HEARTBEAT
        whose payload carries ``tool_name`` / ``tool_args_summary`` /
        ``result_preview``. This handler read only ``phase`` and printed
        ``└ generate`` — the tool name, its arguments and its result were
        discarded, and only when ``show_heartbeats()`` was on, which it is
        not by default. So the one channel that carries what the organism
        is DOING rendered nothing, on the default transport, to anyone.

        Now: a payload with ``tool_name`` renders a CC-style tool block
        through ``tool_render_view.compose_if_enabled`` — the SAME composer
        ``SerpentFlow.op_tool_call`` uses, so both transports draw one
        idiom — under the channel's own master gate
        (``cockpit_attach.tool_activity_enabled``, default ON), which is
        about tool activity and not about phase ticks. A plain phase tick
        keeps its old behaviour and its old gate.

        Only the COMPLETION renders as a tool block. The start event drives
        a spinner in SerpentFlow; a line stream has no spinner, and printing
        both would show every tool twice. But the start event is ALSO where
        the model's one-sentence WHY (``preamble``) travels — the narration
        the operator asked for — so the start narrates and the completion
        draws.
        """
        tool_name = str(payload.get("tool_name", "") or "").strip()
        if tool_name:
            if payload.get("tool_starting"):
                self._narrate_preamble(op_id, tool_name, payload)
                self._tool_started(op_id, tool_name, payload)
                return
            self._render_tool_call(op_id, tool_name, payload)
            return
        phase = str(payload.get("phase", "") or "")
        if payload.get("risk_steps") is not None and payload.get("risk_tier"):
            # GATE settled the tier: the ladder moves, and says why.
            self._pipeline_update(op_id, lambda p: p.settle(
                str(payload["risk_tier"]), payload.get("risk_steps") or ()))
        if payload.get("awaiting"):
            # The op is parked on someone: the stage says on whom, and until
            # when (wall clock -- the cockpit's reader has no other).
            word = f"waiting for {_humanise(payload['awaiting'])}"
            deadline = payload.get("deadline_epoch")
            if isinstance(deadline, (int, float)) and deadline > 0:
                word += f" until {time.strftime('%H:%M', time.localtime(deadline))}"
            self._pipeline_update(op_id, lambda p: p.wait(word))
        # An op's PRODUCT. This transport is the default renderer and it
        # ignored the APPLY diff, so on the production cockpit a landing was
        # `✓ … · 0.0s` and no code at all.
        if phase.upper() == "APPLY" and payload.get("target_file"):
            self._render_file_update(
                op_id, str(payload["target_file"]),
                str(payload.get("diff_text", "") or ""))
            return
        if phase in ("notify_apply_diff", "safe_auto_diff_preview"):
            from backend.core.ouroboros.battle_test.file_updates import (
                split_unified_diff,
            )
            for path, section in split_unified_diff(
                    str(payload.get("diff_preview", "") or "")):
                self._render_file_update(op_id, path, section)
            return
        if not show_heartbeats():
            return
        phase = phase.lower()
        if not phase or op_id not in self._op_state:
            return
        self._safe_print(f"  [dim]└ {phase}[/dim]")

    def _render_tool_call(
        self, op_id: str, tool_name: str, payload: Dict[str, Any],
    ) -> None:
        """One completed tool call, in the tool-activity idiom. NEVER raises.

        Composition is delegated so this transport owns no second opinion
        about how a tool block looks; when the registry composer is off, a
        minimal header in this transport's own palette is emitted rather
        than nothing, because an empty transcript is the defect.
        """
        try:
            from backend.core.ouroboros.battle_test.cockpit_attach import (
                tool_activity_enabled,
            )
            if not tool_activity_enabled():
                return
        except Exception:  # noqa: BLE001 — gate unavailable → channel on
            pass
        args = str(payload.get("tool_args_summary", "") or "")
        result = str(payload.get("result_preview", "") or "")
        status = str(payload.get("status", "") or "success")
        try:
            duration_ms = float(payload.get("duration_ms", 0.0) or 0.0)
        except (TypeError, ValueError):
            duration_ms = 0.0
        composed = None
        try:
            from backend.core.ouroboros.battle_test.tool_render_view import (
                compose_if_enabled, store_for_view,
            )
            composed = compose_if_enabled(
                tool_name, args, result,
                status=status,
                duration_ms=duration_ms if tool_timing() else 0.0,
                op_id=op_id,
                round_index=int(payload.get("round_index", 0) or 0),
                palette=_SEM, store=store_for_view(),
            )
        except Exception:  # noqa: BLE001 — composer fault → minimal line
            composed = None
        # The composer's lines as they are: its header is the ACTION opener at
        # column 0 and its result the deck's `  ⎿` -- Claude Code's block. A
        # two-column prefix here made every tool a child of the line above.
        if composed is not None:
            self._tool_finished(op_id, tool_name, payload, [
                line for line in (
                    composed.header_markup, composed.summary_markup,
                    *composed.body_lines_markup, composed.expansion_hint,
                ) if line
            ])
            return
        failed = status not in ("success", "ok")
        lines = [_deck.action(tool_name, _clip_words(args, line_chars()),
                              tone=_deck.FAILED_TONE if failed else None)]
        if failed or result:
            lines.append(_deck.detail(
                _clip_words(result or status, line_chars() * 2),
                tone="crit" if failed else "muted"))
        self._tool_finished(op_id, tool_name, payload, lines)

    def _handle_decision(
        self, op_id: str, payload: Dict[str, Any],
    ) -> None:
        """DECISION — the op's outcome, said by O+V in the first person.

        ``Done. tests/x.py is verified and committed as 1a2b3c4 (41s).`` --
        composed from the decision's own fields (ui/op_voice), never from a
        guess. Two outcomes do not end the op: ``notify_apply`` (it lands
        with a notice) and an ``escalated`` that is waiting for the operator
        (no ``terminal_state``). Those speak and keep the op open, so the
        landing or the refusal that follows still has its op to close. An
        ``escalated`` the ledger stamped terminal (``blocked``) is a hold
        that ends the op."""
        outcome = str(payload.get("outcome", "") or "").lower()
        if payload.get("route"):
            # ROUTE's lane choice rides DECISION with the route as outcome; it
            # is a stage's decision, not the op's, and joins that stage's cell.
            self._pipeline_update(op_id, lambda p: p.decide(_humanise(payload["route"])))
        from backend.core.ouroboros.governance.landed_metrics import (
            COMMIT_KEY, WRITTEN_OUTCOME, decision_landed,
        )
        if outcome in ("notify_apply", "escalated", WRITTEN_OUTCOME):
            # The gate spoke, or the change is written and VERIFY is next: the
            # op continues, and the word joins its block. `written` is never
            # an outcome -- the op stays open.
            def _verdict(p: Any) -> bool:
                p.verdict = (f"{_humanise(outcome)} {_theme.mark('dot')} verifying"
                             if outcome == WRITTEN_OUTCOME else _humanise(outcome))
                return True
            self._pipeline_update(op_id, _verdict)
        ends = outcome in _ENDING_OUTCOMES or (
            outcome == "escalated" and bool(payload.get("terminal_state")))
        if outcome not in _SPOKEN_OUTCOMES:
            return          # incomplete (a route, `written`): the next message resolves it
        state = self._op_state.get(op_id)
        if state is None:
            state = self._state_for_unannounced(op_id, payload)
            if state is None:
                # Decision without prior INTENT and without a terminal
                # stamp — boot-time orphan reconciliation. Suppress.
                if ends:
                    self._end_op(op_id)
                return
        elapsed = self._resolve_elapsed(state, payload)
        code = str(payload.get("reason_code", "") or "")
        # The model's own words about the outcome (a no-op's reason, a
        # gate's explanation) ride `reason`; the code is the label.
        words = str(payload.get("reason", "") or "")
        budget = max(20, line_chars() // 2)

        if outcome in ("completed", "applied", "auto_approved"):
            for _f in self._file_updates.unresolved(op_id):
                self._op_line(op_id, _deck.action("Update", _f))
            # What changed is what this op's updates showed: change_engine's
            # DECISION carries no file list, and `diff_summary` names them.
            files = sorted(self._file_updates.changed(op_id)) or list(
                payload.get("files_changed") or payload.get("affected_files")
                or state.target_files or _split_names(payload.get("diff_summary")))
            self._file_updates.close(op_id)
            landed = decision_landed(payload)
            what = _voice.name_files(files, budget)
            commit = str(payload.get(COMMIT_KEY, "") or "")
            name = ("done_landed" if landed and commit
                    else "done_verified_uncommitted" if outcome == "applied" and not landed
                    else "done")
            self._close_op(op_id, state, OpStatusGlyph.DONE,
                           _voice.say(name, what=what, commit=commit, elapsed=elapsed),
                           words=words)
            self._done_count += 1
            self._feed_composer()
            return

        what = _voice.name_files(state.target_files, budget)
        if outcome in ("failed", "postmortem"):
            self._close_op(op_id, state, OpStatusGlyph.FAILED,
                           _voice.say("failed", what=what, elapsed=elapsed,
                                      reason=_voice.reason(code) or _voice.unspecified()),
                           words=words, news=True)
            self._failed_count += 1
            self._feed_composer()
            return

        if outcome == "noop":
            # Prefer the model's sentence beneath; the code's words are the
            # clause, and a bare "noop" code says nothing.
            self._close_op(op_id, state, OpStatusGlyph.NOOP,
                           _voice.say("noop", what=what, elapsed=elapsed,
                                      because=_voice.because(_voice.reason(code))),
                           words=words)
            return

        if outcome == "cancelled":
            self._close_op(op_id, state, OpStatusGlyph.CANCELLED,
                           _voice.say("cancelled", what=what, elapsed=elapsed,
                                      because=_voice.because(_voice.reason(code))),
                           words=words)
            return

        files = list(payload.get("target_files", []) or []) or list(state.target_files)
        what = _voice.name_files(files, budget)
        if outcome == "notify_apply":
            sentence = _voice.say("notify_apply", what=what,
                                  reason=_voice.reason(code) or _voice.unspecified())
            self._news(op_id, state, OpStatusGlyph.RUNNING, sentence, words="")
            return

        # escalated: blocked outright (terminal), or waiting at the gate.
        if not self._said.first(("blocked" if ends else "held", code, tuple(sorted(str(f) for f in files)))):
            # The same hold on the same files is not news; the op's record
            # (`/expand`) and the ledger still have it.
            logger.debug("[claude_style_transport] repeat hold %s %s", op_id, code)
            if ends:
                self._end_op(op_id, record=f"blocked: {code}")
            return
        # Two different things share `escalated`, and they must not sound
        # alike. An op the ledger stamped terminal was BLOCKED: the risk
        # engine forbids it outright and nothing waits for an answer -- it is
        # a refusal, the operator's to make by hand if it should happen. An
        # op without the stamp is waiting at the gate for their OK, and the
        # gate asks them itself. (Both once read "... needs your sign-off.
        # /review shows it.", which was true of neither.)
        #
        # A run of either for one reason states the reason once, then lists
        # the rest the way a person would.
        said = "blocked" if ends else "held"
        again = self._last_said == (said, code)
        sentence = (_voice.say(f"{said}_again", what=what) if again else
                    _voice.say(said, what=what,
                               reason=_voice.reason(code) or _voice.unspecified()))
        if ends:
            self._close_op(op_id, state, OpStatusGlyph.RUNNING, sentence,
                           words=words, news=True)
        else:
            self._news(op_id, state, OpStatusGlyph.RUNNING, sentence, words=words)
        self._last_said = (said, code)

    def _handle_postmortem(
        self, op_id: str, payload: Dict[str, Any],
    ) -> None:
        """POSTMORTEM: every op's closure, not only a failed one.

        Judged by ``CommProtocol.postmortem_is_failure`` (the failing phase
        is the contract). A landing's POSTMORTEM (``root_cause="none"``)
        once rendered as a failure line, so every success on the production
        cockpit ended in one. A closure that is not a failure closes the op
        as a no-op if no DECISION already did, and is otherwise silent."""
        from backend.core.ouroboros.governance.comm_protocol import CommProtocol
        self._file_updates.close(op_id)
        state = self._op_state.get(op_id)
        budget = max(20, line_chars() // 2)
        cause = str(payload.get("root_cause") or "")
        if not CommProtocol.postmortem_is_failure(payload):
            if state is None:
                self._end_op(op_id)
                return
            self._close_op(op_id, state, OpStatusGlyph.NOOP, _voice.say(
                "noop", what=_voice.name_files(state.target_files, budget),
                elapsed=self._resolve_elapsed(state, payload),
                because=_voice.because("" if cause == "none" else _voice.reason(cause))))
            return
        if state is None:
            state = _OpState(op_id=op_id, short_id=_short_id(op_id),
                             sensor="Operation", summary="", started_monotonic=0.0)
        self._close_op(op_id, state, OpStatusGlyph.FAILED, _voice.say(
            "postmortem", what=_voice.name_files(state.target_files, budget),
            reason=_voice.reason(cause) or _voice.unspecified()), news=True)

    # -- how an op speaks, and ends --------------------------------------

    def _spoken(self, glyph: OpStatusGlyph, sentence: str) -> str:
        """``● <sentence>`` -- every line O+V says, one shape: the action mark
        at column 0 in the status's colour, then its words."""
        return f"[{_SEM[glyph.role]}]{glyph.glyph}[/] {_escape(sentence)}"

    def _op_line(self, op_id: str, text: str) -> None:
        """A line that belongs to an op: kept in its ``o-N`` record, and shown
        when the op is in focus. An op out of focus is drawn by its task block
        (``_pipeline_update``), not line by line."""
        self._buffer_line(op_id, text)
        if self._focus.in_focus(op_id):
            self._safe_print(text)

    def _news(self, op_id: str, state: "_OpState", glyph: OpStatusGlyph,
              sentence: str, *, words: str = "") -> None:
        """Something the operator must hear whether or not the op is in focus
        -- the gate held it, or it lands with a notice. An op out of focus
        names its record, so its steps are one ``/expand`` away."""
        if not sentence:
            return
        line = self._spoken(glyph, sentence)
        self._buffer_line(op_id, line)
        self._safe_print(line)
        self._print_detail(words)
        if not self._focus.in_focus(op_id):
            with self._pipelines_lock:
                held = self._pipelines.get(op_id)
            tail = self._record_tail(held[0].steps if held else 0, state.ref)
            if tail:
                self._safe_print(_deck.detail(f" {_theme.mark('dot')} ".join(tail), tone="faint"))

    def _close_op(self, op_id: str, state: "_OpState", glyph: OpStatusGlyph,
                  sentence: str, *, words: str = "", news: bool = False) -> None:
        """The op ends, and O+V says how.

        In focus, the sentence is the op's last block. Out of focus, its
        task block freezes as the op's summary -- what it set out to do and
        how it ended -- unless the ending is NEWS (it failed, it was held),
        which is said in full where the operator is looking."""
        said_here = news or self._focus.in_focus(op_id)
        if sentence and said_here:
            self._news(op_id, state, glyph, sentence, words=words)
        elif sentence:
            self._buffer_line(op_id, self._spoken(glyph, sentence))
        self._end_op(op_id, record=sentence, summary="" if said_here else sentence)

    def _end_op(self, op_id: str, *, record: str = "", summary: str = "") -> None:
        """Forget the op everywhere: its state, its focus, its record (sealed
        under ``record``), its pipeline block -- frozen empty, or as the
        two-line summary of an op that ran out of focus. When the op in focus
        ends, focus moves on and the other blocks are redrawn to show it."""
        state = self._op_state.pop(op_id, None)
        was_focus = self._focus.current() == op_id
        self._buffer_commit(op_id, record)
        self._pipeline_close(op_id, summary=summary,
                             ref=getattr(state, "ref", "") or "",
                             opening=_clip_words(getattr(state, "opening", "") or "",
                                                 line_chars()))
        self._focus.close(op_id)
        if was_focus:
            self._redraw_pipelines()

    # -- the op's record (``/expand o-N``) ---------------------------------

    @staticmethod
    def _buffer():
        try:
            from backend.core.ouroboros.battle_test.op_block_buffer import (
                collapse_enabled, get_default_buffer,
            )
            return get_default_buffer() if collapse_enabled() else None
        except Exception:  # noqa: BLE001
            return None

    def _buffer_start(self, op_id: str) -> str:
        buf = self._buffer()
        block = buf.start_op(op_id) if buf is not None else None
        return str(getattr(block, "ref", "") or "")

    def _buffer_line(self, op_id: str, text: str) -> None:
        buf = self._buffer()
        if buf is not None and op_id and text:
            buf.append(op_id, text)

    def _buffer_commit(self, op_id: str, summary: str) -> None:
        buf = self._buffer()
        if buf is not None and op_id:
            buf.commit(op_id, summary)

    # -- helpers -----------------------------------------------------

    def _infer_sensor(self, payload: Dict[str, Any]) -> str:
        """Sensor classification — uses outcome_source first, falls
        back to keyword detection in the goal."""
        sensor = str(payload.get("outcome_source", "") or "")
        if sensor:
            return sensor
        sensor = str(payload.get("sensor", "") or "")
        if sensor:
            return sensor
        goal = str(payload.get("goal", "") or "").lower()
        if "test" in goal:
            return "TestFailure"
        if "todo" in goal:
            return "TODO"
        if "github" in goal or "issue" in goal:
            return "GitHubIssue"
        if "explor" in goal:
            return "Exploration"
        if "doc" in goal:
            return "Documentation"
        if "gap" in goal:
            return "CapabilityGap"
        return "Operation"

    def _summarize(self, payload: Dict[str, Any]) -> str:
        """One line of the op's goal, cut at a word to the line budget."""
        return _clip_words(payload.get("goal", ""), line_chars())

    @staticmethod
    def _ctx_of(op_id: str) -> Any:
        """The op's OperationContext, from the in-flight registry, or None."""
        try:
            from backend.core.ouroboros.governance.in_flight_registry import (
                get_default_registry,
            )
            entry = get_default_registry().lookup(op_id)
            return getattr(entry, "ctx_ref", None) if entry is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _context_named(self, op_id: str) -> Tuple[str, str]:
        """``(sensor, summary)`` for an op that has not announced itself, from
        the context the in-flight registry holds for it -- built into the
        INTENT payload shape so the SAME naming rules apply. Falls back to the
        op's first target, then its short id: never an empty title.
        NEVER raises."""
        ctx = self._ctx_of(op_id)
        targets =tuple(getattr(ctx, "target_files", ()) or ()) if ctx is not None else ()
        payload = {
            "outcome_source": _humanise(str(getattr(ctx, "signal_source", "") or "")).title()
            .replace(" ", "") if ctx is not None else "",
            "goal": str(getattr(ctx, "description", "") or "") if ctx is not None else "",
        }
        summary = self._summarize(payload) or (
            _short_path(targets[0], line_chars() // 2) if targets else _short_id(op_id))
        return self._infer_sensor(payload), summary

    def _state_for_unannounced(
        self, op_id: str, payload: Dict[str, Any],
    ) -> Optional[_OpState]:
        """An op the gate held BEFORE it ever announced itself.

        Measured 2026-09-06 (bt-2026-09-06-074921): sixteen ops reached
        the ledger as ``blocked`` — ``touches_kernel`` on
        ``unified_supervisor.py``, ``self_modification_unsanctioned_source``
        — with no INTENT ever emitted, so the terminal DECISION arrived
        here with no state and was dropped as a boot orphan. An op held
        for a human that the human never sees is the one line this
        transport must not lose. The ledger's terminal emit stamps
        ``terminal_state``; that stamp, and not a boot-recovery reason,
        is what tells a held op from a reconciled ghost."""
        if not payload.get("terminal_state"):
            return None
        if str(payload.get("reason_code", "") or "").startswith("boot_recovery_"):
            return None
        files = tuple(payload.get("target_files", []) or [])
        summary = (
            _short_path(files[0], max(20, line_chars() // 2)) if files else ""
        )
        return _OpState(
            op_id=op_id, short_id=_short_id(op_id),
            sensor=self._infer_sensor(payload), summary=str(summary),
            started_monotonic=0.0, target_files=files,
        )

    # -- the line shape --------------------------------------------------

    def _resolve_elapsed(self, state: "_OpState", payload: Dict[str, Any]) -> str:
        """The op's elapsed, as its closing sentence says it.

        Prefers the orchestrator's authoritative lifecycle duration -- the
        op's ``created_at`` (stamped at CLASSIFY, carried immutably through
        every advance) to its terminal seam, delivered on the terminal
        DECISION as ``duration_s``. The transport's own ``started_monotonic``
        clock only measures from when THIS cockpit client first observed the
        op, so an op it meets only at its terminal state -- a gate held it
        before it ever announced, or the client attached mid-flight -- has no
        local start and would read ``0.0s``. Falls back to the local clock
        when the wire carries no duration (an emitter that predates the
        field, or a non-orchestrator DECISION). NEVER raises."""
        try:
            _auth = float(payload.get("duration_s", 0.0) or 0.0)
        except (TypeError, ValueError):
            _auth = 0.0
        if _auth > 0.0:
            return _format_duration(_auth)
        return _format_elapsed(getattr(state, "started_monotonic", 0.0))

    def _print_detail(self, text: object) -> None:
        """The model's own words beneath one of O+V's sentences: the deck's
        ``  ⎿`` continuation (the closing sentence is the block they belong
        to), wrapped to the line budget and bounded in height. The ✻ recap
        that once sat here too is gone: the sentence carries the elapsed."""
        prose = " ".join(str(text or "").split())
        if not prose:
            return
        width = max(16, line_chars() - _deck.body_column())
        lines = textwrap.wrap(prose, width=width)
        cap = detail_lines()
        if len(lines) > cap:
            lines = lines[:cap]
            lines[-1] = lines[-1].rstrip(" ,;:.") + _theme.mark("ellipsis")
        for i, line in enumerate(lines):
            self._safe_print(_deck.detail(line) if i == 0
                             else " " * _deck.body_column() + _escape(line))

    # -- narration ---------------------------------------------------------

    def _narrate_intent(self, state: _OpState) -> None:
        """Ask the model, off the render path, WHY this op — the 💭 line.
        The same producer SerpentFlow calls from ``op_started``; the frame
        it records comes back through the channel's commit signal and is
        rendered by :meth:`_on_narrative_commit`. Never awaited here: a
        transport that awaits a model stalls every other line behind it.

        Only for the op in focus: an op out of focus speaks through its task
        block, so a model call for its 💭 line would buy a line nobody sees."""
        if not self._focus.in_focus(state.op_id):
            return
        try:
            from backend.core.ouroboros.governance.intent_prompter import (
                IntentRequest,
                is_master_flag_enabled,
                request_intent_and_emit,
            )
            if not is_master_flag_enabled():
                return
            loop = asyncio.get_running_loop()
        except Exception:  # noqa: BLE001 — no voice is not a broken render
            return
        req = IntentRequest(
            op_id=state.op_id,
            goal=state.goal or state.summary,
            risk_tier=state.risk_tier,
            target_files=tuple(state.target_files[:5]),
        )
        try:
            # Supervised (async_safety.create_safe_task): a narration that
            # fails -- or is stopped for the user -- is no voice, never a
            # "Task exception was never retrieved" (2026-12-03: it surfaced
            # as a PANIC).
            from backend.core.async_safety import create_safe_task
            task = create_safe_task(
                request_intent_and_emit(req, phase="OP_STARTED"),
                name="narrative-intent",
            )
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] intent task refused",
                         exc_info=True)
            return
        self._narration_tasks.add(task)
        task.add_done_callback(self._narration_tasks.discard)

    def _narrate_preamble(
        self, op_id: str, tool_name: str, payload: Dict[str, Any],
    ) -> None:
        """One 🗣 line per (op, round) saying WHY the tool runs — the model's
        own preamble when it wrote one, the deterministic template when it
        did not (declared synthetic so the reader can tell). Recorded on the
        NarrativeChannel like every other frame; rendering is the commit
        listener's, so the line is subject to the operator's ``/narrate``
        density and reaches every cockpit through the one seam."""
        try:
            round_index = int(payload.get("round_index", 0) or 0)
        except (TypeError, ValueError):
            round_index = 0
        key = (op_id, round_index)
        if key in self._preamble_keys:
            return
        preamble = str(payload.get("preamble", "") or "").strip()
        provider = "model"
        if not preamble:
            try:
                from backend.core.ouroboros.ui.narrative_density import audible
                if not audible("narrative.tool_preamble"):
                    return
                from backend.core.ouroboros.governance.tool_preamble_synthesizer import (  # noqa: E501
                    synthesize_preamble,
                )
                preamble = synthesize_preamble(
                    tool_name, payload.get("tool_args_summary", ""),
                    existing_preamble="", fallback_only=True,
                )
                provider = "synthetic"
            except Exception:  # noqa: BLE001
                return
        if not preamble:
            return
        self._preamble_keys[key] = None
        while len(self._preamble_keys) > _PREAMBLE_MEMORY:
            self._preamble_keys.popitem(last=False)
        try:
            from backend.core.ouroboros.battle_test.narrative_channel import (
                NarrativeKind,
                get_default_channel,
            )
            get_default_channel().emit_complete(
                op_id=op_id, phase=f"generate:{round_index}",
                kind=NarrativeKind.TOOL_PREAMBLE, prose=preamble,
                provider=provider,
            )
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] preamble emit failed",
                         exc_info=True)

    def _subscribe_narrative(self) -> None:
        """Hear every frame that commits to the NarrativeChannel — intent,
        preamble, plan prose, repair prose, postmortem, dream — and render
        it. One subscription is what made the default surface silent: the
        producers wrote frames nobody on this transport was listening for."""
        try:
            from backend.core.ouroboros.battle_test.narrative_channel import (
                get_default_channel,
            )
            get_default_channel().add_commit_listener(self._on_narrative_commit)
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] narrative subscribe failed",
                         exc_info=True)

    def _on_narrative_commit(self, frame: Any) -> None:
        """Render one committed frame through the shared renderer (density
        gate, provenance footing, glyph and tint all live there) into this
        transport's one seam. NEVER raises into the channel."""
        try:
            from backend.core.ouroboros.battle_test.narrative_renderer import (
                render_to_printer,
            )
            op_id = str(getattr(frame, "op_id", "") or "")
            opened = [False]

            def _printer(markup: str, **_kw: Any) -> None:
                # The frame is its op's line (kept in its record, shown when
                # the op is in focus), and its own paragraph: one blank line
                # before it, which the cockpit's block rhythm keeps -- a 🗣
                # line is not a continuation of the tool block above it.
                lines = [ln for ln in str(markup).split("\n") if ln.strip()]
                if not lines:
                    return
                emit = (lambda t: self._op_line(op_id, t)) if op_id else self._safe_print
                if not opened[0]:
                    opened[0] = True
                    emit("")
                for line in lines:
                    emit(line)

            render_to_printer(
                frame, _printer,
                op_active=False, max_chars_per_line=line_chars(),
                # Reflow to the cockpit's real width; the fixed column is the
                # fallback when a width is pinned or none has been declared.
                viewport_width=narration_viewport(),
            )
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] narrative render failed",
                         exc_info=True)

    # -- blocks (ui/block_protocol) ----------------------------------

    def _publish_block(self, block: Any) -> None:
        """One block to the cockpit and, when final, the local console.

        Through the block sink when wired: the bridge sends the block to
        cockpits that render blocks and its final lines to those that do
        not. Without a sink, a final block's lines take the mirrored path
        every line always took, and a live block (which only means anything
        to a block renderer) is not sent. NEVER raises."""
        if block.final and block.lines:
            self._last_said = None          # something else was said in between
        try:
            sink = self.block_sink
            if sink is not None:
                try:
                    sink(block)
                except Exception:  # noqa: BLE001 — a sink fault never costs the line
                    sink = None
            if not block.final:
                return
            for line in block.lines:
                if sink is None:
                    self._safe_print(line)
                else:
                    self._print_local(line)
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] block publish degraded",
                         exc_info=True)

    # -- the op's pipeline block (ui/pipeline_view) --------------------

    def _pipeline_update(self, op_id: str, change: Callable[[Any], bool]) -> None:
        """Apply ``change`` to the op's pipeline state and, when it reports a
        visible change, publish the next revision. The block exists only
        where a block renderer will draw it.

        The block carries both of its forms. ``focus`` says whether the
        transcript follows this op (ui/op_focus); an op it does not follow
        also carries its TASK form (``task``: opening, latest step, count),
        which is how its steps are seen while it runs. NEVER raises."""
        if not op_id or self.block_sink is None:
            return
        try:
            from backend.core.ouroboros.ui.block_protocol import PIPELINE
            with self._pipelines_lock:
                held = self._pipelines.get(op_id)
                if held is None:
                    held = self._pipelines[op_id] = [_pv.PipelineState(op_id=op_id), None]
                    known = self._op_state.get(op_id)
                    if known is not None:
                        held[0].sensor, held[0].summary = known.sensor, known.summary
                        held[0].opening = _clip_words(known.opening, line_chars())
                    else:
                        # No INTENT yet -- and for a checkpoint resume there
                        # will be none (it re-enters past CLASSIFY). Named
                        # from the op's own context instead of a bare
                        # "○ Operation"; a later INTENT still renames it.
                        held[0].sensor, held[0].summary = self._context_named(op_id)
                if not change(held[0]) and held[1] is not None:
                    return
                state = held[0]
                lines = _pv.expanded_lines(state, self._pipeline_agents(op_id))
                focused = self._focus.in_focus(op_id)
                meta = {"collapsed": _pv.collapsed_line(state),
                        "phase": state.phase, "generating": bool(state.provider),
                        "sensor": state.sensor, "provider": state.provider,
                        "risk_tier": state.risk_tier, "focus": focused}
                if not focused:
                    meta["task"] = list(_pv.task_lines(state, more=self._more_steps(state)))
                held[1] = (self._block_clock.open(PIPELINE, op_id=op_id, lines=lines, meta=meta)
                           if held[1] is None else
                           self._block_clock.revise(held[1], lines=lines, meta=meta))
                block = held[1]
            self._publish_block(block)
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] pipeline update degraded", exc_info=True)

    @staticmethod
    def _more_steps(state: Any) -> str:
        """``+N more steps`` beside the step a task block shows: the steps it
        finished, less the one on show when that one is finished too."""
        extra = int(getattr(state, "steps", 0) or 0) - (0 if getattr(state, "tool", "") else 1)
        return _voice.count(extra, "more_steps") if extra > 0 else ""

    def _redraw_pipelines(self) -> None:
        """Focus moved: every open op's block says so on its next frame."""
        with self._pipelines_lock:
            open_ops = list(self._pipelines)
        for op_id in open_ops:
            self._pipeline_update(op_id, lambda _p: True)

    def _pipeline_close(self, op_id: str, *, summary: str = "", ref: str = "",
                        opening: str = "") -> None:
        """The op ended: its block leaves the live area.

        Frozen EMPTY when the transcript followed the op (its closing
        sentence is the record; the block was the view). An op it did NOT
        follow freezes as its summary instead -- Claude Code's finished
        subagent: what it set out to do, how it ended, how much it did, and
        the ``/expand o-N`` that shows the rest. With no block renderer the
        summary is printed as lines. NEVER raises."""
        try:
            from backend.core.ouroboros.ui import pipeline_view as _pv
            from backend.core.ouroboros.ui.block_protocol import FINAL
            with self._pipelines_lock:
                held = self._pipelines.pop(op_id, None)
            lines: Tuple[str, ...] = ()
            if summary:
                pstate = held[0] if held is not None else _pv.PipelineState(op_id=op_id)
                pstate.opening = pstate.opening or opening
                lines = self._summary_lines(pstate, summary, ref)
            if held is not None and held[1] is not None:
                self._publish_block(self._block_clock.revise(held[1], lines=lines, state=FINAL))
            else:
                for line in lines:
                    self._safe_print(line)
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] pipeline close degraded", exc_info=True)

    @staticmethod
    def _summary_lines(pstate: Any, sentence: str, ref: str) -> Tuple[str, ...]:
        """``● <opening>`` / ``  ⎿  <how it ended> · 4 steps · /expand o-3``."""
        head = _pv.task_lines(pstate)[0]
        tail = ClaudeStyleTransport._record_tail(pstate.steps, ref)
        if not tail:
            return (head, _deck.detail(sentence))
        # The tail continues the sentence: "... (38s) · 2 steps · /expand o-1".
        sep = f" {_theme.mark('dot')} "
        line = _deck.detail(sentence[:-1] if sentence.endswith(".") else sentence)
        return (head, line + f"[{_SEM['dim']}]{_escape(sep + sep.join(tail))}[/]")

    @staticmethod
    def _record_tail(steps: int, ref: str) -> List[str]:
        """``4 steps``, ``/expand o-3``: how much an op out of focus did, and
        the way to its steps."""
        return [t for t in (
            _voice.count(steps, "step_summary", "steps") if steps else "",
            f"/expand {ref}" if ref else "",
        ) if t]

    def _pipeline_phase(self, op_id: str, phase_name: str) -> None:
        """The state machine's transition (``op_context.advance``), the ONE
        authoritative phase signal; heartbeat phase strings are free text."""
        stage = _pv.stage_of(phase_name)
        if stage not in {s.name for s in _pv.stages()}:
            # A terminal phase. DECISION/POSTMORTEM end the op and say how; a
            # transition is the backstop for an op that ends without one --
            # an op left open would hold the transcript's focus for good. An
            # op still awaiting its decision gets the grace to receive it.
            if op_id in self._op_state:
                self._expire_later(op_id)
            else:
                self._pipeline_close(op_id)
                self._focus.close(op_id)
            return
        self._pipeline_update(op_id, lambda s: s.enter(phase_name))

    def _expire_later(self, op_id: str) -> None:
        """End ``op_id`` once ``close_grace_s()`` has passed, unless its
        decision arrives first. Armed on the transport's loop from whichever
        thread the transition ran on. NEVER raises."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _arm() -> None:
            loop.call_later(close_grace_s(), self._expire, op_id)
        try:
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                _arm()
            else:
                loop.call_soon_threadsafe(_arm)
        except RuntimeError:          # the loop closed underneath us
            pass

    def _expire(self, op_id: str) -> None:
        if op_id in self._op_state:
            logger.debug("[claude_style_transport] %s ended without a decision", op_id)
            self._end_op(op_id, record="ended without a decision")

    @staticmethod
    def _pipeline_agents(op_id: str) -> List[tuple]:
        """The agents the roster has running under this op: (who, what)."""
        try:
            from backend.core.ouroboros.battle_test.agent_roster import get_agent_roster
            return [(e.kind, e.detail or e.label())
                    for e in get_agent_roster().entries()
                    if e.op_id == op_id and e.running]
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _tool_key(op_id: str, tool_name: str, payload: Dict[str, Any]) -> tuple:
        return (op_id, tool_name, str(payload.get("tool_args_summary", "") or ""),
                int(payload.get("round_index", 0) or 0))

    def _tool_started(self, op_id: str, tool_name: str,
                      payload: Dict[str, Any]) -> None:
        """A tool call began: name it on the live channel (the heartbeat's
        in-flight label), make it the op's latest step, and -- for the op in
        focus -- open its LIVE block. An op out of focus shows the step in
        its task block instead. NEVER raises."""
        try:
            from backend.core.ouroboros.battle_test.serpent_flow import tool_call_label
            from backend.core.ouroboros.battle_test.tool_inflight import get_inflight_tools
            from backend.core.ouroboros.ui.block_protocol import TOOL
            label = tool_call_label(tool_name, str(payload.get("tool_args_summary", "") or ""))
            get_inflight_tools().started(op_id, label)

            def _tool(p: Any) -> bool:
                p.tool = label
                p.round_index = int(payload.get("round_index", 0) or 0) + 1
                p.stepped(label, finished=False)
                return True
            self._pipeline_update(op_id, _tool)
            if self.block_sink is None or not self._focus.in_focus(op_id):
                return
            verb, _, rest = label.partition("(")
            arg = rest[:-1] if rest.endswith(")") else rest
            block = self._block_clock.open(
                TOOL, op_id=op_id,
                lines=(_deck.action(verb, arg, tone=_deck.PENDING_TONE),),
                meta={"tool": tool_name})
            self._live_tools.setdefault(self._tool_key(op_id, tool_name, payload), []).append(block)
            while len(self._live_tools) > _live_tool_keys_max():
                self._live_tools.popitem(last=False)
            self._publish_block(block)
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] tool start degraded", exc_info=True)

    def _tool_finished(self, op_id: str, tool_name: str,
                       payload: Dict[str, Any], lines: List[str]) -> None:
        """A tool call completed: the op's record keeps its lines and its
        task block counts it; for the op in focus its live block becomes its
        final form in place (a completion whose start was never seen opens
        and finishes in one step). NEVER raises."""
        try:
            from backend.core.ouroboros.battle_test.serpent_flow import tool_call_label
            from backend.core.ouroboros.battle_test.tool_inflight import get_inflight_tools
            from backend.core.ouroboros.ui.block_protocol import FINAL, TOOL
            label = tool_call_label(tool_name, str(payload.get("tool_args_summary", "") or ""))
            get_inflight_tools().finished(op_id, label)

            def _done(p: Any) -> bool:
                p.tool = ""
                return p.stepped(label, finished=True)
            self._pipeline_update(op_id, _done)
            for line in lines:
                self._buffer_line(op_id, line)
            key = self._tool_key(op_id, tool_name, payload)
            waiting = self._live_tools.get(key) or []
            live = waiting.pop(0) if waiting else None
            if not waiting:
                self._live_tools.pop(key, None)
            meta = {"tool": tool_name, "status": str(payload.get("status", "") or "success")}
            if live is None and not self._focus.in_focus(op_id):
                return
            block = (self._block_clock.revise(live, lines=tuple(lines), meta=meta, state=FINAL)
                     if live is not None else
                     self._block_clock.open(TOOL, op_id=op_id, lines=tuple(lines),
                                            meta=meta, state=FINAL))
            self._publish_block(block)
        except Exception:  # noqa: BLE001
            for line in lines:
                self._op_line(op_id, line)

    def _render_file_update(self, op_id: str, file_path: str, diff_text: str) -> None:
        """One file's change, once per op, as a final DIFF block -- a step of
        the op, shown flat when it is in focus. NEVER raises."""
        try:
            import os as _os
            from backend.core.ouroboros.battle_test.file_updates import (
                compose_update, git_diff,
            )
            from backend.core.ouroboros.ui.block_protocol import DIFF, FINAL
            if not diff_text and not _os.path.isabs(file_path):
                diff_text = git_diff(file_path, _os.getcwd())
            shown = self._file_updates.claim(op_id, file_path, diff_text)
            if shown is None:
                return
            composed = compose_update(shown, diff_text, op_id=op_id, palette=_SEM)
            lines = [ln for ln in (
                composed.header_markup, composed.summary_markup,
                *composed.body_lines_markup, composed.expansion_hint,
            ) if ln] if composed is not None else [_deck.action("Update", shown)]
            self._pipeline_update(op_id, lambda p: p.stepped(f"Update({shown})", finished=True))
            for line in lines:
                self._buffer_line(op_id, line)
            if not self._focus.in_focus(op_id):
                return
            self._publish_block(self._block_clock.open(
                DIFF, op_id=op_id, lines=tuple(lines),
                meta={"path": shown}, state=FINAL))
        except Exception:  # noqa: BLE001
            logger.debug("[claude_style_transport] file update degraded", exc_info=True)

    def _print_local(self, text: str) -> None:
        """The local console only (the cockpit got the line another way)."""
        try:
            console = self._console
            if console is not None and hasattr(console, "print"):
                from backend.core.ouroboros.ui.block_wrap import block
                console.print(block(text), highlight=False)
                return
        except Exception:  # noqa: BLE001
            pass
        logger.debug("[claude_style_transport] %s", text)

    def _safe_print(self, text: str) -> None:
        """Console.print with defensive try/except. Falls back to
        logger DEBUG if console is missing or print raises.

        ONE seam for both surfaces. The cockpit mirror fires here, before
        the local print and independently of it, so a daemon whose console
        is a log file still reaches every attached terminal, and a mirror
        fault can never cost the local render. The raw markup travels; each
        client fits it to its own canvas.
        """
        self._last_said = None
        mirror = self.markup_mirror
        if mirror is not None:
            try:
                mirror(text)
            except Exception:  # noqa: BLE001 — a mirror never breaks the render
                logger.debug("[claude_style_transport] mirror degraded",
                             exc_info=True)
        self._print_local(text)

    # -- RenderBackend Protocol (CC2.2) -----------------------------
    # ClaudeStyleTransport doubles as a RenderBackend so it can
    # consume FILE_REF events from the conductor and render them as
    # Claude-style "Update(<path>) | Added N, removed M" blocks.
    # This is purely additive — the transport's primary surface
    # remains the CommProtocol send() above.

    name: str = "claude_style"

    _HANDLED_KINDS: frozenset = frozenset({
        "FILE_REF", "PHASE_BEGIN", "REASONING_TOKEN", "PHASE_END",
    })
    _NO_OP_KINDS: frozenset = frozenset({
        "STATUS_TICK", "MODAL_PROMPT", "MODAL_DISMISS",
        "THREAD_TURN", "BACKEND_RESET",
    })

    def notify(self, event: Any) -> None:
        """RenderBackend Protocol — receive RenderEvents from the
        conductor. FILE_REF renders an Update block; the stream triplet
        (PHASE_BEGIN / REASONING_TOKEN / PHASE_END) carries the model's
        generation to attached cockpits as it is written — the surface
        that had no producer on a headless daemon, because the only
        producer was the TTY-gated stream renderer (2026-09-06). Other
        kinds are documented no-ops (CommProtocol handles ops via send())."""
        if event is None:
            return
        try:
            kind = getattr(event, "kind", None)
            kind_value = (
                getattr(kind, "value", None) or str(kind or "")
            )
            if kind_value == "FILE_REF":
                self._handle_file_ref(event)
            elif kind_value == "PHASE_BEGIN":
                metadata = getattr(event, "metadata", None) or {}
                self._stream_begin(
                    str(getattr(event, "op_id", "") or ""),
                    str(metadata.get("provider", "") or ""),
                )
            elif kind_value == "REASONING_TOKEN":
                self._stream_token(
                    str(getattr(event, "op_id", "") or ""),
                    str(getattr(event, "content", "") or ""),
                )
            elif kind_value == "PHASE_END":
                self._stream_end(str(getattr(event, "op_id", "") or ""))
        except Exception:  # noqa: BLE001 — defensive
            logger.debug(
                "[claude_style_transport] notify failed", exc_info=True,
            )

    # -- the token stream ---------------------------------------------

    def _stream_begin(self, op_id: str, provider: str) -> None:
        prior = self._streams.pop(op_id, None)
        if prior is not None:
            self._cancel_flush(prior)
        state = _StreamState(op_id=op_id, provider=provider)
        self._streams[op_id] = state

        def _holds(p: Any) -> bool:
            p.provider = provider or "generating"
            return True
        self._pipeline_update(op_id, _holds)
        logger.info(
            "[claude_style_transport] stream begin op=%s provider=%s "
            "(carrying the token tail to cockpits)", op_id, provider,
        )
        # An opening frame (0 tokens) so the cockpit's thinking indicator
        # appears the instant generation starts and ticks through the cold
        # load, not only once the first token lands.
        self._stream_flush(op_id)

    def _stream_token(self, op_id: str, content: str) -> None:
        """Append one token and carry the tail to cockpits, coalesced.

        The first token of a stream goes out at once — the operator sees
        the model start writing the instant it does. Tokens inside the
        flush window ride one frame; a trailing flush is scheduled on the
        running loop so the last tokens before a pause never wait for the
        next token to arrive. A stream that never announced itself is
        opened here (a late-registered backend must not drop the op)."""
        if not content:
            return
        state = self._streams.get(op_id)
        if state is None:
            state = _StreamState(op_id=op_id)
            self._streams[op_id] = state
        state.text = (state.text + content)[-_STREAM_BUFFER_CHARS:]
        state.tokens += 1
        window = stream_flush_ms() / 1000.0
        elapsed = time.monotonic() - state.last_flush
        if elapsed >= window:
            self._stream_flush(op_id)
            return
        if state.flush_handle is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self._stream_flush(op_id)       # no loop to defer on
                return
            state.flush_handle = loop.call_later(
                max(0.0, window - elapsed), self._stream_flush, op_id,
            )

    def _stream_flush(self, op_id: str, *, done: bool = False) -> None:
        state = self._streams.get(op_id)
        if state is None:
            return
        self._cancel_flush(state)
        state.last_flush = time.monotonic()
        try:
            from backend.core.ouroboros.battle_test.stream_renderer import (
                publish_inflight_tail,
            )
            publish_inflight_tail(
                op_id, state.text, done=done, sink=self.telemetry_mirror,
                tokens=state.tokens, provider=state.provider,
            )
        except Exception:  # noqa: BLE001 — a dropped frame is a frame of smoothness
            logger.debug("[claude_style_transport] inflight publish degraded",
                         exc_info=True)

    def _stream_end(self, op_id: str) -> None:
        """The stream is complete: one final frame clears the tail (the
        outcome lines that follow are the record; the tail was the view)."""
        state = self._streams.get(op_id)
        if state is None:
            return
        self._stream_flush(op_id, done=True)
        self._streams.pop(op_id, None)

        def _released(p: Any) -> bool:
            changed, p.provider = bool(p.provider), ""
            return changed
        self._pipeline_update(op_id, _released)

    @staticmethod
    def _cancel_flush(state: _StreamState) -> None:
        handle, state.flush_handle = state.flush_handle, None
        if handle is not None:
            try:
                handle.cancel()
            except Exception:  # noqa: BLE001
                pass

    def flush(self) -> None:
        """RenderBackend Protocol — no-op for this transport."""
        return

    def shutdown(self) -> None:
        """RenderBackend Protocol — release the narrative subscription and
        let in-flight narration go. A transport that outlives its console
        must not keep rendering into it."""
        try:
            from backend.core.ouroboros.battle_test.narrative_channel import (
                get_default_channel,
            )
            get_default_channel().remove_commit_listener(self._on_narrative_commit)
        except Exception:  # noqa: BLE001
            pass
        try:
            from backend.core.ouroboros.governance.op_context import (
                unregister_phase_transition_observer,
            )
            unregister_phase_transition_observer(self._phase_observer)
        except Exception:  # noqa: BLE001
            pass
        for task in tuple(self._narration_tasks):
            try:
                task.cancel()
            except Exception:  # noqa: BLE001
                pass
        for state in tuple(self._streams.values()):
            self._cancel_flush(state)
        self._streams.clear()

    def _handle_file_ref(self, event: Any) -> None:
        """FILE_REF → render as Claude-style Update(<path>) block.

        Format::

          Update(<path>)
            Added N lines, removed M lines
            [diff hunks first ~5 lines, dim]
        """
        try:
            # One file-update renderer for every source of one. This drew
            # its own `Update(path)` with the path and diff text unescaped
            # into markup and a third diff format.
            metadata = getattr(event, "metadata", None) or {}
            path = str(metadata.get("path", "") or "")
            if not path:
                return
            self._render_file_update(
                str(metadata.get("op_id", "") or ""), path,
                str(metadata.get("diff_text", "") or ""))
        except Exception:  # noqa: BLE001 — defensive
            logger.debug(
                "[claude_style_transport] _handle_file_ref failed",
                exc_info=True,
            )


# ---------------------------------------------------------------------------
# FlagRegistry registration — auto-discovered
# ---------------------------------------------------------------------------


def register_flags(registry: Any) -> int:
    try:
        from backend.core.ouroboros.governance.flag_registry import (
            Category,
            FlagSpec,
            FlagType,
            Relevance,
        )
    except Exception:  # noqa: BLE001 — defensive
        return 0
    all_postures_relevant = {
        "EXPLORE": Relevance.RELEVANT,
        "CONSOLIDATE": Relevance.RELEVANT,
        "HARDEN": Relevance.RELEVANT,
        "MAINTAIN": Relevance.RELEVANT,
    }
    specs = [
        FlagSpec(
            name=_FLAG_RENDER_MODE,
            type=FlagType.STR,
            default="CLAUDE",
            description=(
                "Operator-selected per-op rendering mode. Closed "
                "taxonomy: 'CLAUDE' (default — terse one-line-per-op "
                "Claude Code idiom) or 'SERPENT' (legacy SerpentFlow "
                "multi-line per-op blocks). Unknown values fall back "
                "to CLAUDE — operator typo doesn't restore noise. "
                "Hot-revert via env."
            ),
            category=Category.OBSERVABILITY,
            source_file=(
                "backend/core/ouroboros/governance/"
                "claude_style_transport.py"
            ),
            example="CLAUDE",
            since="v1.0",
            posture_relevance=all_postures_relevant,
        ),
        FlagSpec(
            name=_FLAG_CLAUDE_SHOW_HEARTBEATS,
            type=FlagType.BOOL,
            default=False,
            description=(
                "Whether HEARTBEAT messages emit per-phase ticks "
                "under Claude-style rendering. Default false — the "
                "active line carries enough state without per-tick "
                "chatter. Operators flip true for FULL-debug "
                "visibility on phase transitions."
            ),
            category=Category.OBSERVABILITY,
            source_file=(
                "backend/core/ouroboros/governance/"
                "claude_style_transport.py"
            ),
            example="false",
            since="v1.0",
        ),
        FlagSpec(
            name=_FLAG_LINE_CHARS,
            type=FlagType.INT,
            default=_DEFAULT_LINE_CHARS,
            description=(
                "Characters of goal summary on a Claude-style op line, and "
                "the wrap width of the organism's narration beneath it. "
                "Summaries are cut at a word boundary with an ellipsis."
            ),
            category=Category.OBSERVABILITY,
            source_file=(
                "backend/core/ouroboros/governance/"
                "claude_style_transport.py"
            ),
            example=str(_DEFAULT_LINE_CHARS),
            since="v1.1",
        ),
        FlagSpec(
            name=_FLAG_DETAIL_LINES,
            type=FlagType.INT,
            default=_DEFAULT_DETAIL_LINES,
            description=(
                "Lines of the model's own reason shown beneath an outcome "
                "line (a no-op's explanation, a gate's) before the rest is "
                "elided."
            ),
            category=Category.OBSERVABILITY,
            source_file=(
                "backend/core/ouroboros/governance/"
                "claude_style_transport.py"
            ),
            example=str(_DEFAULT_DETAIL_LINES),
            since="v1.1",
        ),
        FlagSpec(
            name=_FLAG_STREAM_FLUSH_MS,
            type=FlagType.INT,
            default=_DEFAULT_STREAM_FLUSH_MS,
            description=(
                "Coalescing window, in milliseconds, for the in-flight token "
                "stream the Claude-style transport carries to attached "
                "cockpits: tokens arriving inside it ride one frame. The "
                "first token of a stream always goes out at once."
            ),
            category=Category.OBSERVABILITY,
            source_file=(
                "backend/core/ouroboros/governance/"
                "claude_style_transport.py"
            ),
            example=str(_DEFAULT_STREAM_FLUSH_MS),
            since="v1.1",
        ),
        FlagSpec(
            name=_FLAG_TOOL_TIMING,
            type=FlagType.BOOL,
            default=False,
            description=(
                "Whether each tool block's header carries the call's "
                "duration (`● Read(x)  13ms`). Default false: the "
                "first-person transcript times the op in its closing "
                "sentence, not every call."
            ),
            category=Category.OBSERVABILITY,
            source_file=(
                "backend/core/ouroboros/governance/"
                "claude_style_transport.py"
            ),
            example="false",
            since="v1.2",
        ),
        FlagSpec(
            name=_FLAG_CLOSE_GRACE_S,
            type=FlagType.INT,
            default=_DEFAULT_CLOSE_GRACE_S,
            description=(
                "Seconds an op past its terminal transition may still "
                "receive the decision that says how it ended, before the "
                "transcript ends it silently -- so an op whose decision "
                "never comes cannot hold the transcript's focus."
            ),
            category=Category.OBSERVABILITY,
            source_file=(
                "backend/core/ouroboros/governance/"
                "claude_style_transport.py"
            ),
            example=str(_DEFAULT_CLOSE_GRACE_S),
            since="v1.2",
        ),
    ]
    registry.bulk_register(specs, override=True)
    return len(specs)


# ---------------------------------------------------------------------------
# AST invariants — auto-discovered
# ---------------------------------------------------------------------------


_FORBIDDEN_RICH_PREFIX: tuple = ("rich",)
_FORBIDDEN_AUTHORITY_MODULES: tuple = (
    "backend.core.ouroboros.governance.orchestrator",
    "backend.core.ouroboros.governance.policy",
    "backend.core.ouroboros.governance.iron_gate",
    "backend.core.ouroboros.governance.risk_tier",
    "backend.core.ouroboros.governance.risk_tier_floor",
    "backend.core.ouroboros.governance.change_engine",
    "backend.core.ouroboros.governance.candidate_generator",
    "backend.core.ouroboros.governance.gate",
    "backend.core.ouroboros.governance.semantic_guardian",
    "backend.core.ouroboros.governance.semantic_firewall",
    "backend.core.ouroboros.governance.providers",
    "backend.core.ouroboros.governance.doubleword_provider",
    "backend.core.ouroboros.governance.urgency_router",
    "backend.core.ouroboros.governance.cancel_token",
    "backend.core.ouroboros.governance.conversation_bridge",
)


_EXPECTED_RENDER_MODE = frozenset({"CLAUDE", "SERPENT"})
_EXPECTED_OP_STATUS_GLYPH = frozenset({
    "ACTIVE", "RUNNING", "DONE", "FAILED", "CANCELLED", "NOOP",
})


def _imported_modules(tree: Any) -> List:
    import ast
    out: List = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod:
                out.append((node.lineno, mod))
    return out


def _enum_member_names(tree: Any, class_name: str) -> List[str]:
    import ast
    out: List[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or node.name != class_name:
            continue
        for stmt in node.body:
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name) and tgt.id.isupper():
                        out.append(tgt.id)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(
                stmt.target, ast.Name,
            ):
                if stmt.target.id.isupper():
                    out.append(stmt.target.id)
    return out


def _validate_no_rich_import(tree: Any, source: str) -> tuple:
    del source
    violations: List[str] = []
    for lineno, mod in _imported_modules(tree):
        for forbidden in _FORBIDDEN_RICH_PREFIX:
            if mod == forbidden or mod.startswith(forbidden + "."):
                violations.append(
                    f"line {lineno}: forbidden rich import: {mod!r}"
                )
    return tuple(violations)


def _validate_no_authority_imports(tree: Any, source: str) -> tuple:
    del source
    violations: List[str] = []
    for lineno, mod in _imported_modules(tree):
        if mod in _FORBIDDEN_AUTHORITY_MODULES:
            violations.append(
                f"line {lineno}: forbidden authority import: {mod!r}"
            )
    return tuple(violations)


def _validate_render_mode_closed(tree: Any, source: str) -> tuple:
    del source
    found = set(_enum_member_names(tree, "RenderMode"))
    if found != _EXPECTED_RENDER_MODE:
        return (
            f"RenderMode members {sorted(found)} != expected "
            f"{sorted(_EXPECTED_RENDER_MODE)}",
        )
    return ()


def _validate_op_status_glyph_closed(tree: Any, source: str) -> tuple:
    del source
    found = set(_enum_member_names(tree, "OpStatusGlyph"))
    if found != _EXPECTED_OP_STATUS_GLYPH:
        return (
            f"OpStatusGlyph members {sorted(found)} != expected "
            f"{sorted(_EXPECTED_OP_STATUS_GLYPH)}",
        )
    return ()


def _validate_discovery_symbols_present(
    tree: Any, source: str,
) -> tuple:
    del source
    import ast
    needed = {"register_flags", "register_shipped_invariants"}
    found: set = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in needed:
                found.add(node.name)
    missing = needed - found
    if missing:
        return (f"missing discovery symbols: {sorted(missing)}",)
    return ()


_TARGET_FILE = (
    "backend/core/ouroboros/governance/claude_style_transport.py"
)


def register_shipped_invariants() -> List:
    try:
        from backend.core.ouroboros.governance.meta.shipped_code_invariants import (  # noqa: E501
            ShippedCodeInvariant,
        )
    except Exception:  # noqa: BLE001 — defensive
        return []
    return [
        ShippedCodeInvariant(
            invariant_name="claude_style_transport_no_rich_import",
            target_file=_TARGET_FILE,
            description=(
                "claude_style_transport.py MUST NOT import rich.* "
                "at module top — Rich is consumed via the duck-typed "
                "console reference passed in at construction. Lazy "
                "imports inside methods are allowed."
            ),
            validate=_validate_no_rich_import,
        ),
        ShippedCodeInvariant(
            invariant_name=(
                "claude_style_transport_no_authority_imports"
            ),
            target_file=_TARGET_FILE,
            description=(
                "Transport must NOT import authority modules. "
                "Same descriptive-only contract as render_conductor."
            ),
            validate=_validate_no_authority_imports,
        ),
        ShippedCodeInvariant(
            invariant_name=(
                "claude_style_transport_render_mode_closed"
            ),
            target_file=_TARGET_FILE,
            description=(
                "RenderMode enum members must exactly match the "
                "documented closed set (CLAUDE, SERPENT). Adding a "
                "mode requires coordinated harness-wire update."
            ),
            validate=_validate_render_mode_closed,
        ),
        ShippedCodeInvariant(
            invariant_name=(
                "claude_style_transport_op_status_glyph_closed"
            ),
            target_file=_TARGET_FILE,
            description=(
                "OpStatusGlyph enum members must exactly match the "
                "documented 6-value closed set (ACTIVE, RUNNING, "
                "DONE, FAILED, CANCELLED, NOOP). Adding a glyph "
                "requires coordinated handler update."
            ),
            validate=_validate_op_status_glyph_closed,
        ),
        ShippedCodeInvariant(
            invariant_name=(
                "claude_style_transport_discovery_symbols_present"
            ),
            target_file=_TARGET_FILE,
            description=(
                "register_flags + register_shipped_invariants must "
                "be module-level so dynamic discovery picks them up."
            ),
            validate=_validate_discovery_symbols_present,
        ),
    ]


__all__ = [
    "CLAUDE_STYLE_TRANSPORT_SCHEMA_VERSION",
    "ClaudeStyleTransport",
    "OpStatusGlyph",
    "RenderMode",
    "register_flags",
    "register_shipped_invariants",
    "resolve_render_mode",
    "show_heartbeats",
]
