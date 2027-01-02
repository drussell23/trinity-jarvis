"""The view-model cockpit, live in the daemon (operator lock 2026-12-08).

Built only when ``cockpit_mode`` says ``shadow`` or ``v2``, from the real
sources and nothing else:

* the event spine, through its own reader (``cockpit``) from where the ring
  stands at boot -- ops, the transcript, and how many events this reader lost;
* the proactive-mode ladder for the mode, and the CostGovernor (finished ops
  included, :class:`cockpit_sources.SpendTally`) for the spend.

A frame is drawn only when the model changed, at most ``cockpit.max_hz`` times
a second, except that a phase change or an op's end is drawn at once (L3): an
idle cockpit draws nothing. The live region (``cockpit_blocks``: the running
ops' Task blocks and the spinner) is part of every frame, and the five-sense
snake (``cockpit_snake``) is posed from semantic state on each refresh; its
timer is armed only while it moves, never while idle or under reduced motion.
The hint line's facts and its policy order (``cockpit_hints``) and the agent
tree -- each live op with the running workers the daemon's agent roster holds
for it, nested by parent (``ExecutionNode``) -- are read on the same refresh. In ``shadow`` the frame is rendered
off-screen and the model is checked against what the legacy surface shows
(mode, spend, op count); a difference is said once per kind until it closes,
never raised, and counted in :meth:`CockpitLive.health`. In ``v2`` the model is
also published to cockpits that render it (``cockpit_attach`` ``view`` frames)
and handed to the in-process screen.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple

from backend.core.ouroboros.ui import cockpit_away, cockpit_mode, cockpit_snake, cockpit_sources
from backend.core.ouroboros.ui.cockpit_render import render
from backend.core.ouroboros.ui.cockpit_view_model import (
    CockpitViewModel, ExecutionNode, HintFacts, Pulse, fold, show_due, to_wire, told, turns_due, with_status,
)

logger = logging.getLogger(__name__)

#: The event spine reader this cockpit keeps its position under.
READER = "cockpit"
PARITY_KINDS = ("mode", "spend", "ops")
#: Drawn at once, past the frame rate (L3: a phase completion or a decision).
URGENT = frozenset({"op.phase", "op.call", "op.completed", "op.failed", "op.cancelled"})


def _approve() -> str:
    """The phase in which an op waits for the operator, as op events name it."""
    from backend.core.ouroboros.governance.op_context import OperationPhase
    return OperationPhase.APPROVE.name.lower()


def waiting_on_you(vm: CockpitViewModel) -> int:
    """How many live ops wait for the operator."""
    return sum(1 for op in vm.live_ops if op.phase == _approve())


def pulse_of(vm: CockpitViewModel, heard: Mapping[str, float], now: float,
             motion: cockpit_mode.Motion) -> Pulse:
    """The snake's semantic state: the load from the live ops, a bit for each
    sense heard in the last ``lit_s``, and whether an op waits for the operator."""
    live = vm.live_ops
    mask = sum(1 << n for n, name in enumerate(motion.senses) if now - heard.get(name, -1e18) < motion.lit_s)
    return Pulse(load=min(1.0, len(live) / motion.full_load_ops), senses=mask,
                 needs_you=waiting_on_you(vm) > 0)


def workers_of(vm: CockpitViewModel, entries: Iterable[Any], wall_now: float,
               mono_now: float) -> Dict[str, Tuple[ExecutionNode, ...]]:
    """Each live op's running workers from the agent roster (by the pipeline's
    op id), nested by parent; a worker whose parent is itself running sits
    under it. Each worker has one parent and the roster one entry per id, so
    a parent loop has no top and is not shown (nothing recurses forever)."""
    running = [e for e in entries if getattr(e, "running", False)]
    ids = {e.agent_id for e in running}

    def node(entry: Any) -> ExecutionNode:
        kids = tuple(node(c) for c in running if c.parent_id == entry.agent_id)
        return ExecutionNode(entry.agent_id, entry.kind, entry.goal, entry.kind,
                             wall_now - entry.elapsed(mono_now), kids)
    out: Dict[str, Tuple[ExecutionNode, ...]] = {}
    for op in vm.live_ops:
        tops = tuple(node(e) for e in running
                     if op.op_id and e.op_id == op.op_id and e.parent_id not in ids)
        if tops:
            out[op.ref] = tops
    return out


def roster_entries() -> Iterable[Any]:
    """The daemon's agent roster now; none when it cannot be read (it is
    written on the event loop and read here off it). NEVER raises."""
    try:
        from backend.core.ouroboros.battle_test.agent_roster import get_agent_roster
        return list(get_agent_roster().entries)
    except Exception:  # noqa: BLE001
        logger.debug("[cockpit] agent roster unread", exc_info=True)
        return []


def terminals() -> int:
    """How many terminals a person has attached now, of every kind."""
    from backend.core.ouroboros.governance.attention_ledger import get_attention_ledger
    return get_attention_ledger().snapshot().count


def legacy_reading(status: Mapping[str, Any], mode: str) -> Dict[str, Any]:
    """What the legacy surface shows, from its own sources: the status line's
    spend and op count (``StatusSnapshot``: running and waiting ones alike) and the trust dial's rung."""
    ops = (1 if status.get("primary_op_id") else 0) + max(0, int(status.get("extra_op_count") or 0))
    return {"mode": str(mode or ""), "spend": float(status.get("cost_spent_usd") or 0.0), "ops": ops}


def read_legacy() -> Optional[Dict[str, Any]]:
    """The legacy reading now, or None when the status line is not up."""
    from backend.core.ouroboros.battle_test.status_line import get_status_line_builder, snapshot_to_payload
    from backend.core.ouroboros.governance.trust_repl import current_floor
    builder = get_status_line_builder()
    if builder is None:
        return None
    return legacy_reading(snapshot_to_payload(builder.snapshot()), current_floor())


class _LateGovernor:
    """The process's CostGovernor, found when first asked: the cockpit starts
    before the orchestrator registers it."""

    @staticmethod
    def _now() -> Any:
        from backend.core.ouroboros.governance.cost_governor import get_default_cost_governor
        return get_default_cost_governor()

    def spend_by_op(self) -> Any:
        found = self._now()
        return found.spend_by_op() if found is not None else {}


class CockpitLive:
    """The daemon's one view model, its frames and its parity check."""

    def __init__(self, mode: str, found: cockpit_mode.CockpitPolicy, *,
                 budget: Optional[Callable[[], Mapping[str, Any]]] = None,
                 publish: Optional[Callable[[Dict[str, Any]], Any]] = None,
                 local: Optional[Callable[[CockpitViewModel], Any]] = None,
                 legacy: Optional[Callable[[], Optional[Mapping[str, Any]]]] = None,
                 tally: Any = None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 roster: Callable[[], Iterable[Any]] = roster_entries,
                 backlog: Optional[Callable[[], Optional[int]]] = None,
                 attached: Callable[[], int] = terminals, watch: Any = None,
                 queue: Callable[[], Mapping[str, Any]] = cockpit_sources.queue_facts) -> None:
        self.mode, self.policy = mode, found
        self._publish, self._local, self._legacy, self._tally, self._clock = publish, local, legacy, tally, clock
        self._backlog = backlog              # how many goals wait (``cockpit_sources.BacklogCount``)
        self._budget = budget                # the hint line's money facts (``cockpit_sources.BudgetFacts``)
        self._wall, self._heard, self._urgent = wall, {}, False   # sense -> when it last spoke (event time)
        self._roster, self._queue = roster, queue
        self._attached, self._watch = attached, watch or cockpit_away.AwayWatch(found.away_min_s)
        self._away: Optional[Tuple[cockpit_away.Away, float]] = None     # the last absence, and when it ended
        self._lock = threading.Lock()
        self.vm = CockpitViewModel(repo_root=os.getcwd(), home=os.path.expanduser("~"),
                                   max_live_ratio=found.max_live_ratio)
        self._changed, self._last_frame = True, None
        self._sent = 0                       # the ``appended`` the last published frame carried
        self._open_divergence: set = set()
        self.counts: Dict[str, int] = {"frames": 0, "published": 0, "parity_checks": 0, "lost": 0,
                                       **{f"divergence_{kind}": 0 for kind in PARITY_KINDS}}

    def on_batch(self, batch: Any) -> None:
        """A spine reader's handler (its own thread). NEVER raises."""
        try:
            lost = max(0, int(batch.lost or 0))
            with self._lock:
                self.vm = fold(self.vm, batch.events, lost)
                self.counts["lost"] += lost
                self._changed = True
                self._note_events(batch.events)
            if lost:
                logger.warning("[cockpit] the spine reader fell behind and missed %d event(s); %d in all",
                               lost, self.counts["lost"])
        except Exception:  # noqa: BLE001
            logger.debug("[cockpit] a spine batch was not folded", exc_info=True)

    def _note_events(self, events: Any) -> None:
        from backend.core.ouroboros.governance import sense_registry   # the one list of senses
        for event in events:
            if not isinstance(event, Mapping):
                continue
            sense = sense_registry.canonical(event.get("who"), self.policy.motion.senses)
            if sense is not None:
                self._heard[sense] = float(event.get("at") or self._wall())
            self._urgent = self._urgent or event.get("kind") in URGENT

    def _motion(self, vm: CockpitViewModel) -> Dict[str, Any]:
        """The snake's facts now: its pulse, and its pose on the shadow rule."""
        motion = self.policy.motion
        pulse = pulse_of(vm, self._heard, self._wall(), motion)
        snake = cockpit_snake.pose(pulse, bool(vm.live_ops), motion.reduced, self.policy.shadow_width,
                                   self._clock(), motion.snake)
        return {"pulse": pulse, "snake": snake, "reduced_motion": motion.reduced}

    def _agents(self, vm: CockpitViewModel, entries: Iterable[Any]) -> Dict[str, Any]:
        """The hint line's facts and order and the agent tree, now. A fact
        with no source yet stays unknown, so no state is shown for it."""
        needs = waiting_on_you(vm)
        away = self._away[0] if self._away and self._wall() - self._away[1] < self.policy.away_hint_s else None
        landed = away.count(cockpit_away.LANDED) if away is not None else None
        return {"hints": HintFacts(needs_you=needs, talking=vm.talking, away_landed=landed,
                                   away_needs_you=needs if away is not None else 0),
                "hint_priority": cockpit_sources.hint_priority(),
                "agent_tree_min_ops": cockpit_sources.agent_tree_min_ops(),
                "workers": workers_of(vm, entries, self._wall(), self._clock())}

    def _turn_facts(self, vm: CockpitViewModel) -> CockpitViewModel:
        """What a turn block needs that is not an event: the declared senses
        and each one's own stages (the policy's), and the clock -- a settled
        turn whose sense lines did not come within ``cockpit.turn_commit_s``
        is shown as it stands."""
        vm = with_status(vm, senses=self.policy.motion.senses, sense_stages=cockpit_sources.sense_stages())
        return show_due(vm, self._wall(), self.policy.turn_commit_s)

    def turn_due(self) -> Optional[float]:
        """Seconds until a settled turn is shown without the sense lines it
        still waits for; None while no turn waits: then no timer is armed."""
        with self._lock:
            return turns_due(self.vm, self._wall(), self.policy.turn_commit_s)

    def snake_due(self) -> Optional[float]:
        """Seconds until the snake's next frame or a sense's light goes out;
        None while nothing on the rule will change by itself (idle, needing
        the operator, reduced motion): then no timer is armed."""
        motion, now = self.policy.motion, self._wall()
        with self._lock:
            vm, heard = self.vm, list(self._heard.values())
        due = [cockpit_snake.frame_delay(vm.pulse, bool(vm.live_ops), motion.reduced, motion.snake)]
        due += [at + motion.lit_s - now for at in heard if now - at < motion.lit_s]
        due = [max(0.0, d) for d in due if d is not None]
        return min(due) if due else None

    def _welcome_back(self, spend: Any) -> None:
        """Tell the time away, once, when someone is attached again."""
        now = self._wall()
        away = self._watch.see(self._attached(), now, spend.total_usd if spend is not None else None)
        if away is None:
            return
        with self._lock:
            said = cockpit_away.sentence(away, waiting_on_you(self.vm))
            if said:
                self._away, self.vm, self._changed = (away, now), told(self.vm, "", said), True

    def refresh(self) -> bool:
        """Read the non-event facts again; True when one changed."""
        spend = self._tally.spend() if self._tally is not None else None
        self._welcome_back(spend)
        waiting = self._backlog() if self._backlog is not None else None
        entries = list(self._roster())
        money = self._budget() if self._budget is not None else {}
        around = {**self._queue(), **cockpit_sources.call_facts()}
        with self._lock:
            new = with_status(self.vm, mode=cockpit_sources.current_mode(),
                              resting_mode=cockpit_sources.resting_mode(), spend=spend, backlog=waiting,
                              **around, **self._motion(self.vm), **self._agents(self.vm, entries))
            new = self._turn_facts(with_status(new, hints=dataclasses.replace(new.hints, **money)))
            if new == self.vm:
                return False
            self.vm, self._changed = new, True
            return True

    def tick(self) -> bool:
        """Draw one frame if the model changed and the rate allows. True when drawn."""
        now = self._clock()
        with self._lock:
            if not self._changed:
                return False
            if not self._urgent and self._last_frame is not None and now - self._last_frame < 1.0 / self.policy.max_hz:
                return False
            self._changed, self._urgent, self._last_frame, vm = False, False, now, self.vm
        self._draw(vm)
        return True

    @property
    def waiting(self) -> bool:
        """A change not yet drawn."""
        with self._lock:
            return self._changed

    def due_in(self) -> float:
        """Seconds until a waiting change may be drawn (0 = now)."""
        with self._lock:
            if self._last_frame is None or self._urgent:
                return 0.0
            return max(0.0, 1.0 / self.policy.max_hz - (self._clock() - self._last_frame))

    def _draw(self, vm: CockpitViewModel) -> None:
        render(vm, self.policy.shadow_width, now=self._wall())   # off-screen: the frame the operator would see
        self.counts["frames"] += 1
        self.check_parity(vm)
        if self.mode != cockpit_mode.V2:
            return
        if self._publish is not None:
            self._publish(to_wire(vm, since=self._sent, limit=self.policy.snapshot_entries))
            self._sent = vm.appended
            self.counts["published"] += 1
        if self._local is not None:
            self._local(vm)

    def snapshot(self) -> Dict[str, Any]:
        """The model as a snapshot frame, for a cockpit that just asked."""
        with self._lock:
            return to_wire(self.vm, limit=self.policy.snapshot_entries)

    def _differs(self, kind: str, mine: Any, theirs: Any) -> bool:
        if kind == "spend":
            return abs(float(mine) - float(theirs)) > self.policy.spend_tolerance_usd
        return mine != theirs

    def check_parity(self, vm: CockpitViewModel) -> None:
        """The model against the legacy surface. NEVER raises."""
        try:
            theirs = self._legacy() if self._legacy is not None else None
            if not theirs:
                return
            self.counts["parity_checks"] += 1
            mine = {"mode": vm.mode, "spend": vm.spend.total_usd, "ops": len(vm.live_ops) + vm.waiting}
            for kind in PARITY_KINDS:
                self._note(kind, mine[kind], theirs.get(kind), self._differs(kind, mine[kind], theirs.get(kind)))
        except Exception:  # noqa: BLE001
            logger.debug("[cockpit] parity not checked", exc_info=True)

    def _note(self, kind: str, mine: Any, theirs: Any, differs: bool) -> None:
        if not differs:
            self._open_divergence.discard(kind)
            return
        self.counts[f"divergence_{kind}"] += 1
        if kind not in self._open_divergence:
            self._open_divergence.add(kind)
            logger.warning("[cockpit] %s differs: view model %r, legacy surface %r", kind, mine, theirs)

    def health(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self.counts, mode=self.mode, open_divergence=sorted(self._open_divergence),
                        live_ops=len(self.vm.live_ops))


async def _pace(live: CockpitLive, sleep: Callable[[float], Any]) -> None:
    """Refresh and draw, forever: at ``status_poll_min_s`` while things change,
    backing off to ``status_poll_max_s`` while nothing does."""
    low, high = live.policy.poll_min_s, live.policy.poll_max_s
    delay = low
    while True:
        changed = await asyncio.to_thread(live.refresh)
        drawn = live.tick()
        delay = low if (changed or drawn) else min(high, delay * 2)
        due = [delay, live.snake_due(), live.turn_due()] + ([live.due_in()] if live.waiting else [])
        await sleep(min(d for d in due if d is not None))


def _follow(live: CockpitLive) -> Any:
    """The spine reader, positioned where the ring stands now. BLOCKS."""
    from backend.core import event_spine
    s = event_spine.settings()
    if s is None:
        return None
    folder = event_spine.directory()
    event_spine.save_position(folder, READER, event_spine.Ring(folder, s).last_seq())
    follower = event_spine.Follower(READER, live.on_batch, s, folder)
    follower.start()
    return follower


_current: Optional[CockpitLive] = None


def current() -> Optional[CockpitLive]:
    """The running cockpit, if this process has one."""
    return _current


async def serve(publish: Optional[Callable[[Dict[str, Any]], Any]] = None,
                local: Optional[Callable[[CockpitViewModel], Any]] = None, *,
                sleep: Callable[[float], Any] = asyncio.sleep) -> None:
    """Run the cockpit the mode asks for until cancelled. ``legacy`` builds
    nothing. NEVER raises but CancelledError."""
    global _current
    mode, found = cockpit_mode.resolve()
    if mode == cockpit_mode.LEGACY or found is None:
        logger.info("[cockpit] legacy: the view-model cockpit is not built")
        return
    tally = cockpit_sources.SpendTally(_LateGovernor())
    live = CockpitLive(mode, found, publish=publish, local=local, legacy=read_legacy, tally=tally,
                       backlog=cockpit_sources.BacklogCount().pending, budget=cockpit_sources.BudgetFacts())
    follower = None
    try:
        follower = await asyncio.to_thread(_follow, live)
        _current = live
        logger.info("[cockpit] %s: view model live (spine reader %s)", mode, "on" if follower else "off")
        await _pace(live, sleep)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.warning("[cockpit] the view-model cockpit stopped", exc_info=True)
    finally:
        _current = None
        if follower is not None:
            await asyncio.to_thread(follower.close)


__all__ = ["CockpitLive", "PARITY_KINDS", "READER", "URGENT", "pulse_of", "roster_entries",
           "terminals", "waiting_on_you", "workers_of", "current", "legacy_reading", "read_legacy", "serve"]
