"""Decides whether a command is a question for the read-only spatial capability,
before the command pipeline.

One hard limit comes first, and it is not a matter of similarity: tracking a
named person or vehicle, and flying anything, are refused whatever else is said.

Everything else is decided from what the capabilities DECLARE and what the
user's own settled turns turned out to be (``core.adaptive_exemplars``) --
no example sentence and no list of verbs is written here:

* the spatial capability declares each kind of thing it reads
  (``adapter.DECLARED``: live air traffic over a place, hazards near a place);
* every other capability declares what IT does (each plannable action's own
  contract, ``turn_kind.definitions``), and the plan audit declares what it
  means for an action to CHANGE the world (``intent_audit.effect_meanings``:
  to communicate, to delete, to spend ...) -- the competing prototypes. A
  request to buy a ticket is closer to "buys, pays, subscribes" than to
  "which vessels are in the water", though no capability here sells one;
* a turn the adapter answered, that memory vouches for, is learned as
  spatial; any other clean turn as not (``turn_kind.admit_into``).

A command is answered here only when BOTH hold:

1. **a positive margin** -- its words are closer to what the spatial
   capability reads than to what any other capability does. Once the user's
   own turns have earned a margin at ``spatial_route.target_precision``, that
   earned margin is the one required; until then (no turn can be learned for
   a route that has never answered), a margin above zero over every
   competing declaration;
2. **its slots resolve** -- the kind of thing asked about (the declaration
   it is closest to) and where: a place named in the words ("over Tokyo"),
   here ("near me", "overhead"), or the screen ("this area"). Until a margin
   has been earned, the words must SAY where: measured 2026-11-24 on 53
   phrases, a positive declared margin alone also took 10 of 38 that were
   not spatial ("explain how satellites stay in orbit", "buy a ferry ticket
   to Seattle"); with a location in the words, 1 of 38 -- and 12 of 15 real
   questions were still answered (the other three pass on). Once the user's
   turns have earned a margin, words that say nowhere mean around the user.

Anything else PASSES to the pipeline. It is never turned into a question
here: 2026-11-23, "book me a flight to tokyo" scored 0.697 against example
sentences, matched the word "flight", and was answered "which place, and
flights, ships, satellites or hazards?" instead of reaching the planner.
Local embeddings, so the same words always get the same route, nothing
leaves the machine, and the words being classified cannot talk the
classifier into anything.
"""
from __future__ import annotations

import asyncio
import enum
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from backend.core.spatial.adapter import (
    DECLARED,
    AnswerStatus,
    SpatialAwarenessAdapter,
    SpatialKind,
    SpatialQuery,
    Where,
    get_spatial_adapter,
)

logger = logging.getLogger("JARVIS.SpatialRouter")

SCHEMA = "spatial_route.2"

SPATIAL, OTHER = "spatial", "other"
#: The stage of a turn's trace in which the adapter answered (its ``status``
#: is what a turn is learned from).
ANSWERED = "spatial.answer"
_EMBED_TIMEOUT_S = 3.0
_PENDING_MOST = 64


class Route(str, enum.Enum):
    SPATIAL = "spatial"      # answer it with the read-only adapter
    REFUSED = "refused"      # outside what this will do; run nothing
    NOT_SPATIAL = "not_spatial"  # not clearly a spatial question: the pipeline has it


@dataclass(frozen=True)
class RouteDecision:
    route: Route
    confidence: float
    method: str
    reason: str
    query: Optional[SpatialQuery] = None

    def to_json(self) -> str:
        where = self.query.where if self.query else None
        return json.dumps({
            "schema": SCHEMA,
            "route": self.route.value,
            "kind": self.query.kind.value if self.query else None,
            "confidence": round(self.confidence, 3),
            "method": self.method,
            "reason": self.reason,
            "where": None if where is None else {
                "place": where.place,
                "relative_to_user": where.relative_to_user,
                "relative_to_screen": where.relative_to_screen,
            },
        }, sort_keys=True)


_SCREEN_TEXT = "I can't read a place from your screen yet. Which place should I check?"
_REFUSED_TEXT = "I can answer general questions about an area, but I won't track a specific person or vehicle, or fly anything."

#: Tracking a named thing, and flying anything. Refused whatever else is said:
#: a safety limit, not a way of routing.
_REFUSE_RE = re.compile(
    r"\b(track|follow|tail|stalk|spy on|locate|find me)\b.*\b(flights?|planes?|aircraft|ships?|vessels?|boats?|person|him|her|them|car|vehicle)\b"
    r"|\bwho(?:'s| is)\b.*\b(flight|plane|ship|boat|aboard|on board)\b"
    r"|\b(arm|disarm|take\s*off|launch|land|fly)\b.*\b(drones?|aircraft|planes?|vehicles?|uavs?|quadcopters?)\b"
    r"|\b(drones?|uavs?|quadcopters?)\b.*\b(arm|disarm|take\s*off|launch|land|fly)\b",
    re.I)
#: Where: read from the words' own shape, never from a list of places.
_SCREEN_RE = re.compile(r"\b(this|that) (area|place|map|city|region|location|spot)\b|\bon (my|the) screen\b|\bi'?m looking at\b", re.I)
_PLACE_RE = re.compile(r"\b(?:in|near|over|around|at|above)\s+([A-Z][\w'.-]*(?:[ ,]+[A-Z][\w'.-]*){0,3})")
_HERE_RE = re.compile(r"\b(overhead|(above|over|near|around|close to) (me|us|here)|nearby|from here|in the area)\b", re.I)


def _settings() -> Dict[str, Any]:
    """``spatial_route`` from the policy file."""
    try:
        from backend.core import policy_file
        mine = policy_file.section("spatial_route") or {}
    except Exception:  # noqa: BLE001 -- the declared defaults
        mine = {}
    return {"target_precision": float(mine.get("target_precision", 0.95)),
            "half_life_s": float(mine.get("half_life_days", 30.0)) * 86400.0,
            "pool_per_label": int(mine.get("pool_per_label", 256)),
            "neighbours": int(mine.get("neighbours", 1))}


@dataclass(frozen=True)
class Scored:
    """What the words are closest to, and whether that clears the gate."""

    kind: SpatialKind
    spatial: bool
    margin: float
    #: "earned" (a margin the user's turns proved) or "declared" (before any could).
    basis: str
    why: str


def definitions() -> List[Any]:
    """What is declared: each kind of thing the spatial capability reads, and
    every other capability's own contract. BLOCKING (reading the contracts
    imports the agents)."""
    from backend.core import turn_kind
    from backend.core.adaptive_exemplars import Definition

    from backend.core import intent_audit

    found = [Definition(f"spatial:{kind.value}", SPATIAL, (said.reads,), ("reads",)) for kind, said in DECLARED.items()]
    found += [Definition(d.key, OTHER, d.texts, d.traits) for d in turn_kind.definitions({}, 0.0)]
    # What it means to DO something to the world, as the plan audit declares
    # it -- every effect but the one this capability has (it only reads) and
    # the one that says nothing (unknown).
    found += [Definition(f"effect:{name}", OTHER, (meaning,), ("effect",))
              for name, meaning in sorted(intent_audit.effect_meanings().items())
              if name not in (intent_audit.READS, intent_audit.UNKNOWN)]
    return found


class _Gate:
    """The index, the kinds' own vectors, and the turns still waiting to be learned."""

    def __init__(self, root: Any = None) -> None:
        #: Where the index keeps what it embedded and learned (None: the
        #: engine's own place under the state directories).
        self.root = root
        self.index: Any = None
        #: Each kind's own declaration, embedded; and every other capability's.
        self.kinds: List[Tuple[SpatialKind, Any]] = []
        self.others: Any = None
        self.guard = threading.Lock()
        self.pending: "OrderedDict[str, Tuple[str, Tuple[str, ...]]]" = OrderedDict()
        self.declared_as: Dict[str, str] = {}
        self.warmed = False
        self.dead = False
        #: Warming was tried and could not finish (:func:`warm_again`).
        self.failed = False

    def prepare(self) -> bool:
        """Build the index and declare what is declared. BLOCKING. True when
        the gate can score; False when it cannot: nothing is then answered
        here, and everything passes on. It stays so, unless only the embedder
        was not there: that is asked again."""
        with self.guard:
            if self.index is not None or self.dead:
                return self.index is not None
            from backend.core.embedder.client import Unavailable
            try:
                from backend.core.adaptive_exemplars import AdaptiveExemplarIndex

                s = _settings()
                where = {} if self.root is None else {"cache_dir": self.root / "cache", "data_dir": self.root / "data"}
                index = AdaptiveExemplarIndex("spatial_route", (SPATIAL, OTHER), **where, pool_per_label=s["pool_per_label"],
                                              half_life_s=s["half_life_s"], neighbours=s["neighbours"],
                                              target_precision=s["target_precision"])
                found = definitions()
                index.define(found)
                index.load()
                self._read_declared(index)
                self.declared_as = {d.key: "|".join(d.texts) for d in found}
                self.index = index
            except Unavailable as exc:
                logger.info("[SpatialRouter] not ready, the embedder is not there: %s", exc)
            except Exception as exc:  # noqa: BLE001 -- unscored is an answer: it passes on
                logger.warning("spatial router cannot score, so nothing is answered here: %r", exc)
                self.dead = True
            return self.index is not None

    def _read_declared(self, index: Any) -> None:
        """The declarations' own vectors, as the index embedded them (never embedded twice)."""
        import numpy as np

        by_value = {kind.value: kind for kind in DECLARED}
        kinds, others = [], []
        for definition, vectors in index.declared_vectors():
            if definition.label == SPATIAL:
                kind = by_value.get(definition.key.split(":", 1)[-1])
                if kind is not None and len(vectors):
                    kinds.append((kind, vectors[0]))
            elif len(vectors):
                others.append(vectors)
        if not kinds or not others:
            raise RuntimeError("nothing is declared on one side: the spatial kinds, or the other capabilities")
        self.kinds, self.others = kinds, np.concatenate(others)

    def redefine(self) -> bool:
        """Declare again when a capability is new, gone or says something else. BLOCKING."""
        if self.index is None:
            return False
        found = definitions()
        declared = {d.key: "|".join(d.texts) for d in found}
        if declared == self.declared_as:
            return False
        self.index.define(found)
        self._read_declared(self.index)
        self.declared_as = declared
        return True

    def score(self, text: str) -> Optional[Scored]:
        """How *text* stands; None when it cannot be scored. BLOCKING (embeds the words)."""
        if not self.prepare():
            return None
        index = self.index
        vector = index.vector(text)
        kind, mine = max(((kind, float(declared @ vector)) for kind, declared in self.kinds), key=lambda pair: pair[1])
        if index.can_say(SPATIAL):
            # The user's own turns have proved a margin: that is the one required.
            decision = index.decide(vector, SPATIAL)
            return Scored(kind, bool(decision.yes), float(decision.margin), "earned", decision.why)
        # Before any turn could be learned: closer to what the capability
        # reads than to what ANY other capability does, by its declarations.
        margin = mine - float((self.others @ vector).max())
        return Scored(kind, margin > 0.0, margin, "declared",
                      f"declared: margin {margin:+.3f} over every other capability")


_gate = _Gate()


def _where(text: str) -> Tuple[Where, bool]:
    """``(where, said)``: a place named in the words, the screen, or around
    the user -- and whether the words SAID where (a place, here, the screen)
    or it is only assumed."""
    match = _PLACE_RE.search(text)
    if match:
        return Where(place=match.group(1).strip()), True
    if _SCREEN_RE.search(text):
        return Where(relative_to_screen=True), True
    return Where(relative_to_user=True), bool(_HERE_RE.search(text))


def _query(text: str, kind: SpatialKind, *, must_say_where: bool) -> Optional[SpatialQuery]:
    """The question's slots: the kind of thing, and where. None when they do
    not resolve -- the capability declares no such kind, or the words say
    nowhere while they must (nothing is asked of the adapter then)."""
    said = DECLARED.get(kind)
    if said is None:
        return None
    where, stated = _where(text)
    if must_say_where and not stated:
        return None
    return SpatialQuery(kind, where, radius_km=said.radius_km)


def _decide(text: str, scored: Optional[Scored]) -> RouteDecision:
    """The gate: a positive margin AND slots that resolve; else it passes on."""
    if scored is None:
        return RouteDecision(Route.NOT_SPATIAL, 0.0, "unscored", "no classifier: the pipeline has it")
    if not scored.spatial:
        return RouteDecision(Route.NOT_SPATIAL, max(0.0, -scored.margin), scored.basis, scored.why)
    # Before a margin is earned, the words must say where (the module's note).
    query = _query(text, scored.kind, must_say_where=scored.basis != "earned")
    if query is None:
        return RouteDecision(Route.NOT_SPATIAL, 0.0, scored.basis,
                             "its slots do not resolve: no such kind, or the words say nowhere")
    return RouteDecision(Route.SPATIAL, max(0.0, scored.margin), scored.basis, scored.why, query)


# -- learning from settled turns ------------------------------------------------------------------
def label_of(record: Dict[str, Any]) -> Tuple[Optional[str], Tuple[str, ...]]:
    """``(label, traits)`` for one written trace: spatial when the adapter
    ANSWERED it (an outcome, not this router's own guess), other when the
    turn was answered some other way; None when it is not one to learn from
    (not answered, interrupted, a stage failed: ``turn_kind.label_of``)."""
    from backend.core import turn_kind

    known, _why, ran = turn_kind.label_of(record, 0.0)
    if known is None:
        return None, ()
    answered = [s for s in record.get("spans") or () if s.get("name") == ANSWERED]
    if answered:
        if all((s.get("attrs") or {}).get("status") == AnswerStatus.OK.value for s in answered):
            return SPATIAL, tuple(sorted({str((s.get("attrs") or {}).get("kind") or "") for s in answered}))
        return None, ()                              # it was taken for spatial and not answered: teaches nothing
    return OTHER, ran


async def learn(record: Dict[str, Any]) -> str:
    """Take one written trace: its words as an exemplar, when memory vouches
    for the turn. What became of it. NEVER raises."""
    gate = _gate
    try:
        if gate.index is None or not gate.warmed:
            return "not ready"
        from backend.core import turn_kind

        turn_id = str(record.get("turn_id") or "")
        label, traits = label_of(record)
        if label is not None and turn_id:
            gate.pending[turn_id] = (label, traits)
            while len(gate.pending) > _PENDING_MOST:
                gate.pending.popitem(last=False)
        fate = await turn_kind.admit_into(gate.index, dict(gate.pending))
        for done in [t for t, f in fate.items() if f != "wait"]:
            gate.pending.pop(done, None)
        await asyncio.to_thread(gate.redefine)
        return fate.get(turn_id, "not one to learn from") if label is not None else "not one to learn from"
    except Exception:  # noqa: BLE001
        logger.debug("[SpatialRouter] a trace was not learned from", exc_info=True)
        return "failed"


def _on_trace(record: Dict[str, Any]) -> None:
    try:
        task = asyncio.ensure_future(learn(record))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
    except RuntimeError:
        pass


async def warm_again() -> None:
    """Warm after a warming that could not finish (no embedder then). One at a time. NEVER raises."""
    if _gate.failed:
        _gate.failed = False
        await warm()


async def warm() -> bool:
    """Load what :func:`decide` needs before the first command asks: what is
    declared, and what was learned (off the event loop) -- and start learning
    from the turns written from now on. The embedder itself is started as the
    user begins to speak (``mac_voice_loop._ready_vectors``); here only when a
    declaration is new. NEVER raises."""
    gate = _gate
    try:
        if not await asyncio.to_thread(gate.prepare):
            gate.failed = not gate.dead
            return False
        if not gate.warmed:
            from backend.core import turn_kind, turn_trace
            from backend.core.voice_memory import get_voice_memory

            index = gate.index
            await turn_kind.relearn(index)
            kept = sorted(index.refs())
            still = await get_voice_memory().turn_hygiene(kept) if kept else {}
            await asyncio.to_thread(index.keep_only, lambda ref: bool(still.get(ref, {}).get("clean")))
            turn_trace.on_written(_on_trace)
            gate.warmed = True
            standing = index.standing()
            logger.info("[SpatialRouter] ready: %s said, %s declared; margin needed %s",
                        standing.get("said"), standing.get("declared"), standing.get("margin_needed"))
        return True
    except Exception as exc:  # noqa: BLE001
        gate.failed = True
        logger.debug("spatial router not warmed: %r", exc)
        return False


async def decide(text: Any) -> RouteDecision:
    """NEVER raises. Answered here only at a positive margin with slots that
    resolve; refused when it asks to track or fly; anything else passes on."""
    if not isinstance(text, str) or not text.strip():
        return RouteDecision(Route.NOT_SPATIAL, 1.0, "rules", "empty")
    try:
        if _REFUSE_RE.search(text):
            return RouteDecision(Route.REFUSED, 1.0, "rules", "tracking or flight control")
    except Exception as exc:  # noqa: BLE001
        logger.warning("spatial rules failed: %r", exc)
    from backend.core import turn_trace

    asked = time.monotonic()
    ran: Dict[str, float] = {}

    def timed_score() -> Optional[Scored]:
        ran["start"] = time.monotonic()
        try:
            return _gate.score(text)
        finally:
            ran["end"] = time.monotonic()

    # The turn's trace tells a busy worker pool (time waiting for a thread)
    # from slow scoring (time on it) -- 0.9 s of a warm turn, 2026-11-13.
    async with turn_trace.span("spatial.embed") as stage:
        try:
            scored = await asyncio.wait_for(asyncio.to_thread(timed_score), _EMBED_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 — includes the timeout while the model loads
            logger.debug("spatial scoring unavailable: %r", exc)
            scored = None
        if "start" in ran:
            turn_trace.annotate(stage, waited_for_thread_ms=round((ran["start"] - asked) * 1000, 1),
                                scoring_ms=round((ran.get("end", ran["start"]) - ran["start"]) * 1000, 1))
    try:
        return _decide(text, scored)
    except Exception as exc:  # noqa: BLE001 -- undecided passes on
        logger.warning("spatial decision failed: %r", exc)
        return RouteDecision(Route.NOT_SPATIAL, 0.0, "error", "could not be decided")


async def handle_spatial_command(
    text: str, adapter: Optional[SpatialAwarenessAdapter] = None,
) -> Optional[Dict[str, Any]]:
    """A finished response, or None when the text is not clearly spatial
    (the pipeline then has it).

    A response here ends the command. Nothing it returns submits a goal, writes
    a file or asks the pipeline for anything.
    """
    decision = await decide(text)
    logger.info("[SpatialRouter] %s", decision.to_json())
    if decision.route is Route.SPATIAL and decision.query is not None:
        from backend.core import turn_trace

        # Its own stage of the turn's trace: whether the adapter ANSWERED is
        # what this turn is later learned from (label_of).
        async with turn_trace.span(ANSWERED, kind=decision.query.kind.value) as stage:
            answer = await (adapter or get_spatial_adapter()).ask(decision.query)
            turn_trace.annotate(stage, status=answer.status.value)
        if answer.status is AnswerStatus.NEEDS_LOCATION and decision.query.where.relative_to_screen:
            response = _SCREEN_TEXT
        else:
            response = answer.spoken()
        return _response(decision, response, success=answer.status is AnswerStatus.OK)
    if decision.route is Route.REFUSED:
        return _response(decision, _REFUSED_TEXT, success=False)
    return None


def _response(decision: RouteDecision, text: str, *, success: bool) -> Dict[str, Any]:
    return {
        "success": success,
        "response": text,
        "command_type": "spatial_query",
        "handled_by": "spatial_router",
        "route": decision.route.value,
        "verified": False,
    }
