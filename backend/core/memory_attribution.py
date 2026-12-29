"""memory_attribution -- in a measured run that asks for it: what each block of turns kept, and who holds it.

The 40-minute soak of 2026-12-27 found the kernel keeping about 20 MB a voice turn. The first
instrument built to say WHAT traced every allocation of the process (``tracemalloc``) for the whole
run, and was itself the slowest thing in it: a traced import held the event loop 43.5 s and the
speaker check took ten times its usual time. So it is two tiers now, and the first hooks nothing.

**Tier A, always** (``memory_snapshot``; nothing traced, no callback installed). A turn is one
reading of the OS's figure -- this process's physical footprint and how much of it is compressed.
A **look** -- at every phase the guide marks, and every ``deep_every_turns`` of a phase -- runs a
collection first, so what is counted is held and not garbage, then compares the collector's list
with the numbers kept from the look before:

* the objects alive now that were not alive then (survivors), by type and bytes;
* the containers that hold ``tier_a.min_container_len_growth`` more than they did -- the plain
  dicts the collector does not list among them (``{"name": "text"}``) -- with what their new
  entries weigh, and at how many settled looks in a row each has grown: a cache that fills once
  grew at one look, a leak at every one (``tier_a.min_growth_looks`` of them is "growing");
* the native buffers Python objects own that were not there (``memory_census``);
* who holds the largest of each (``memory_retainers``: text only);
* the block's footprint split into Python's part (the survivors' and new buffers' own bytes) and
  the rest, which no Python object accounts for.

**Native escalation.** When the rest is the larger part and over ``native_trigger_mb_per_turn`` a
turn, the look also writes the memory regions that grew, by who asked the OS for them
(``malloc_large``, ``iosurface``, ``coregraphics_data``, ``ioaccelerator``, ``sqlite`` ...) -- read
in-process from the observer's backend, never by starting ``vmmap``, which would stop this
process while it read.

**Tier B, rarely** (``memory_tier_b``): the tracer, for a few settled turns of one phase, only
after a look that kept memory nobody could be named for, and under a breaker that ends it the
moment the event loop is away too long. The look that closes a window reads the tracer's table
once and stops it before anything else is made, so the rest of that look runs untraced.

Off unless the policy says otherwise (``measured_run.memory_attribution.enabled``, or the run's
profile is one of its ``profiles``): then no thread exists and no turn is heard. Outside a
measured run it costs one environment lookup.

The event loop is asked for one reading a turn (microseconds); every look is the worker thread's,
and each row says what it cost. Every bound is the policy's. NEVER raises into a caller: a failure
is a row saying so.
"""
from __future__ import annotations

import dataclasses
import gc
import json
import logging
import queue
import threading
import time
import tracemalloc
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Collection, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from backend.core import memory_census, memory_retainers, memory_snapshot, memory_tier_b

logger = logging.getLogger(__name__)

NAME = "memory-attribution"
SECTION = "memory_attribution"
TURN, DEEP, TRACE, ERROR = "turn", "deep", "trace", "error"
OPENED, CLOSED, TRIPPED = "opened", "closed", "tripped"
MB = memory_census.MB
_KEYS = ("top_stacks", "top_types", "deep_every_turns", "phase_poll_s", "big_bytes_kb", "max_regions",
         "census_chunk", "native_trigger_mb_per_turn")
_RETAINER_KEYS = ("target_types", "samples_per_type")
TIER_A = "tier_a"
_TIER_A_KEYS = ("min_container_len_growth", "min_growth_looks", "sample_entries")
Reading = Dict[str, Optional[float]]
Regions = Dict[str, Dict[str, float]]
Row = Dict[str, Any]
#: What is asked "who holds this?": the thing, a note said with its holder, the MB it stands for,
#: and for a container that grew (how many more it holds, at how many looks in a row), else None.
Target = Tuple[Any, str, float, Optional[Tuple[int, int]]]


@dataclass(frozen=True)
class Settings:
    enabled: bool
    profiles: FrozenSet[str]
    top_stacks: int
    top_types: int
    deep_every_turns: int
    phase_poll_s: float
    big_bytes: int
    max_regions: int
    census_chunk: int
    native_trigger_mb_per_turn: float
    target_types: int
    samples_per_type: int
    skip_types: FrozenSet[str]
    min_container_len_growth: int
    min_growth_looks: int
    sample_entries: int
    limits: memory_retainers.Limits
    tier_b: memory_tier_b.Settings


def parse(raw: Any) -> Settings:
    """``measured_run.memory_attribution``; ValueError names the first setting that is missing."""
    from backend.core.measured_run import positive

    if not isinstance(raw, Mapping) or not isinstance(raw.get("enabled"), bool):
        raise ValueError(f"{SECTION}.enabled must be true or false")
    n, held = positive(raw, *_KEYS), raw.get("retainers")
    kept, a = positive(held, *_RETAINER_KEYS), positive(raw.get(TIER_A), *_TIER_A_KEYS)
    return Settings(
        enabled=raw["enabled"], profiles=frozenset(map(str, raw.get("profiles") or ())),
        top_stacks=int(n["top_stacks"]), top_types=int(n["top_types"]), deep_every_turns=int(n["deep_every_turns"]),
        phase_poll_s=n["phase_poll_s"], big_bytes=int(n["big_bytes_kb"] * 1024), max_regions=int(n["max_regions"]),
        census_chunk=int(n["census_chunk"]), native_trigger_mb_per_turn=n["native_trigger_mb_per_turn"],
        target_types=int(kept["target_types"]), samples_per_type=int(kept["samples_per_type"]),
        skip_types=frozenset(map(str, held.get("skip_types") or ())),
        min_container_len_growth=int(a["min_container_len_growth"]), min_growth_looks=int(a["min_growth_looks"]),
        sample_entries=int(a["sample_entries"]),
        limits=memory_retainers.parse(held, own_files=memory_tier_b.OWN_FILES),
        tier_b=memory_tier_b.parse(raw.get(memory_tier_b.SECTION)))


def armed_for(cfg: Settings, profile: str) -> bool:
    """Does a run of *profile* record this? The switch, or a profile that asks for it."""
    return cfg.enabled or profile in cfg.profiles


def os_truth() -> Callable[[], Reading]:
    """A reader of this process's footprint and compressed MB from the observer's backend for this OS;
    of Nones where it has none."""
    from backend.core.sovereign_observer import platform_backend

    own = getattr(platform_backend.load()[0], "own_memory", None)

    def read() -> Reading:
        found = own() if own is not None else None
        return {"footprint_mb": round(found["footprint"] / MB, 2) if found else None,
                "compressed_mb": round(found["compressed"] / MB, 2) if found else None}
    return read


def region_reader(cfg: Settings) -> Callable[[], Regions]:
    """A reader of this process's memory by who asked the OS for it: MB written (in memory, compressed
    or paged out) and how many regions. Nothing where the OS has no backend. In-process: no child."""
    from backend.core.sovereign_observer import platform_backend

    regions = getattr(platform_backend.load()[0], "regions", None)

    def read() -> Regions:
        found = (regions(cfg.max_regions) if regions is not None else None) or {}
        return {kind: {"mb": (one["dirty"] + one["swapped"]) / MB, "count": one["count"]} for kind, one in found.items()}
    return read


def region_growth(before: Regions, after: Regions, top: int) -> Regions:
    """The regions that hold more written memory in *after* than in *before*: MB and regions more,
    the most MB first, *top* of them."""
    grew = {kind: {"mb": round(now["mb"] - before.get(kind, {}).get("mb", 0.0), 1),
                   "count": now["count"] - before.get(kind, {}).get("count", 0)} for kind, now in after.items()}
    return dict(sorted(((kind, one) for kind, one in grew.items() if one["mb"] > 0), key=lambda item: -item[1]["mb"])[:top])


def stages_of(record: Mapping[str, Any]) -> List[str]:
    """The names of the stages a turn ran (its trace's spans): what kind of turn it was."""
    return sorted({str(span.get("name")) for span in record.get("spans") or () if isinstance(span, Mapping)})


def _sampled(fresh: Sequence[Any], names: Sequence[str], most: int) -> Dict[str, List[Any]]:
    """Up to *most* of *fresh* for each type called one of *names*."""
    picked: Dict[str, List[Any]] = {name: [] for name in names}
    for thing in fresh:
        some = picked.get(memory_census.type_name(type(thing)))
        if some is not None and len(some) < most:
            some.append(thing)
    return picked


class Recorder:
    """A turn's reading on the loop; every look, and the tracer's window, on one worker thread.

    A look reports what is alive that was not at the look before, so nothing of its own may be alive
    and new when it asks the collector for its list: everything it keeps between two looks is an
    attribute (left out by id), a turn waits in the queue as text, and no row is held back."""

    def __init__(self, cfg: Settings, put: Callable[[Row], None], *, truth: Callable[[], Reading],
                 regions: Callable[[], Regions], phases: Callable[[], List[str]],
                 stalled: Callable[[float], float] = lambda began: 0.0, settle: Callable[[], None] = lambda: None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._cfg, self._put, self._truth, self._regions, self._phases = cfg, put, truth, regions, phases
        self._stalled, self._settle, self._clock = stalled, settle, clock
        self._asked: "queue.SimpleQueue[str]" = queue.SimpleQueue()
        self._stop = threading.Event()
        self._turns = self._phase_turns = self._block_turns = self._opened = 0
        self._block_from, self._phase, self._tripped = 1, "", False
        self._marks: List[str] = []
        self._seen: Optional[memory_snapshot.Snapshot] = None
        self._census: Row = {}
        self._held: Optional[float] = None
        self._regions_then: Regions = {}
        self._window: Optional[memory_tier_b.Window] = None
        self._stacks: Optional[List[Row]] = None

    def start(self) -> None:
        threading.Thread(target=self._run, name=NAME, daemon=True).start()

    def close(self) -> None:
        """Stop the worker now: it is woken, not left to finish its wait."""
        self._stop.set()
        self._asked.put("")

    def turn(self, record: Mapping[str, Any]) -> None:
        """A turn was written (the event loop calls this): one reading now, the rest on the worker.
        NEVER raises."""
        try:
            self._asked.put(json.dumps({"t": round(time.time(), 3), "reading": self._truth(),
                                        "stages": stages_of(record)}))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MemoryAttribution] turn not read: %s: %s", type(exc).__name__, exc)

    def _wait_s(self) -> float:
        """How long the worker waits for a turn: while the tracer is on, no longer than the breaker's period."""
        if self._window is None:
            return self._cfg.phase_poll_s
        return min(self._cfg.phase_poll_s, self._cfg.tier_b.poll_ms / 1000.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                asked: Optional[str] = self._asked.get(timeout=self._wait_s())
            except queue.Empty:
                asked = None                             # nobody spoke: the breaker, and a look at the phase
            if not self._stop.is_set():
                self.answer(asked)

    def drain(self) -> None:
        """Everything asked so far, answered now, and a look at the phase."""
        while True:
            try:
                asked = self._asked.get_nowait()
            except queue.Empty:
                break                                    # answered below: a look made here would find the exception
            self.answer(asked)
        self.answer(None)

    def answer(self, asked: Optional[str]) -> None:
        """One turn (or none: the breaker, and a look at the phase), as rows. NEVER raises."""
        try:
            self._answer(asked)
        except Exception as exc:  # noqa: BLE001 -- the run goes on, and the file says what was lost
            self._put({"kind": ERROR, "why": f"{type(exc).__name__}: {exc}"})

    def _answer(self, asked: Optional[str]) -> None:
        self._guard()
        self._marks = self._phases()
        if self._marks and self._marks[-1] != self._phase:
            self._phase, self._phase_turns = self._marks[-1], 0
            if len(self._marks) > 1:                     # the first phase is the boot: not looked into
                self._look(f"phase {self._phase}", may_open=False)
        if asked is not None:
            self._put(self._turn(json.loads(asked)))
            if self._due():
                self._look(f"turn {self._phase_turns} of the phase", may_open=True)

    def _turn(self, asked: Row) -> Row:
        self._turns, self._phase_turns, self._block_turns = self._turns + 1, self._phase_turns + 1, self._block_turns + 1
        if self._window is not None:
            self._window.turns, self._window.turns_left = self._window.turns + 1, self._window.turns_left - 1
        return {"kind": TURN, "t": asked["t"], "n": self._turns, "phase": self._phase, "stages": asked["stages"],
                **asked["reading"], "traced": self._window is not None}

    def _due(self) -> bool:
        """Is a look due after this turn? While the tracer is on, when its turns are over; otherwise
        every ``deep_every_turns`` of the phase."""
        if self._window is not None:
            return self._window.turns_left <= 0
        return self._phase_turns % self._cfg.deep_every_turns == 0

    # -- tier A: a look ------------------------------------------------------------------------------

    def _look(self, why: str, may_open: bool) -> None:
        """A collection; the tracer's last reading and its end, if it is on; then what the block since
        the last look kept, at Python's own speed; then the tracer's turn."""
        began, before = self._clock(), self._truth()
        self._settle()
        freed = gc.collect()
        self._last_reading(began)
        after = self._truth()
        block = self._block(after)
        kept = self._survivors(block["settled"])
        row = {"kind": DEEP, "why": why, "t": round(time.time(), 3), "n": self._turns, "phase": self._phase,
               "before": before, "after": after, "collected": freed, "traced": self._stacks is not None,
               **block, **kept}
        if self._stacks is not None:
            row["stacks"] = self._stacks
        self._split(row)
        row["cost_ms"] = round((self._clock() - began) * 1000.0)
        said = self._tier_b(row, may_open)
        self._put(row)
        if said is not None:
            self._put(said)

    def _last_reading(self, began: float) -> None:
        """While the tracer is on: its table is read in one call and the tracer stopped before anything
        else is made, so everything a look does after this -- the list of every object, the ids, the
        walk -- runs untraced. What that took is the window's own work; the stacks are read after."""
        self._stacks = None
        if self._window is not None:
            traces = memory_tier_b.alive()
            tracemalloc.stop()
            self._window.spent_ms += (self._clock() - began) * 1000.0
            self._stacks = memory_tier_b.stacks(traces, self._cfg.top_stacks)

    def _block(self, after: Reading) -> Row:
        """The block this look closes: its turns, whether it began settled, what the footprint kept."""
        then, self._held = self._held, after["footprint_mb"]
        found = {"turns": self._block_turns, "settled": self._block_from >= self._cfg.tier_b.min_settled_turn,
                 "held_mb": None if None in (then, self._held) else round(self._held - then, 2)}
        self._block_turns, self._block_from = 0, self._phase_turns + 1
        return found

    def _survivors(self, settled: bool) -> Row:
        """What is alive that was not at the last look, and who holds it. The first look only remembers.
        *settled*: does this look count toward a container's looks in a row?"""
        objects = gc.get_objects()                       # first: nothing made below is in it
        cfg, mine = self._cfg, memory_snapshot.reach([vars(self)])     # its own state, the dict that holds it too
        trail: Dict[int, Any] = {}
        plain: List[Any] = []
        buffers = memory_census.buffers(objects, cfg.big_bytes, cfg.census_chunk, cfg.limits.max_depth, trail, plain)
        census = memory_census.take(objects, top=cfg.top_types, chunk=cfg.census_chunk, held=buffers)
        found = {"grown": memory_census.delta(self._census, census, cfg.top_types) if self._census else {},
                 "native": census["native"], "holders": census["holders"], "python_mb": None}
        seen, self._census = self._seen, census
        step = memory_snapshot.look(objects, [held[3] for held in buffers] + plain, seen, cfg.census_chunk, mine,
                                    memory_snapshot.Rule(cfg.min_container_len_growth, settled))
        self._seen = step.now
        if seen is None:
            return found
        asked = self._changed(step, buffers, found)
        del objects, buffers, plain, step                # a list of everything would be everything's holder
        return {**found, **self._held_by(asked, trail)}

    def _changed(self, step: memory_snapshot.Look, buffers: List[memory_census.Held], found: Row) -> List[Target]:
        """*found* learns what *step* says is new -- the survivors by type, how many buffers and grown
        containers, and the bytes of it all; returned: what to ask "who holds this?" of."""
        cfg, unseen = self._cfg, set(map(id, step.loose))
        new = [held for held in buffers if id(held[3]) in unseen]
        weights = memory_snapshot.weigh(step.fresh)
        grown = self._grown(step, {id(held[3]) for held in buffers})
        kept = (sum(size for _, size in weights.values()) + sum(held[0] for held in new)) / MB
        found.update(python_mb=round(kept + sum(one[2] for one in grown), 2), survivors=len(step.fresh),
                     buffers=len(new), containers=len(grown),
                     types={name: count for name, (count, _) in list(weights.items())[:cfg.top_types]})
        return grown[:cfg.target_types] + self._buffers(new) + self._heaviest(step.fresh, weights)

    def _grown(self, step: memory_snapshot.Look, counted: Collection[int]) -> List[Target]:
        """Every container that grew, each with about what its new entries weigh (and its own table's
        share, unless it is itself new and weighed among the survivors): those that have grown
        ``min_growth_looks`` looks in a row first, then the heaviest. *counted*: the ids of the buffers
        the census weighed, which are not weighed again."""
        cfg, fresh = self._cfg, set(map(id, step.fresh))
        found: List[Target] = []
        for more, box, looks in step.grown:
            each = memory_snapshot.entry_bytes(box, cfg.sample_entries, id(box) not in fresh, counted)
            said = f" (+{more})" if looks < cfg.min_growth_looks else f" (+{more}, growing {looks} looks in a row)"
            found.append((box, said, more * each / MB, (more, looks)))
        return sorted(found, key=lambda one: (one[3][1] < cfg.min_growth_looks, -one[2], -one[3][0]))

    def _buffers(self, new: List[memory_census.Held]) -> List[Target]:
        """The largest new buffers of each kind; those asked about stand for all of their kind."""
        kinds: Dict[str, List[memory_census.Held]] = {}
        for held in sorted(new, key=lambda one: -one[0]):
            kinds.setdefault(held[1], []).append(held)
        found: List[Target] = []
        for held in kinds.values():
            asked, all_mb = held[:self._cfg.samples_per_type], sum(one[0] for one in held) / MB
            found += [(one[3], f" ({one[0] / MB:.1f} MB)", all_mb / len(asked), None) for one in asked]
        return found

    def _heaviest(self, fresh: List[Any], weights: Mapping[str, List[int]]) -> List[Target]:
        """Instances of the heaviest new types; those asked about stand for all of their type."""
        cfg = self._cfg
        names = [name for name in weights if name not in cfg.skip_types][:cfg.target_types]
        return [(thing, "", weights[name][1] / MB / len(things), None)
                for name, things in _sampled(fresh, names, cfg.samples_per_type).items() for thing in things]

    def _held_by(self, asked: List[Target], trail: Mapping[int, Any]) -> Row:
        """Who holds each target; how much of what was asked about has a holder with a name; and the
        containers that keep growing, by their holder."""
        cfg = self._cfg
        paths = memory_retainers.paths([one[0] for one in asked], cfg.limits, clock=self._clock, mine=asked,
                                       loose=trail)
        named = sum(one[2] for one, path in zip(asked, paths) if not path.startswith("("))
        growing = [{"held by": path, "grew": one[3][0], "looks": one[3][1], "mb": round(one[2], 2)}
                   for one, path in zip(asked, paths) if one[3] is not None and one[3][1] >= cfg.min_growth_looks]
        return {"retainers": dict(Counter(path + one[1] for one, path in zip(asked, paths))), "growing": growing,
                "asked_mb": round(sum(one[2] for one in asked), 2), "named_mb": round(named, 2)}

    def _split(self, row: Row) -> None:
        """What the block kept that no Python object accounts for; when that is the larger part and over
        the policy's bound a turn, the regions that grew are written beside it."""
        regions, then = self._regions(), self._regions_then
        self._regions_then = regions
        row.update(native_mb=None, escalated=False)
        if None in (row["held_mb"], row["python_mb"]):
            return
        row["native_mb"] = round(row["held_mb"] - row["python_mb"], 2)
        a_turn = row["native_mb"] / max(1, row["turns"])
        if row["native_mb"] > row["python_mb"] and a_turn > self._cfg.native_trigger_mb_per_turn:
            row.update(escalated=True, regions=region_growth(then, regions, self._cfg.top_types))

    # -- tier B: the tracer's window -----------------------------------------------------------------

    def _tier_b(self, look: Row, may_open: bool) -> Optional[Row]:
        """After a look: an open window ends; otherwise one opens when the look asks for it."""
        if self._window is not None:
            self._window.post_ms = look["cost_ms"] - self._window.spent_ms
            why = memory_tier_b.broken(self._cfg.tier_b, self._stalled(self._window.began), self._window.spent_ms)
            return self._end(TRIPPED if why else CLOSED, why)
        if not may_open:
            return None
        look["tier_b"] = memory_tier_b.refused(self._cfg.tier_b, look, self._opened, self._tripped)
        return None if look["tier_b"] else self._open()

    def _open(self) -> Row:
        """Tracing begins with an empty table: what a stack holds at the end was allocated in the window."""
        tracemalloc.start(self._cfg.tier_b.frame_depth)
        tracemalloc.clear_traces()
        self._window, self._opened = memory_tier_b.Window(self._clock(), self._cfg.tier_b.max_turns), self._opened + 1
        return self._said(self._window, OPENED, "")

    def _guard(self) -> None:
        """While the tracer is on: has the event loop been away too long? Then tracing stops at once."""
        if self._window is not None:
            why = memory_tier_b.broken(self._cfg.tier_b, self._stalled(self._window.began), self._window.spent_ms)
            if why:
                self._put(self._end(TRIPPED, why))

    def _end(self, state: str, why: str) -> Row:
        """The window is over: tracing stops first, then it is said. Tripped: no window opens again."""
        tracemalloc.stop()
        window, self._window, self._tripped = self._window, None, self._tripped or state == TRIPPED
        assert window is not None
        if state == TRIPPED:
            logger.warning("[MemoryAttribution] tier_b_tripped=true: %s", why)
        return self._said(window, state, why)

    def _said(self, window: memory_tier_b.Window, state: str, why: str) -> Row:
        """A window, as a row. Three times, kept apart: ``stall_ms`` the event loop's longest absence
        (what the user would feel), ``overhead_ms`` the worker's work with the tracer on (bounded), and
        ``post_ms`` the worker's work on the closing look after the tracer was stopped (off the loop)."""
        return {"kind": TRACE, "state": state, "t": round(time.time(), 3), "n": self._turns, "phase": self._phase,
                "turns": window.turns, "frame_depth": self._cfg.tier_b.frame_depth, "tier_b_tripped": state == TRIPPED,
                "why": why, "stall_ms": round(self._stalled(window.began)), "overhead_ms": round(window.spent_ms),
                "post_ms": round(window.post_ms)}


_armed: Optional[Recorder] = None


def _profile(folder: Path) -> str:
    try:
        return str(json.loads((folder / "run.json").read_text(encoding="utf-8")).get("profile") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def _marked(folder: Path) -> List[str]:
    """The phases the guide has marked in this run so far, in order."""
    from backend.core.turn_trace import ring_records

    return [str(row.get("phase")) for row in ring_records(folder / "phases.jsonl")]


def start_if_measured() -> str:
    """Arm it when this process is a measured run that asks for it, once; what was done, in words.
    NEVER raises."""
    global _armed
    from backend.core import measured_run, turn_trace
    from backend.hud import loop_sentinel

    try:
        folder = measured_run.folder()
        if folder is None:
            return "off (not a measured run)"
        if _armed is not None:
            return "already armed"
        cfg, profile = parse(measured_run.section(SECTION)), _profile(folder)
        if not armed_for(cfg, profile):
            return f"off ({measured_run.SECTION}.{SECTION}.enabled is false, and profile {profile!r} does not ask for it)"
        rows = measured_run.queue(NAME)
        assert rows is not None
        _armed = Recorder(cfg, rows.put, truth=os_truth(), regions=region_reader(cfg), phases=lambda: _marked(folder),
                          stalled=loop_sentinel.worst_stall_ms_since, settle=rows.flush)
        _armed.start()
        turn_trace.on_written(_armed.turn)
        rows.put({"kind": "armed", "profile": profile, "deep_every_turns": cfg.deep_every_turns,
                  "tier_b": dataclasses.asdict(cfg.tier_b),
                  "tier_b_needs_turns": memory_tier_b.turns_needed(cfg.tier_b, cfg.deep_every_turns)})
        return f"armed -> {rows.path}"
    except Exception as exc:  # noqa: BLE001 -- the run goes on unattributed, and says so
        logger.warning("[MemoryAttribution] NOT armed: %s: %s", type(exc).__name__, exc)
        return f"NOT armed: {type(exc).__name__}: {exc}"


def reset_for_tests() -> None:
    global _armed
    from backend.core import turn_trace

    if _armed is not None:
        _armed.close()
        if _armed.turn in turn_trace._WRITTEN:
            turn_trace._WRITTEN.remove(_armed.turn)
    _armed = None
    tracemalloc.stop()
