"""
turn_kind - will these words take a while? Told on this Mac, before any model answers.

WHY
---
Until a model's first token arrives a spoken turn says nothing, and a short
acknowledgement ("On it.") closes that gap -- but only for a request that
will take a while: before the answer to "what time is it", or after "yes",
it is noise.

The first version of this module decided that from 62 example sentences its
author wrote into the code (2026-11-23). That was a guess about how the user
talks, frozen in a file.

WHAT
----
Nothing here is written by hand. The question is put to the shared
:class:`~backend.core.adaptive_exemplars.AdaptiveExemplarIndex`, fed from
what the system knows about itself and what really happened:

* **What a turn WAS** comes from its trace (``turn_trace``), not from its
  words: a turn is ``work`` when planning and steps -- the deep brain's
  calls and every ``step.*`` stage -- took at least as long as the
  acknowledgement's own window (``micro_ack.max_delay_s``); ``direct``
  when it was answered with less: a reply, a reflex done at once, "yes",
  "thanks". Measured, so a question that makes JARVIS look at the screen
  for seven seconds is work, and "remember that I like mocha" (0.2 s) is not.
* **Which turns are learned from** (:func:`label_of`, then the memory
  store's ``turn_hygiene``): only one that was answered; in which no stage
  failed, was declined or was skipped; that a model or a step actually
  answered (a turn a router cut short answers for nothing); that was not
  interrupted; and whose turn in memory was kept as heard, is settled, was
  not cut short and had no secret taken out of it. The words learned are
  memory's own scrubbed copy, without the wake phrase, and only their
  embedding is kept.
* **What the system declares**: every plannable action's contract (its
  summary, its arguments, its traits) is a definition. Its label is
  measured where it can be -- the usual length of that action's own steps
  in the traces -- and declared where it cannot: an action the
  conversational brain may not run itself goes through the planner, which
  alone outlasts the window; a reflex nobody has timed is taken at its word
  ("at once").

The index says "work" only at a margin it has EARNED on these turns (at
least ``turn_kind.target_precision`` right, each tested held out) and
otherwise abstains. With no turns it has earned nothing: it stays quiet.

LIFECYCLE
---------
:func:`warm` runs once, at boot, off the event loop: definitions (cached by
their text), the kept exemplars, a check that each one's turn may still be
learned from, and the traces written since (``voice_two_brain.warm``: only
where the two brains take turns and the acknowledgement is switched on). :func:`learn` takes each trace
as it is written (``turn_trace.on_written``). A live turn calls
:func:`takes_a_while`: one embedding on a worker thread and arithmetic in
RAM; before :func:`warm` has finished it answers "not known" at once.

NEVER raises.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import statistics
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.core.adaptive_exemplars import AdaptiveExemplarIndex, Decision, Definition, Exemplar

logger = logging.getLogger(__name__)

WORK, DIRECT = "work", "direct"
#: The stages of a trace that are work done FOR a request, as the trace names
#: them: the deep brain's calls and every step. (The conversational brain's
#: own call is the reply itself.)
_PLANNING, _STEP = "brain.deep", "step."
#: Traces waiting for their turn in memory to settle: at most this many.
_PENDING_MOST = 64


def _settings() -> Dict[str, Any]:
    """``turn_kind`` and the acknowledgement's window, from the policy file."""
    try:
        from backend.core import policy_file
        mine, ack = policy_file.section("turn_kind"), policy_file.section("micro_ack")
    except Exception:  # noqa: BLE001 -- the declared defaults
        mine, ack = {}, {}
    return {"target_precision": float(mine.get("target_precision", 0.95)),
            "half_life_s": float(mine.get("half_life_days", 30.0)) * 86400.0,
            "pool_per_label": int(mine.get("pool_per_label", 256)),
            "neighbours": int(mine.get("neighbours", 2)),
            "window_ms": float(ack.get("max_delay_s", 0.6)) * 1000.0}


# -- what a turn was ------------------------------------------------------------------------------
def step_times(record: Dict[str, Any]) -> Dict[str, List[float]]:
    """Each action that ran to its end in *record*, and how long each run took (ms)."""
    out: Dict[str, List[float]] = {}
    for span in record.get("spans") or ():
        name = str(span.get("name") or "")
        if name.startswith(_STEP) and span.get("status") == "ok":
            out.setdefault(name[len(_STEP):], []).append(float(span.get("ms") or 0.0))
    return out


def label_of(record: Dict[str, Any], window_ms: float) -> Tuple[Optional[str], str, Tuple[str, ...]]:
    """``(label, why, the actions it ran)`` for one written trace; label None
    when the turn is not one to learn from, and *why* says so."""
    spans = list(record.get("spans") or ())
    if record.get("outcome") != "answered":
        return None, f"it was {record.get('outcome') or 'not answered'}", ()
    if record.get("interruption"):
        return None, "it was interrupted", ()
    bad = next((s for s in spans if s.get("status") != "ok"), None)
    if bad is not None:
        return None, f"{bad.get('name')} failed, was declined or was skipped", ()
    steps = [s for s in spans if str(s.get("name") or "").startswith(_STEP)]
    if not steps and not any(str(k).endswith("_first_token") for k in (record.get("milestones") or {})):
        return None, "no model and no step answered it", ()
    work_ms = sum(float(s.get("ms") or 0.0) for s in spans
                  if str(s.get("name") or "") == _PLANNING or str(s.get("name") or "").startswith(_STEP))
    ran = tuple(sorted({str(s["name"])[len(_STEP):] for s in steps}))
    return (WORK if work_ms >= window_ms else DIRECT), f"{work_ms:.0f} ms of planning and steps", ran


def without_address(text: str) -> str:
    """*text* without the wake phrase it opens with ("hey jarvis, open ..."
    -> "open ..."): the longest of the assistant's own wake phrases
    (``wake_evidence.wake_phrases``) that starts within its first two words.
    The words themselves when that would leave nothing."""
    words = str(text or "").split()
    try:
        from backend.voice.asr_context import normalize_phrase
        from backend.voice.wake_evidence import wake_phrases

        phrases = sorted((p.split() for p in wake_phrases()), key=len, reverse=True)
        plain = [normalize_phrase(w) for w in words]
    except Exception:  # noqa: BLE001 -- no registry: nothing is taken off
        return " ".join(words)
    for start in (0, 1):
        for phrase in phrases:
            if phrase and plain[start:start + len(phrase)] == phrase:
                rest = words[start + len(phrase):]
                return " ".join(rest) if rest else " ".join(words)
    return " ".join(words)


# -- what the system declares ---------------------------------------------------------------------
_SENTENCE = re.compile(r"(?<=[.!?;:])\s+|\s+--\s+")


def definitions(typical_ms: Dict[str, float], window_ms: float) -> List[Definition]:
    """Every plannable action as a definition (module docstring). BLOCKING:
    reading the contracts imports the agents."""
    from backend.core import agent_bindings as bindings

    found: List[Definition] = []
    for name in sorted(bindings.plannable_actions()):
        resolved = bindings.resolve_action(name)
        contract, binding = resolved.contract, resolved.binding
        summary = " ".join(str(getattr(contract, "summary", "") or "").split())
        if contract is None or getattr(contract, "entry", False) or not summary:
            continue                                   # it declares nothing about what it does
        reflex = bool(getattr(contract, "reflex", False))
        arguments = getattr(contract, "arguments", {}) or {}
        slots = "; ".join(f"{k.replace('_', ' ')}: {' '.join(str((v or {}).get('description') or '').split())}".rstrip(": ")
                          for k, v in sorted(arguments.items()))
        texts = [s.strip() for s in _SENTENCE.split(summary) if len(s.split()) >= 3] or [summary]
        texts.append(f"{name.replace('_', ' ')}" + (f" ({slots})" if slots else ""))
        measured = typical_ms.get(name)
        label = ((WORK if measured >= window_ms else DIRECT) if measured is not None
                 else (DIRECT if reflex else WORK))
        traits = ["reflex" if reflex else "planned", "measured" if measured is not None else "declared"]
        if binding is not None:
            traits += [f"effect:{binding.effect_for(name)}", f"delivers:{binding.delivers or 'nothing'}"]
            if binding.opens_its_app:
                traits.append("opens_its_app")
        found.append(Definition(name, label, tuple(texts), tuple(traits)))
    return found


# -- the one index ---------------------------------------------------------------------------------
class _Learner:
    """The index, what it is still waiting to learn, and each action's usual time."""

    def __init__(self) -> None:
        self.index: Optional[AdaptiveExemplarIndex] = None
        self.window_ms = 600.0
        self.guard = threading.Lock()
        #: turn id -> (label, traits), until its turn in memory is settled.
        self.pending: "OrderedDict[str, Tuple[str, Tuple[str, ...]]]" = OrderedDict()
        #: action -> its step times seen (ms), the newest last.
        self.times: Dict[str, List[float]] = {}
        self.declared_as: Dict[str, str] = {}
        self.warmed = False
        #: Warming was tried and could not finish (:func:`warm_again`).
        self.failed = False

    def build(self) -> AdaptiveExemplarIndex:
        s = _settings()
        self.window_ms = s["window_ms"]
        return AdaptiveExemplarIndex("turn_kind", (WORK, DIRECT), pool_per_label=s["pool_per_label"],
                                     half_life_s=s["half_life_s"], neighbours=s["neighbours"],
                                     target_precision=s["target_precision"])

    def typical(self) -> Dict[str, float]:
        with self.guard:
            return {name: float(statistics.median(times)) for name, times in self.times.items() if times}

    def timed(self, record: Dict[str, Any]) -> None:
        with self.guard:
            for name, times in step_times(record).items():
                kept = self.times.setdefault(name, [])
                kept.extend(times)
                del kept[:-32]                          # its recent runs: an action's speed changes

    def redefine(self) -> bool:
        """Declare the actions again when one is new, gone, or now measured
        to be the other kind. BLOCKING. True when the definitions changed."""
        assert self.index is not None
        found = definitions(self.typical(), self.window_ms)
        declared = {d.key: d.label + "|" + "|".join(d.texts) for d in found}
        if declared == self.declared_as:
            return False
        self.index.define(found)
        self.declared_as = declared
        return True


_learner = _Learner()


def _trace_files() -> List[Path]:
    from backend.core import turn_trace
    path = turn_trace.trace_path()
    return [p for p in (path.with_name(path.name + ".1"), path) if p.exists()]


def _read_traces() -> List[Dict[str, Any]]:
    """Every trace still in the trace file's ring, oldest first. BLOCKING."""
    found: List[Dict[str, Any]] = []
    for path in _trace_files():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict) and record.get("turn_id"):
                        found.append(record)
        except OSError:
            logger.debug("[TurnKind] %s not read", path, exc_info=True)
    return found


async def _admit(candidates: Dict[str, Tuple[str, Tuple[str, ...]]]) -> Dict[str, str]:
    """Learn from each of these turns that memory vouches for. turn id ->
    what became of it: "learned", "wait" (not settled yet), or why not."""
    return await admit_into(_learner.index, candidates)


async def admit_into(index: Optional[AdaptiveExemplarIndex],
                     candidates: Dict[str, Tuple[str, Tuple[str, ...]]]) -> Dict[str, str]:
    """THE admission of a settled turn's words into an exemplar index (this
    module's, and any other built on the engine: ``core.spatial.router``):
    only a turn memory vouches for (``VoiceMemory.turn_hygiene``: kept as
    heard, settled, not cut short, no secret taken out), in memory's own
    scrubbed wording, without the words that only address JARVIS. turn id ->
    "learned", "wait" (not settled yet), or why not."""
    if index is None or not candidates:
        return {}
    from backend.core.voice_memory import get_voice_memory

    hygiene = await get_voice_memory().turn_hygiene(list(candidates))
    fate: Dict[str, str] = {}
    learned: List[Exemplar] = []
    for turn_id, (label, traits) in candidates.items():
        row = hygiene.get(turn_id)
        if row is None:
            fate[turn_id] = "wait"                       # its turn is not in memory yet
        elif not row["settled"]:
            fate[turn_id] = "wait"
        elif not row["clean"]:
            fate[turn_id] = row["why"]
        else:
            words = without_address(row["request"])
            if words.strip():
                learned.append(Exemplar(words, label, float(row["at"]), ref=turn_id, traits=traits))
                fate[turn_id] = "learned"
            else:
                fate[turn_id] = "no words"
    if learned:
        await asyncio.to_thread(lambda: (index.admit_many(learned), index.save()))
    return fate


async def relearn(index: AdaptiveExemplarIndex) -> None:
    """What *index* kept in another embedding space, learned again from the
    turns themselves, where memory still vouches for them: the index keeps no
    words. Raises when the embedder is not there; nothing kept is lost then."""
    if not index.orphans:
        return
    fate = await admit_into(index, dict(index.orphans))
    logger.info("[Exemplars:%s] the embedding model changed: %d of %d learned again", index.name,
                sum(1 for f in fate.values() if f == "learned"), len(fate))
    index.orphans = {}
    await asyncio.to_thread(index.save)


async def warm_again() -> None:
    """Warm after a warming that could not finish (no embedder then). One at a time. NEVER raises."""
    if _learner.failed:
        _learner.failed = False
        await warm()


async def _drop_unvouched(index: AdaptiveExemplarIndex) -> int:
    """What is kept is kept only while its turn may still be learned from. How many went."""
    from backend.core.voice_memory import get_voice_memory

    kept = sorted(index.refs())
    still = await get_voice_memory().turn_hygiene(kept) if kept else {}
    return await asyncio.to_thread(index.keep_only, lambda ref: bool(still.get(ref, {}).get("clean")))


async def _catch_up(learner: _Learner, index: AdaptiveExemplarIndex, records: List[Dict[str, Any]]) -> int:
    """The turns traced since the index was kept (and any never learned): the trace
    says what each was. They wait for the next turn's trace (:func:`learn`): by then
    the embedder is up, and a boot does not start it for them. An index with nothing
    in it learns now. How many it did."""
    known = index.refs()
    fresh: Dict[str, Tuple[str, Tuple[str, ...]]] = {}
    for record in records:
        label, _why, ran = label_of(record, learner.window_ms)
        if label is not None and str(record["turn_id"]) not in known:
            fresh[str(record["turn_id"])] = (label, ran)
    if known:
        learner.pending.update(list(fresh.items())[-_PENDING_MOST:])
        return 0
    return sum(1 for f in (await _admit(fresh)).values() if f == "learned")


async def warm() -> bool:
    """Make the index ready (module docstring, LIFECYCLE). Off the event
    loop; once per process. NEVER raises; False when it could not."""
    learner = _learner
    if learner.warmed:
        return True
    try:
        from backend.core import turn_trace

        index = learner.index = learner.build()
        records = await asyncio.to_thread(_read_traces)
        for record in records:
            learner.timed(record)
        await asyncio.to_thread(lambda: (learner.redefine(), index.load()))
        await relearn(index)
        gone = await _drop_unvouched(index)
        learned = await _catch_up(learner, index, records)
        await asyncio.to_thread(index.save)
        turn_trace.on_written(_on_trace)
        learner.warmed = True
        standing = index.standing()
        logger.info("[TurnKind] ready: %s said, %s declared; %d learned now, %d wait, %d dropped; margin needed %s "
                    "(best precision shown %s of %.0f%% wanted)", standing["said"], standing["declared"],
                    learned, len(learner.pending), gone, standing["margin_needed"],
                    standing["best_precision_shown"], index.target_precision * 100)
        return True
    except Exception:  # noqa: BLE001 -- not known is an answer: nothing is acknowledged
        learner.failed = True
        logger.warning("[TurnKind] not ready: a turn's kind is not known before its answer", exc_info=True)
        return False


def _on_trace(record: Dict[str, Any]) -> None:
    """A trace was written (on the event loop): learned from in its own task."""
    try:
        task = asyncio.ensure_future(learn(record))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
    except RuntimeError:
        pass


async def learn(record: Dict[str, Any]) -> str:
    """Take one written trace: its steps' times, and -- when it is a turn to
    learn from, and memory vouches for it -- its words as an exemplar. What
    became of it. NEVER raises."""
    learner = _learner
    try:
        if learner.index is None or not learner.warmed:
            return "not ready"
        learner.timed(record)
        turn_id = str(record.get("turn_id") or "")
        label, why, ran = label_of(record, learner.window_ms)
        if label is not None and turn_id:
            learner.pending[turn_id] = (label, ran)
            while len(learner.pending) > _PENDING_MOST:
                learner.pending.popitem(last=False)
        fate = await _admit(dict(learner.pending))
        for done in [t for t, f in fate.items() if f != "wait"]:
            learner.pending.pop(done, None)
        await asyncio.to_thread(learner.redefine)
        return fate.get(turn_id, why) if label is not None else why
    except Exception:  # noqa: BLE001
        logger.debug("[TurnKind] a trace was not learned from", exc_info=True)
        return "failed"


async def takes_a_while(text: str) -> Decision:
    """Will *text* take a while (:data:`WORK`)? ``yes`` only at a margin the
    index has earned; before :func:`warm`, "not known" at once."""
    index = _learner.index
    if index is None or not _learner.warmed:
        return Decision(False, WORK, "not ready yet")
    return await index.classify(without_address(text), WORK)


def standing() -> Dict[str, Any]:
    index = _learner.index
    return index.standing() if index is not None else {"loaded": False}


def reset_for_tests() -> None:
    global _learner
    _learner = _Learner()


__all__ = ["DIRECT", "WORK", "definitions", "label_of", "learn", "standing", "step_times", "takes_a_while",
           "warm", "without_address"]
