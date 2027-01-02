"""op_events - an operation's life, said on the event spine under one ``o-N`` reference.

WHY
---
An operation had two names: the engine's op id (a long opaque string in the
logs) and the cockpit's ``o-N`` (a per-run counter in ``op_block_buffer``).
Neither could be searched for in the other's output, and ``o-3`` meant a
different operation after every restart.

WHAT
----
:func:`ref_for` gives an op id its ``o-N`` from the spine's shared counter
(``backend.core.event_spine``), once, and remembers it (the newest
``op_refs_max`` operations). The cockpit's block buffer asks here too, so the
journal, the supervisor's log and ``/replay o-N`` name an operation alike.

:func:`started`, :func:`phase` and :func:`ended` publish the operation's
events. They are called from the engine's own seams (the orchestrator's
``run`` and the phase dispatcher), cost a dict and an enqueue, and NEVER
raise: an operation is never slowed or failed by its own reporting. With no
spine in this process they do nothing and :func:`ref_for` answers None.

:func:`tool` and :func:`diff` say what an operation did on the way: one line
for a tool call, one for a written change -- sizes and counts, never a file's
text or a tool's output. :func:`undone` says a landing was taken back. The
three speak only for an operation that began here (:func:`started`): an event
about any other would open one in the cockpit that never began and never
ends. :func:`landed` and :func:`vetoed` publish nothing: the code that knows
an outcome notes it, and the operation's ending says it.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import threading
from collections import OrderedDict
from typing import Any, Dict, Iterator, Optional, Tuple

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_refs: "OrderedDict[str, str]" = OrderedDict()
#: The operations that began here, oldest first: what each one's ending will
#: say (noted by the code that knew it) and the commits it landed as. Never
#: more of them than there are references.
_begun: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()

#: The outcome an ending carries, as the cockpit's fold reads it.
_OUTCOME_KEYS = ("outcome", "commit", "rung")
#: What a context's generation reported, and the name the ending gives it.
#: The most of a cause that is kept: codes and a short detail, never a traceback.
_CAUSE_MAX = 300
_TOKENS = (("tokens_in", "total_input_tokens"), ("tokens_out", "total_output_tokens"))
#: The shortest name taken for a commit: git's own default abbreviation.
_SHA_MIN = 7

#: The terminal phases an operation can end in, and the event each is.
_ENDED = {"COMPLETE": "op.completed", "CANCELLED": "op.cancelled", "POSTMORTEM": "op.failed", "EXPIRED": "op.failed"}
_FAILED = "op.failed"


def known_ref(op_id: Any) -> Optional[str]:
    """The ``o-N`` *op_id* already has; None when it has none. Mints nothing."""
    with _lock:
        return _refs.get(str(op_id))


def op_id_of(ref: Any) -> str:
    """The operation *ref* (``o-N``) names: this run's, or the one the kept
    journal says began under it before a restart. "" when neither knows.
    Blocking (it may read the journal). NEVER raises."""
    name = str(ref or "")
    with _lock:
        known = next((op_id for op_id, held in _refs.items() if held == name), "")
    if known or not name:
        return known
    try:
        from backend.core import event_spine
        about = [e for e in event_spine.find(name) if e.get("id") == name]
        return next((str(e["data"]["op_id"]) for e in reversed(about) if (e.get("data") or {}).get("op_id")), "")
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] %s not looked up: %s", name[:16], exc)
        return ""


def ref_for(op_id: Any) -> Optional[str]:
    """The ``o-N`` of *op_id*, given on first asking. None when this process
    has no spine, the id is empty, or no identifier could be had. NEVER raises."""
    key = str(op_id or "")
    if not key:
        return None
    try:
        from backend.core import event_spine
        attached = event_spine.spine()
        if attached is None:
            return None
        with _lock:
            ref = _refs.get(key)
            if ref is None:
                ref = event_spine.new_id("op")
                if ref is None:
                    return None
                _refs[key] = ref
                while len(_refs) > attached.s.op_refs_max:
                    _refs.popitem(last=False)
            return ref
    except Exception as exc:  # noqa: BLE001 -- reporting never fails the operation
        logger.debug("[op_events] no reference for %s: %s", key[:16], exc)
        return None


def _publish(kind: str, op_id: Any, say: str, data: Dict[str, Any], who: Optional[str] = None,
             refs: Tuple[str, ...] = ()) -> bool:
    try:
        ref = ref_for(op_id)
        if ref is None:
            return False
        from backend.core import event_spine
        return event_spine.publish(kind, say, id=ref, who=who, refs=refs, data=dict(data, op_id=str(op_id)))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] %s not published: %s", kind, exc)
        return False


def _origin(ctx: Any) -> Optional[str]:
    """The declared sense whose proposal the operation *ctx* is: its envelope's
    evidence carries what that sense saw (``sense_provenance``). None for any
    other operation, which is said as O+V's own. NEVER raises."""
    try:
        from backend.core.ouroboros.governance import sense_provenance, sense_registry
        evidence = getattr(ctx, "intake_evidence", None)
        carried = evidence.get(sense_provenance.EVIDENCE_KEY) if isinstance(evidence, dict) else None
        if not isinstance(carried, dict):
            return None
        return sense_registry.canonical(carried.get("sense_id"), sense_registry.declared_ids())
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] origin unread: %s", exc)
        return None


def _finding(ctx: Any) -> Tuple[str, ...]:
    """The open finding (``f-N``) the operation *ctx* is for, from the same
    evidence as :func:`_origin`; none for any other operation. NEVER raises."""
    try:
        from backend.core.ouroboros.governance import sense_findings, sense_provenance
        evidence = getattr(ctx, "intake_evidence", None)
        carried = evidence.get(sense_provenance.EVIDENCE_KEY) if isinstance(evidence, dict) else None
        ref = sense_findings.ref_of(carried.get("sense_id"), carried.get("cluster_fingerprint")) if isinstance(
            carried, dict) else None
        return (ref,) if ref else ()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] finding unread: %s", exc)
        return ()


def _begin(op_id: Any) -> None:
    """Operation *op_id* began here, if it has its reference."""
    key = str(op_id or "")
    with _lock:
        if key in _refs:
            _begun[key] = {}
            _begun.move_to_end(key)
            while len(_begun) > len(_refs):
                _begun.popitem(last=False)


def _began(op_id: Any) -> bool:
    """Whether operation *op_id* began here and still has its reference (one
    that lost it would be given a new one, and be said as another operation)."""
    key = str(op_id or "")
    with _lock:
        return key in _begun and key in _refs


def started(ctx: Any) -> bool:
    """The operation *ctx* has begun: what it is for, in its own words, under
    the name of the sense that proposed it when its envelope names one, with
    the kind of signal that started it (``signal_source``) when it has one."""
    op_id = getattr(ctx, "op_id", "")
    said = str(getattr(ctx, "description", "") or "").strip() or "an operation with no description"
    source = str(getattr(ctx, "signal_source", "") or "").strip()
    sent = _publish("op.started", op_id, said, {"source": source} if source else {}, _origin(ctx), _finding(ctx))
    _begin(op_id)
    return sent


def phase(ctx: Any, phase_name: Any) -> bool:
    """The operation *ctx* is entering *phase_name* (a phase or its name)."""
    name = str(getattr(phase_name, "name", phase_name))
    return _publish("op.phase", getattr(ctx, "op_id", ""), name.lower().replace("_", " "), {"phase": name})


def ended(ctx: Any, raised: Optional[BaseException] = None) -> bool:
    """The operation ended as *ctx* (its terminal context) says: completed,
    cancelled, failed, or -- left in a phase that is not an ending -- failed. The reason is
    the context's own ``terminal_reason_code``, as it is. *raised* is what
    is leaving the pipeline, if anything is: an operation left mid-phase by
    its task's cancellation was cancelled, not failed. What else is known of
    the ending rides its data (:func:`_ending`); nothing known adds nothing."""
    name = str(getattr(getattr(ctx, "phase", None), "name", "") or "")
    reason = str(getattr(ctx, "terminal_reason_code", "") or "")
    kind = _ENDED.get(name, _FAILED)
    if name not in _ENDED and isinstance(raised, asyncio.CancelledError):
        kind, reason = "op.cancelled", reason or "task_cancelled"
    said = kind.split(".", 1)[1] + (f": {reason}" if reason else "")
    data = {"phase": name, "reason": reason, **_ending(ctx, kind)}
    return _publish(kind, getattr(ctx, "op_id", ""), said, data)


def left(ctx: Any, raised: Optional[BaseException] = None) -> bool:
    """The operation leaves the pipeline as *ctx*: :func:`ended`, or -- when
    *raised* is a resumable yield -- in the phase that yield names, still live."""
    from backend.core.ouroboros.governance.preemption import OperationPreemptedError
    return phase(ctx, raised.phase) if isinstance(raised, OperationPreemptedError) else ended(ctx, raised)


def _ending(ctx: Any, kind: str) -> Dict[str, Any]:
    """What an ending says beyond its phase and reason: the outcome noted for
    the operation (:func:`landed`, :func:`vetoed`), said only by a completion
    -- one that landed and then failed ended as a failure -- and the tokens
    its generation reported. NEVER raises."""
    out: Dict[str, Any] = {}
    try:
        with _lock:
            kept = dict(_begun.get(str(getattr(ctx, "op_id", "") or "")) or {})
        if kind == "op.completed":
            out.update({key: kept[key] for key in _OUTCOME_KEYS if kept.get(key)})
        elif kept.get("cause"):
            out["cause"] = kept["cause"]
        generation = getattr(ctx, "generation", None)
        for key, attribute in _TOKENS:
            count = getattr(generation, attribute, 0)
            if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                out[key] = count
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] ending facts unread: %s", exc)
    return out


def _note(op_id: Any, **facts: Any) -> None:
    """Keep *facts* about operation *op_id* -- one that began here -- for its ending."""
    with _lock:
        kept = _begun.get(str(op_id or ""))
        if kept is not None:
            kept.update(facts)


def landed(op_id: Any, commit: Any, also: Any = ()) -> None:
    """Operation *op_id* landed as *commit*: its VERIFY passed and the commit
    is durable (``Orchestrator._announce_verified_outcome`` is the one
    caller). Nothing is published here; the operation's ending says it.
    *also*: what the same work is named on the branch it was promoted to,
    by which :func:`undone` knows it too. No commit: nothing is noted.
    NEVER raises."""
    try:
        sha = str(commit or "").strip()
        if sha:
            others = also if isinstance(also, (tuple, list)) else ()
            names = (sha,) + tuple(str(other).strip() for other in others if other)
            _note(op_id, outcome="landed", commit=sha, commits=names)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] landing not noted: %s", exc)


def vetoed(op_id: Any, rung: Any) -> None:
    """Operation *op_id* was refused by the autonomy rung *rung* before a phase
    could start (``Orchestrator._maybe_complete_mode_veto``); its ending says
    so. NEVER raises."""
    try:
        _note(op_id, outcome="vetoed", rung=str(rung or ""))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] veto not noted: %s", exc)


def because(op_id: Any, cause: Any, *, unless_known: bool = False) -> None:
    """Why operation *op_id* could not get an answer, said by the code that
    knows (a refused call, a job no model may take). Its failed ending says it;
    an answer that comes after all clears it (:func:`answered`). *unless_known*:
    a caller that only sees the last of several failures. NEVER raises."""
    try:
        code = str(cause or "").strip()
        with _lock:
            kept = _begun.get(str(op_id or ""))
            if kept is not None and code and not (unless_known and kept.get("cause")):
                kept["cause"] = _scrubbed(code)[:_CAUSE_MAX]
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] cause not noted: %s", exc)


@contextlib.contextmanager
def blaming(op_id: Any, cause: str) -> Iterator[None]:
    """A check whose refusal is why operation *op_id* gets no answer: what it
    raises is noted as *cause* (:func:`because`) and goes on, unchanged."""
    try:
        yield
    except Exception:
        because(op_id, cause)
        raise


def called(op_id: Any, provider: Any, model: Any) -> bool:
    """Operation *op_id* is asking *model* of *provider* now. NEVER raises."""
    try:
        if not _began(op_id):
            return False
        who, what = str(provider or ""), str(model or "")
        return _publish("op.call", op_id, f"asking {who} {what}".strip(), {"provider": who, "model": what})
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] op.call not published: %s", exc)
        return False


def answered(op_id: Any, provider: Any, model: Any, *, ok: Optional[bool], tokens_out: Any = 0,
             usd: Any = 0.0) -> bool:
    """The call :func:`called` announced is over: answered (*ok*), failed
    (False), or stopped by us (None), with the tokens it wrote and what it
    cost as the provider reported them. NEVER raises."""
    try:
        if not _began(op_id):
            return False
        if ok:
            _note(op_id, cause="")
        who, how = str(provider or ""), {True: "answered", False: "did not answer"}.get(ok, "was stopped")
        return _publish("op.answer", op_id, f"{who} {how}".strip(),
                        {"provider": who, "model": str(model or ""), "ok": ok,
                         "tokens_out": max(0, int(tokens_out or 0)), "usd": round(max(0.0, float(usd or 0.0)), 6)})
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] op.answer not published: %s", exc)
        return False


def _landed_by(sha: str) -> Optional[str]:
    """The operation this process remembers landing as *sha*, a commit's whole
    name or an abbreviation of it; None for any other commit."""
    if len(sha) < _SHA_MIN:
        return None
    with _lock:
        for op_id, kept in reversed(_begun.items()):
            for name in kept.get("commits", ()):
                if len(name) >= _SHA_MIN and (name.startswith(sha) or sha.startswith(name)):
                    return op_id
    return None


def undone(commit: Any, why: Any) -> bool:
    """The landing *commit* was taken back, and *why*. It has happened: a
    revert that is only proposed, or held for a restart, is not said here.
    Said for the operation that landed it, when this process remembers that
    landing (:func:`landed`); for any other commit nothing is said. NEVER
    raises."""
    try:
        reason = " ".join(str(why or "").split())
        op_id = _landed_by(str(commit or "").strip())
        if not reason or not _began(op_id):
            return False
        return _publish("op.undone", op_id, reason, {"reason": reason})
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] op.undone not published: %s", exc)
        return False


def _scrubbed(text: Any) -> str:
    """*text* with its secrets gone (``egress_redactor``, the tree's one
    scrubber). No more of it is read than one event may hold: the wording
    keeps far less, and a key the window cuts still reads as one."""
    from backend.core import event_spine
    from backend.core.redaction.egress_redactor import redact_text
    attached = event_spine.spine()
    window = attached.s.event_max_bytes if attached is not None else 0
    return redact_text(str(text or "")[:window])[0]


def _call_said(name: str, aimed_at: Any) -> str:
    """``Verb(what the call was aimed at)``, worded and cut by the cockpit's
    own descriptor of the tool, the argument scrubbed first. A tool it has no
    descriptor for goes by its own name alone: nothing says its argument is
    one to show."""
    from backend.core.ouroboros.battle_test import tool_render_registry as registry
    descriptor = registry.get_descriptor(name)
    if registry.is_known_tool(name):
        return registry.render(descriptor, _scrubbed(aimed_at), "").header_line
    return registry.render(dataclasses.replace(descriptor, tool_kind=name or "tool"), "", "").header_line


def tool(op_id: Any, name: Any, aimed_at: Any = "", *, duration_s: Optional[float] = None, out_lines: Any = 0,
         exit_code: Optional[int] = None, ref: Any = "") -> bool:
    """One tool call of operation *op_id* finished: ``Verb(what it was aimed
    at)``, how long it took and how many lines came back. *aimed_at* is a
    path, a command or a pattern, scrubbed of secrets and cut; a file's text
    and a tool's output are never given here. *exit_code* and *ref* (the
    cockpit's ``t-N``) are said by a caller that has them. A dict and an
    enqueue; NEVER raises."""
    try:
        if not _began(op_id):
            return False
        kind = str(name or "")
        data: Dict[str, Any] = {"tool": kind, "out_lines": max(0, int(out_lines or 0))}
        if duration_s is not None:
            data["duration_s"] = round(float(duration_s), 3)
        if exit_code is not None:
            data["exit_code"] = int(exit_code)
        if ref:
            data["ref"] = str(ref)
        return _publish("op.tool", op_id, _call_said(kind, aimed_at), data)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] op.tool not published: %s", exc)
        return False


def _counted(count: int, what: str) -> str:
    return f"{count} {what}" + ("" if count == 1 else "s")


def diff(op_id: Any, path: Any, added: Any, removed: Any, ref: Any = "") -> bool:
    """One change of operation *op_id* was written to *path*: how many lines
    it added and removed. The counts, never a line of the file. *ref*: the
    diff archive's ``d-N``, from a caller that has it. NEVER raises."""
    try:
        where = str(path or "").strip()
        if not where or not _began(op_id):
            return False
        plus, minus = max(0, int(added or 0)), max(0, int(removed or 0))
        data: Dict[str, Any] = {"path": where, "added": plus, "removed": minus}
        if ref:
            data["ref"] = str(ref)
        said = f"Updated {where} with {_counted(plus, 'addition')} and {_counted(minus, 'removal')}"
        return _publish("op.diff", op_id, said, data)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] op.diff not published: %s", exc)
        return False


def attachment(op_id: Any, said: str, data: Dict[str, Any]) -> bool:
    """An attachment of operation *op_id* was refused or withheld: what, where, and why
    (``attachment_admission.record`` is the one caller)."""
    return _publish("op.attachment", op_id, said, data)


def plan_waiting(ctx: Any, plan_sha256: str) -> bool:
    """The operation *ctx*'s plan (digest *plan_sha256*) waits for a person."""
    return _publish("plan.waiting", getattr(ctx, "op_id", ""), "its plan waits for a person's approval",
                    {"plan_sha256": str(plan_sha256 or "")})


def plan_resolved(ctx: Any, decision: Any) -> bool:
    """How the operation *ctx*'s plan was decided (a ``plan_gate.Decision``):
    its verdict, what was said with it (a person's own words: scrubbed), and
    the digest it was about. NEVER raises."""
    try:
        from backend.core.redaction.egress_redactor import redact_text
        verdict = str(getattr(getattr(decision, "verdict", None), "value", "") or "")
        detail = redact_text(str(getattr(decision, "detail", "") or ""))[0][:200]
        return _publish("plan.resolved", getattr(ctx, "op_id", ""), f"plan: {verdict}",
                        {"verdict": verdict, "detail": detail,
                         "approver": str(getattr(decision, "approver", "") or ""),
                         "plan_sha256": str(getattr(decision, "plan_sha256", "") or "")})
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] plan.resolved not published: %s", exc)
        return False


def reset_for_tests() -> None:
    with _lock:
        _refs.clear()
        _begun.clear()


__all__ = ["attachment", "diff", "ended", "known_ref", "landed", "op_id_of", "phase", "plan_resolved", "plan_waiting",
           "ref_for", "reset_for_tests", "started", "tool", "undone", "vetoed"]
