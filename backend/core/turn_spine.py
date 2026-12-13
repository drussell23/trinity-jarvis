"""turn_spine - a spoken turn's structure, said on the event spine as it happens.

WHY
---
Every sense keeps its own ledger, and a spoken turn was three different ids in
them (``turn_trace``'s command id, the hearing outcomes' utterance id, the
promise audit's memory rows) and none at all in the hands' and Sight's. The
cockpit could not show a turn as it happened, nor join what each sense saw of
it (cockpit spec section 18.1, root causes 1 and 3).

WHAT
----
Each turn ``turn_trace`` opens gets ONE identifier, ``v-N``, from the spine's
shared counter (:func:`allocate`), and its structure is published as it
happens, by the kernel, on the one stream every reader follows:

* ``turn.opened`` -- the turn began (its ids, never its words);
* ``turn.milestone`` -- a moment the turn reached (first sound, a brain's first token);
* ``turn.look`` / ``turn.act`` -- a look at the screen, an action carried out
  (exactly what ``turn_trace.looked`` / ``acted`` record: names, a closed reason, flags, numbers);
* ``turn.settled`` -- the turn's structure when its record is written
  (:func:`settled_data`): what ``turn_trace.structure`` lets a sense read, without
  the code locations, trimmed to the spine's ``event_max_bytes`` by a stated rule.

The ``v-N`` is also remembered by the turn's own id and by its words' id
(bounded: the policy's ``event_spine.turn_refs_max``), so a ledger written
after the turn ended -- a hearing outcome, a continued turn -- still names it
(:func:`recall`).

Never the words, audio, a stage's attributes, what was heard of a reply or
left unsaid: a turn's events are its shape. Publishing costs the turn an
enqueue (``event_spine.publish``); an identifier is a pop
(``event_spine.new_id_now``) and never a file -- an empty block means this
turn goes unnamed on the stream, said at debug. NOTHING here raises into a
turn. Python 3.9+.
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

FAMILY = "turn"
OPENED, MILESTONE, LOOK, ACT, SETTLED = "turn.opened", "turn.milestone", "turn.look", "turn.act", "turn.settled"

_REFS: "OrderedDict[Tuple[str, str], str]" = OrderedDict()
_REFS_LOCK = threading.Lock()


def _spine() -> Any:
    from backend.core import event_spine
    return event_spine


def allocate() -> Optional[str]:
    """A fresh ``v-N``: a pop of an identifier already reserved, never a
    wait. None when this process has no spine or its block is empty. NEVER raises."""
    try:
        return _spine().new_id_now(FAMILY)
    except Exception:  # noqa: BLE001
        return None


def _bound() -> int:
    attached = _spine().spine()
    return attached.s.turn_refs_max if attached is not None else 0


def remember(ref: Optional[str], *, turn_id: str = "", utterance: str = "") -> None:
    """*ref* is the turn named *turn_id*, answering the words *utterance*:
    remembered, the oldest forgotten past the policy's bound. NEVER raises."""
    if not ref:
        return
    try:
        bound = _bound()
        with _REFS_LOCK:
            for key in (("turn", str(turn_id)), ("words", str(utterance))):
                if key[1]:
                    _REFS[key] = ref
                    _REFS.move_to_end(key)
            while len(_REFS) > bound:
                _REFS.popitem(last=False)
    except Exception:  # noqa: BLE001
        logger.debug("[TurnSpine] a turn's identifier was not remembered", exc_info=True)


def recall(*, turn_id: str = "", utterance: str = "") -> Optional[str]:
    """The ``v-N`` of the turn named *turn_id*, or of the one answering the
    words *utterance*; None when not known (never seen, or forgotten). NEVER raises."""
    with _REFS_LOCK:
        if turn_id and ("turn", str(turn_id)) in _REFS:
            return _REFS[("turn", str(turn_id))]
        return _REFS.get(("words", str(utterance))) if utterance else None


def is_ref(value: Any) -> bool:
    """True when *value* is written as a turn's identifier (``v-N``)."""
    try:
        event_spine = _spine()
        return event_spine.is_id(value) and str(value).startswith(event_spine.ID_PREFIX[FAMILY] + "-")
    except Exception:  # noqa: BLE001
        return False


#: :func:`stamp`'s default: the turn running in the caller's context.
AMBIENT: Any = object()


def stamp(turn: Any = AMBIENT) -> Optional[str]:
    """The ``v-N`` a sense's ledger stamps on what it keeps: *turn* when it is
    written as one, else None; by default the turn running in this context
    (``turn_trace.current_ref``). A caller about to cross into a thread pool
    that does not carry the context (``run_in_executor``) stamps BEFORE it
    crosses. NEVER raises."""
    try:
        if turn is AMBIENT:
            from backend.core import turn_trace
            turn = turn_trace.current_ref()
        return str(turn) if is_ref(turn) else None
    except Exception:  # noqa: BLE001
        return None


def publish(ref: Optional[str], kind: str, say: str, data: Optional[Mapping[str, Any]] = None) -> bool:
    """One of a turn's events, when the turn has a ``v-N``. An enqueue; False
    when nothing was published. NEVER raises."""
    if not ref:
        return False
    try:
        return bool(_spine().publish(kind, say, id=ref, data=dict(data) if data else None))
    except Exception:  # noqa: BLE001
        logger.debug("[TurnSpine] %s not published", kind, exc_info=True)
        return False


def _seconds(ms: Any) -> str:
    try:
        return f"{float(ms) / 1000.0:.1f}s"
    except (TypeError, ValueError):
        return "?"


def opened(ref: Optional[str], *, turn_id: str, utterance: str, session: str) -> bool:
    """The turn began: its ids, never its words."""
    return publish(ref, OPENED, "a spoken turn began",
                   {"turn_id": str(turn_id), "utterance": str(utterance), "session": str(session)})


def milestone(ref: Optional[str], name: str, at_ms: float) -> bool:
    return publish(ref, MILESTONE, f"{name} at {_seconds(at_ms)}", {"name": str(name), "at_ms": at_ms})


def look(ref: Optional[str], seen: Mapping[str, Any]) -> bool:
    """A look ``turn_trace.looked`` recorded (structure only, by its own contract)."""
    said = "answered" if seen.get("ok") else f"not answered ({seen.get('failure', 'error')})"
    return publish(ref, LOOK, f"looked at the screen for {seen.get('caller')}: {seen.get('reason')}, {said}",
                   seen)


def act(ref: Optional[str], done: Mapping[str, Any]) -> bool:
    """An action ``turn_trace.acted`` recorded (a capability's name, the app it acted in, two flags)."""
    return publish(ref, ACT, f"{done.get('action')} {'done' if done.get('ok') else 'failed'}", done)


def _stages(shape: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """A turn's stages as the settled event carries them: what ``turn_trace``
    calls a stage's structure (enough to draw and nest its timeline), without
    the code that opened it -- that stays in the trace file."""
    from backend.core import turn_trace
    return [{k: s.get(k) for k in turn_trace._STAGE_STRUCTURE} for s in shape.get("spans") or ()
            if isinstance(s, Mapping)]


def settled_data(record: Mapping[str, Any], *, continues: Optional[str] = None) -> Dict[str, Any]:
    """What the settled event carries of a written turn *record*: its
    structure as a sense reads it (``turn_trace.structure``) -- stages,
    milestones, outcome, unnamed stretches, what was late and where it was
    parked, looks and acts -- with each stage's code location left in the file,
    and of an interruption only how and when (never what was heard or unsaid).
    *continues*: the ``v-N`` of the turn this one goes on from."""
    from backend.core import turn_trace
    shape = turn_trace.structure(record)
    cut = record.get("interruption") or {}
    data: Dict[str, Any] = {k: shape[k] for k in ("turn_id", "utterance", "session", "outcome", "milestones",
                                                  "unattributed", "late", "looks", "acts")}
    data["stages"] = _stages(shape)
    if isinstance(cut, Mapping) and cut:
        data["interrupted"] = {"kind": str(cut.get("kind", "")), "at_ms": cut.get("at_ms")}
    if continues:
        data["continues"] = continues
    return data


def _trimmed(data: Mapping[str, Any], drop: int) -> Dict[str, Any]:
    """*data* without its *drop* shortest stages (ties: the later first),
    saying how many went (``stages_dropped``)."""
    stages = list(data.get("stages") or ())
    if drop <= 0:
        return dict(data)
    order = sorted(range(len(stages)), key=lambda i: (stages[i].get("ms") or 0.0, -i))
    gone = set(order[:drop])
    return dict(data, stages=[s for i, s in enumerate(stages) if i not in gone], stages_dropped=len(gone))


def fitted(ref: str, say: str, data: Mapping[str, Any]) -> Dict[str, Any]:
    """*data* as the settled event can carry it whole: as it is when it fits
    the spine's ``event_max_bytes``, else with the FEWEST shortest stages
    dropped that make it fit (found by halving: the slow stages are what a
    sense reads). When even no stages do not fit, the stages go and the
    rest is left to the spine's own rule (its data said left out)."""
    event_spine = _spine()

    def fits(drop: int) -> bool:
        return event_spine.fits(SETTLED, say, id=ref, data=_trimmed(data, drop))
    stages = len(data.get("stages") or ())
    if fits(0):
        return dict(data)
    low, high = 1, stages
    if not fits(high):
        return _trimmed(data, high)
    while low < high:
        mid = (low + high) // 2
        low, high = (low, mid) if fits(mid) else (mid + 1, high)
    return _trimmed(data, low)


def settled(ref: Optional[str], record: Mapping[str, Any], *, continues: Optional[str] = None) -> bool:
    """The turn's record is written: its structure, published. NEVER raises."""
    if not ref:
        return False
    try:
        done = (record.get("milestones") or {}).get("done")
        say = f"turn {record.get('outcome') or 'ended'} in {_seconds(done)}"
        return publish(ref, SETTLED, say, fitted(ref, say, settled_data(record, continues=continues)))
    except Exception:  # noqa: BLE001
        logger.debug("[TurnSpine] settled turn not published", exc_info=True)
        return False


def reset_for_tests() -> None:
    with _REFS_LOCK:
        _REFS.clear()


__all__ = ["ACT", "AMBIENT", "FAMILY", "LOOK", "MILESTONE", "OPENED", "SETTLED", "act", "allocate", "fitted",
           "is_ref", "look", "milestone", "opened", "publish", "recall", "remember", "reset_for_tests", "settled",
           "settled_data", "stamp"]
