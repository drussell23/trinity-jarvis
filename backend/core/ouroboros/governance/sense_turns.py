"""sense_turns - each sense's line for a spoken turn, said the moment the turn settles (cockpit spec 18.1, slice 4b).

WHY
---
The cockpit draws a turn as one block: what was asked, then one ``⎿`` line
per sense that took part ("Sight  looked in 2.3s (usually 1.2s in
Calendar)"). Nothing said a sense's part of a turn: the kernel publishes the
turn's STRUCTURE (``turn_spine``: stages, milestones, looks, acts), and the
senses' own passes wait for their ledgers to go quiet (``senses.settle_s``),
far too late for a block drawn as the turn ends.

WHAT
----
A spine reader in O+V's process (:class:`SenseTurns`, held by the intake
layer like a sensor). On each ``turn.settled`` it says, for every sense the
policy declares a turn line for (``sense_turns.senses``, in the order of
``senses.declared``), one ``sense.turn`` event, published under the SENSE's
own name (so the cockpit's snake lights from a real sense event):

* ``said`` -- the sense took part: its line, the policy's ``says`` with the
  time it took. Stages are a sense's when their name is one it declares
  (``stages``; a name ending in "." is a family); its time is the span they
  cover. A milestone sense (``milestone``) reads when the turn reached it;
* ``ok`` -- the sense watches turns, and this one had nothing of it.

A sense the policy declares no turn line for is drawn by the cockpit as
having none ("Promise —"): every event says how many lines the turn has
(``of``), so the cockpit knows when the block is whole.

"Usually" is said only when the turn is a SURPRISE against the sense's own
history (``sense_baseline``: the sense's rule, its median, over the last
``recent_turns`` settled turns): per the app the turn acted in when enough
turns did, else over every turn. Never a constant.

Structure only: stage names, a milestone, an app's name (the one an action's
contract names as an app, ``runtime_task_orchestrator._app``), durations. The
words never come here. Reads the kernel's turn ledger (``turn_trace.records``)
on the reader's own thread; NEVER raises into the reader.
Python 3.9+.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from backend.core.ouroboros.governance import sense_baseline

logger = logging.getLogger("Ouroboros.SenseTurns")

SECTION = "sense_turns"
KIND = "sense.turn"
SETTLED = "turn.settled"
SAID, OK = "said", "ok"
#: The reader's saved position on the spine.
READER = "sense_turns"
#: The one placeholder a sense's ``says`` must carry: the time.
_TIME = "{t}"


@dataclass(frozen=True)
class Declared:
    """One sense's part of a turn: its stages or its milestone, and its words."""
    stages: Tuple[str, ...]
    milestone: str
    says: str


@dataclass(frozen=True)
class Policy:
    enabled: bool
    rule: sense_baseline.Rule
    recent_turns: int
    senses: Mapping[str, Declared]


def _declared(sid: str, spec: Any) -> Declared:
    if not isinstance(spec, Mapping):
        raise ValueError(f"{sid}: a map of stages or milestone, and says")
    stages = tuple(str(s).strip() for s in spec.get("stages") or () if str(s).strip())
    milestone = str(spec.get("milestone") or "").strip()
    says = str(spec.get("says") or "")
    if bool(stages) == bool(milestone):
        raise ValueError(f"{sid}: either stages or a milestone, not both or neither")
    if says.count(_TIME) != 1 or says.replace(_TIME, "").count("{") or not says.replace(_TIME, "").strip():
        raise ValueError(f"{sid}: says is words with one {_TIME} (the time)")
    return Declared(stages, milestone, says)


def _read(found: Mapping[str, Any]) -> Policy:
    enabled = found["enabled"]
    if not isinstance(enabled, bool):
        raise ValueError("enabled is true or false")
    rule = sense_baseline.Rule.of(found)
    recent = int(found["recent_turns"])
    if rule.slow_factor <= 1 or rule.slow_excess_s < 0 or rule.min_samples < 2 or recent < rule.min_samples:
        raise ValueError("slow_factor above 1, slow_excess_s 0 or more, 2 samples or more, recent_turns at least that")
    senses = found["senses"]
    if not isinstance(senses, Mapping) or not senses:
        raise ValueError("senses declares no sense's turn line")
    return Policy(enabled, rule, recent, {str(k): _declared(str(k), v) for k, v in senses.items()})


_said: set = set()


def policy() -> Optional[Policy]:
    """``sense_turns``, validated; None when it does not hold (said once). NEVER raises."""
    try:
        from backend.core import policy_file
        return _read(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001
        problem = f"{type(exc).__name__}: {exc}"
        if problem not in _said:
            _said.add(problem)
            logger.warning("[SenseTurns] %s does not hold (%s): no sense says its part of a turn", SECTION, problem)
        return None


# -- a sense's part of one turn ---------------------------------------------------------------------

def stages_of(turn: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """A turn's stages: ``stages`` on the spine, ``spans`` in the ledger (the same structure)."""
    found = turn.get("stages") if turn.get("stages") is not None else turn.get("spans")
    return [s for s in found or () if isinstance(s, Mapping)]


def owns(name: Any, declared: Sequence[str]) -> bool:
    """A stage named *name* is the sense's: one of its names, or of a family it declares ("hands.")."""
    name = str(name or "")
    return any(name == d or (d.endswith(".") and name.startswith(d)) for d in declared)


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 <= number < float("inf") else None            # NaN compares false: refused too


def took_ms(turn: Mapping[str, Any], declared: Declared) -> Optional[float]:
    """The sense's time in *turn*: when it reached its milestone, or the span
    its stages cover (first start to last end; nested stages count once).
    None when the turn had nothing of it."""
    if declared.milestone:
        return _number((turn.get("milestones") or {}).get(declared.milestone))
    spans = [(_number(s.get("start_ms")), _number(s.get("ms"))) for s in stages_of(turn)
             if owns(s.get("name"), declared.stages)]
    spans = [(start, start + ms) for start, ms in spans if start is not None and ms is not None]
    if not spans:
        return None
    return max(end for _, end in spans) - min(start for start, _ in spans)


def context(turn: Mapping[str, Any]) -> str:
    """The app the turn acted in: the first action that names one ("" when none did)."""
    return next((str(a["app"]) for a in turn.get("acts") or ()
                 if isinstance(a, Mapping) and str(a.get("app") or "").strip()), "")


def learned(turns: Iterable[Mapping[str, Any]], declared: Declared,
            min_samples: int) -> Dict[Any, sense_baseline.Usual]:
    """What is usual for the sense: per app (its name) and over every turn ("")."""
    def readings() -> Iterable[Tuple[str, Any]]:
        for turn in turns:
            ms = took_ms(turn, declared)
            if ms is not None:
                yield "", ms
                if context(turn):
                    yield context(turn), ms
    return sense_baseline.learn(readings(), min_samples)


def seconds(ms: float) -> str:
    return f"{ms / 1000.0:.1f}s"


def line(turn: Mapping[str, Any], declared: Declared, usual: Mapping[Any, sense_baseline.Usual],
         rule: sense_baseline.Rule) -> Tuple[str, str, bool]:
    """``(state, said, surprise)`` for one sense in *turn*: ``said`` with its
    line, "usually ..." only when slow by its *rule*; ``ok`` when the turn
    had nothing of it."""
    ms = took_ms(turn, declared)
    if ms is None:
        return OK, "", False
    said = declared.says.replace(_TIME, seconds(ms))
    app = context(turn)
    where = app if app in usual else ""
    if sense_baseline.excess_s(ms, usual.get(where), rule) is None:
        return SAID, said, False
    return SAID, f"{said} (usually {seconds(usual[where].median)}{' in ' + app if where else ''})", True


# -- on the spine -----------------------------------------------------------------------------------

def _order(found: Policy) -> List[str]:
    """The senses with a turn line, in the order the senses are declared."""
    from backend.core.ouroboros.governance import sense_registry
    declared = sense_registry.declared_ids()
    return [sid for sid in declared if sid in found.senses]


def lines(ref: str, turn: Mapping[str, Any], history: Sequence[Mapping[str, Any]],
          found: Policy) -> List[Dict[str, Any]]:
    """The ``sense.turn`` events for the settled turn *ref* (its *turn*
    structure; *history*: earlier settled turns, this one left out)."""
    earlier = [t for t in history if t.get("ref") != ref][-found.recent_turns:]
    order = _order(found)
    out = []
    for sid in order:
        declared = found.senses[sid]
        state, said, surprise = line(turn, declared, learned(earlier, declared, found.rule.min_samples), found.rule)
        out.append({"kind": KIND, "say": said or OK, "who": sid, "refs": [ref],
                    "data": {"sense": sid, "state": state, "surprise": surprise, "of": len(order)}})
    return out


def handle(events: Iterable[Mapping[str, Any]], *, history: Any = None, publish: Any = None) -> int:
    """Say every sense's line for each settled turn among *events*; how many
    lines were said. *history* (the kernel's turn ledger) is read once, and
    only when a turn settled. NEVER raises."""
    settled = [e for e in events if e.get("kind") == SETTLED and e.get("id")]
    found = policy() if settled else None
    if found is None or not found.enabled:
        return 0
    try:
        from backend.core import event_spine, turn_trace
        turns = (history or turn_trace.records)()
        send = publish or event_spine.publish
        said = 0
        for event in settled:
            for one in lines(str(event["id"]), event.get("data") or {}, turns, found):
                said += bool(send(one["kind"], one["say"], who=one["who"], refs=one["refs"], data=one["data"]))
        return said
    except Exception:  # noqa: BLE001 -- a turn without its lines, never a broken reader
        logger.debug("[SenseTurns] a turn's lines were not said", exc_info=True)
        return 0


class SenseTurns:
    """The spine reader, held by the intake layer as one of its sensors
    (started and stopped with them). It reads from where the ring stands
    when it starts: a turn that settled before O+V ran has no lines."""

    def __init__(self) -> None:
        self._follower: Any = None

    @staticmethod
    def _on_batch(batch: Any) -> None:
        handle(batch.events)

    @staticmethod
    def _open() -> Any:
        from backend.core import event_spine
        s = event_spine.settings()
        if s is None or policy() is None:
            return None
        folder = event_spine.directory()
        event_spine.save_position(folder, READER, event_spine.Ring(folder, s).last_seq())
        follower = event_spine.Follower(READER, SenseTurns._on_batch, s, folder)
        follower.start()
        return follower

    async def start(self) -> None:
        if self._follower is None:
            try:
                self._follower = await asyncio.to_thread(self._open)
            except Exception:  # noqa: BLE001
                logger.warning("[SenseTurns] not started: no sense says its part of a turn", exc_info=True)

    def stop(self) -> None:
        follower, self._follower = self._follower, None
        if follower is not None:
            follower.close()


__all__ = ["Declared", "KIND", "OK", "Policy", "SAID", "SECTION", "SenseTurns", "context", "handle", "learned",
           "line", "lines", "owns", "policy", "seconds", "stages_of", "took_ms"]
