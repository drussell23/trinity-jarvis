"""Every Claude request Ouroboros makes, through the one paid seam.

Until 2026-11-24 nothing under ``backend/core/ouroboros`` used
``voice_brain_lane.paid_call``: thirteen call sites in seven files sent to
Anthropic with no hold on the spend ledger, no price check, no daily cap of
the assistant's and no reading of their words for secrets -- and the guard
that keeps the assistant's egress on the seam (``tests/paid_egress.py``)
left the engine out on purpose.

They all get their client from ONE factory
(``aegis_provider_bridge.make_async_anthropic_client``). So the seal is
there, not at thirteen sites: the factory returns :func:`metered_class`'s
client -- an ``AsyncAnthropic`` (every ``isinstance``, ``with_options`` and
``copy`` holds; a copy is metered too) whose ``messages.create`` and
``messages.stream`` are each one ``paid_call``:

* refused before anything is sent when the lane is switched off, the model
  has no price, today's cap would be passed, or the ledger cannot be read
  (``BrainFault``: the engine's own failover reads it as a provider that
  could not serve);
* its words (``messages``, ``system``) leave as the seam sanitized them;
* held at its ceiling, then settled at what the provider reported -- or, cut
  short, at its prompt and what it had written;
* an error of the SDK passes through as it was raised (the engine's retry
  and failover read those types), after the hold is released or settled.

What is NOT metered is refused, never passed through: a raw streamed
``create(stream=True)`` and the ``beta`` surface are not used by the engine,
and a later caller that reaches for one is told so instead of spending
unseen.

Message Batches (``messages.batches``) are metered as one paid call per
batch at the batch rate: held at submission at the most the batch can cost
(every request's prompt and output cap, one model), for the batch's window
(``claude_lane.batch_window_s``); the hold is then the provider's work, named
by the batch id, and is settled when its results are read to the end -- from
the summed usage of the requests that succeeded -- by this process or any
other. Reading, listing and cancelling cost nothing and pass through.

The job a call is held under is ``ouroboros:<purpose>`` (:func:`purpose`:
the phase or tool that asked; "generation" when none said).
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

PROVIDER = "claude"
#: The prefix of every job this engine's calls are held under in the ledger.
JOB_PREFIX = "ouroboros"
#: The prefix of the ledger job of work a person asked for now
#: (``spend_pools.asked_by_a_person``): no pool claims it, so it is the
#: user's own -- it never waits for itself.
ASKED_PREFIX = "ouroboros_asked"
_DEFAULT_PURPOSE = "generation"

_purpose: ContextVar[str] = ContextVar("ouroboros_claude_purpose", default="")
#: The operation (one goal's unit of work) the calls under way are made for;
#: "" when none is known. Set where an operation's generation begins
#: (``providers``): every call made for it is then held to ONE task budget
#: (``spend_pools``: the pool's ``task_profile``), whichever task or worker makes it.
goal_var: ContextVar[str] = ContextVar("ouroboros_claude_goal", default="")
#: Set when the work under way is something a person asked for now.
asked_var: ContextVar[bool] = ContextVar("ouroboros_claude_asked", default=False)


@contextlib.contextmanager
def purpose(name: str, ctx: Any = None, *, after_a_failed_check: bool = False) -> Iterator[None]:
    """Name what the enclosed Claude calls are FOR (a phase, a tool): their
    job in the spend ledger is ``ouroboros:<name>``. *ctx*, the operation's
    context, and whether it repairs, decide which models may do it (``cheaper_model``)."""
    _note_work(ctx, after_a_failed_check)
    token = _purpose.set(" ".join(str(name or "").split()))
    try:
        yield
    finally:
        _purpose.reset(token)


def _note_work(ctx: Any, failed: bool, repairs: Any = None) -> None:
    """*repairs*: the ``RepairContext`` of a repair; its file may not be one of *ctx*'s."""
    from backend.core.ouroboros.governance import cheaper_model
    if failed:
        cheaper_model.check_failed()
    if ctx is not None:
        cheaper_model.working_on(ctx, getattr(repairs, "current_candidate_file_path", "") or "")


def job() -> str:
    return f"{JOB_PREFIX}:{_purpose.get() or _DEFAULT_PURPOSE}"


def enter(phase: str, goal: str = "", *, asked: Optional[bool] = None, ctx: Any = None, touched: Any = None) -> None:
    """The enclosing task's calls are for *phase* (plan, generate, review,
    repair, ...) of *goal*, from here on (task-local, like the engine's other
    per-operation context). An empty *goal* leaves the goal as it was;
    *asked*: whether a person asked for this work now. *ctx* and *touched*: as :func:`purpose`."""
    _note_work(ctx, phase == "repair", touched)
    _purpose.set(" ".join(str(phase or "").split()))
    if goal:
        goal_var.set(str(goal))
    if asked is not None:
        asked_var.set(bool(asked))


def operator_pin() -> str:
    """The operator's ``/model`` pin for Claude -- for work a person asked
    for now (the cockpit, a spoken request). Unattended background work is
    always asked as the policy's tiers say: a pin set for an interactive
    session must not follow the engine into the night. NEVER raises."""
    if not asked_var.get():
        return ""
    try:
        from backend.core.ouroboros.governance.sovereign_override import pinned_for
        return pinned_for(PROVIDER) or ""
    except Exception:  # noqa: BLE001
        return ""


def ledger_job() -> str:
    """The job a call is held under in the spend ledger: the engine's, or --
    for work a person asked for now -- the user's own."""
    phase = _purpose.get() or _DEFAULT_PURPOSE
    return f"{ASKED_PREFIX}:{phase}" if asked_var.get() else f"{JOB_PREFIX}:{phase}"


def asked_by_a_person(ctx: Any) -> bool:
    """Did the owner ask for this operation (``owner_first``: the one predicate)?"""
    from backend.core.ouroboros.governance import owner_first
    return owner_first.ctx_is_owner_direct(ctx)


@contextlib.contextmanager
def asked_scope(asked: bool) -> Iterator[None]:
    """Every call the enclosed code makes -- and every task it starts -- is
    held as the owner's own (*asked*) or as the engine's, from its FIRST call.
    The pool enters it where an operation starts: the flag used to be set
    only where GENERATE began, so an owner's op made its earlier calls
    (narration, context, plan) as unattended work, which waits while the user
    is served -- and was preempted for the user it was. Left as it was found:
    one worker runs many operations."""
    token = asked_var.set(bool(asked))
    try:
        yield
    finally:
        asked_var.reset(token)


def goal_of(ctx: Any) -> str:
    """The goal an operation works for: the signed goal its intake evidence
    names (``goal_id``) -- every operation of that goal, however many, is
    then held to ONE budget -- else the operation itself."""
    import json

    try:
        evidence = json.loads(str(getattr(ctx, "intake_evidence_json", "") or "") or "{}")
        named = str((evidence or {}).get("goal_id") or "").strip() if isinstance(evidence, dict) else ""
    except (TypeError, ValueError):
        named = ""
    if named:
        return f"goal:{named}"
    op = str(getattr(ctx, "op_id", "") or "").strip()
    return f"op:{op}" if op else ""


#: goal -> how many repair calls it has made (bounded: the most recent goals).
_repairs: "Dict[str, int]" = {}
_REPAIRS_KEPT = 256


def tier(job_name: Optional[str] = None) -> Dict[str, Any]:
    """How a call of *job_name* (this task's job) is asked, from the policy
    (``claude_lane.jobs``: the job's own entry, else the engine's): its model,
    effort, thinking -- and, for a job
    that escalates, the tier it moves to once this goal has failed that many
    attempts of it (a repair after a repair: the cheap tier did not fix it)."""
    from backend.core.claude_lane_transport import how_asked

    name = job_name or job()
    asked = how_asked(name)
    if asked.get("escalate_to") and asked.get("escalate_after"):
        goal = goal_var.get() or "(no goal)"
        if _repairs.get(goal, 0) >= int(asked["escalate_after"]):
            higher = how_asked(asked["escalate_to"])
            return {**higher, "escalated_from": name, "escalate_to": "", "escalate_after": 0}
    return asked


def _attempted(job_name: str, asked: Dict[str, Any]) -> None:
    """Count an attempt of a job that escalates, for its goal."""
    if asked.get("escalate_to") or asked.get("escalated_from"):
        goal = goal_var.get() or "(no goal)"
        _repairs[goal] = _repairs.get(goal, 0) + 1
        while len(_repairs) > _REPAIRS_KEPT:
            _repairs.pop(next(iter(_repairs)))


def default_model() -> str:
    """The engine's default model: the policy's ``ouroboros`` tier ("" when it names none)."""
    from backend.core.claude_lane_transport import how_asked
    try:
        return how_asked(JOB_PREFIX).get("model") or ""
    except Exception:  # noqa: BLE001
        return ""


def as_tiered(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """The request as its tier asks it. The phase's model replaces the one
    the request names only when that is the engine's default (the caller
    took what the engine is configured with) -- a caller that names a model
    of its own (another endpoint, another lane) keeps it -- and an
    operator's pin (``sovereign_override``) replaces either. The tier's
    effort and thinking are the job's choices for the tier's model, so they
    are applied when that is the model sent; what the model finally sent
    accepts is its profile's (``core.model_profile``), applied last. Raises ``BrainFault`` for a phase
    the policy serves from another provider (a ``$0`` local triage): it is
    never sent to Claude."""
    from backend.core.voice_brain_lane import BrainFault

    name = job()
    asked = tier(name)
    if asked.get("provider") and asked["provider"] != PROVIDER:
        raise BrainFault("not_configured", f"{name} is served by {asked['provider']}, never by Claude")
    sent = dict(kwargs)
    pinned = operator_pin()
    named = str(sent.get("model") or "")
    if pinned:
        sent["model"] = pinned
    elif asked.get("model") and (not named or named == default_model()):
        sent["model"] = asked["model"]
    tiered = bool(asked.get("model")) and sent.get("model") == asked["model"]
    if tiered and asked.get("thinking"):
        sent["thinking"] = {"type": asked["thinking"]}
    if tiered and asked.get("effort"):
        extra = dict(sent.get("extra_body") or {})
        extra["output_config"] = {**dict(extra.get("output_config") or {}), "effort": asked["effort"]}
        sent["extra_body"] = extra
    if tiered and asked.get("max_tokens"):
        # A phase that thinks adaptively spends its thinking from max_tokens: a
        # cap written for a short answer (512) would cut its plan off. The tier
        # says how much room the phase gets; one that names none keeps the
        # caller's (generation sizes its own, per target file).
        sent["max_tokens"] = asked["max_tokens"]
    if sent.get("tools"):
        # The first bytes of the cached prefix: one canonical form (core.prompt_layout).
        from backend.core import prompt_layout
        sent["tools"] = prompt_layout.canonical(sent["tools"])
    if tiered:
        _attempted(name, asked)
    # Whichever model answers -- the tier's, an escalation's, an operator's pin,
    # the caller's own -- the request is made to fit what THAT model's API
    # accepts (core.model_profile: thinking modes, sampling, a forced tool).
    from backend.core import model_profile
    return model_profile.normalized(sent, job=name)[0]


def _words(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """The parts of a request that carry words: what the seam reads and rewrites."""
    payload: Dict[str, Any] = {"messages": kwargs.get("messages") or []}
    if kwargs.get("system") is not None:
        payload["system"] = kwargs["system"]
    return payload


def _session_allowance(provider: str, model: str) -> Callable[[Any], None]:
    """The session's own allowance, asked with the built call's prediction:
    the same number the ledger then holds (one estimate, spend_estimate)."""
    def admit(predicted: Any) -> None:
        from backend.core.ouroboros.governance import session_budget_authority
        session_budget_authority.admit_call(provider_name=provider, model=model,
                                            estimated_cost_usd=predicted.usd, basis=predicted.basis)
    return admit


def _held(paid: Any, entry: Any) -> None:
    """The ledger holds *paid*: whoever follows the spending is told."""
    from backend.core.ouroboros.governance import budget_desk, finishing_money
    paid.preemption = entry                        # a stream handed back says how it is stopped
    budget_desk.held()
    finishing_money.used(paid.hold)


def _cost(paid: Any) -> Tuple[int, float]:
    """The tokens *paid* wrote and what it cost, as its provider reported
    them -- or, cut short, as the ledger settles it; zeros when it said nothing."""
    used = paid.usage
    if used is None and paid.input_usage is not None:
        used = paid.cut_short_usage()
    if used is None:
        return 0, 0.0
    return int(used.output), float(paid.price.cost(used, paid.mode) or 0.0)


@contextlib.contextmanager
def _told(paid: Any, entry: Any, op_id: str) -> Iterator[None]:
    """Around a held call: the operation it is for says which model it asks, and how that ended."""
    from backend.core.ouroboros.governance import op_events
    _held(paid, entry)
    op_events.called(op_id, paid.provider, paid.model)
    ok: Optional[bool] = False
    try:
        yield
        ok = bool(paid.was_sent)
    except (asyncio.CancelledError, GeneratorExit):
        ok = None
        raise
    finally:
        wrote, usd = _cost(paid)
        op_events.answered(op_id, paid.provider, paid.model, ok=ok, tokens_out=wrote, usd=usd)


def _refused(fault: Any, op_id: str, yields: bool) -> None:
    """What *fault* means for operation *op_id*: a resumable yield while the
    user is served (raised here: nothing was sent, it resumes later), else
    why it got no answer."""
    from backend.core.ouroboros.governance import live_preemption, op_events
    if yields and fault.kind == "yield_to_live":
        raise live_preemption.yield_error(op_id) from fault
    op_events.because(op_id, fault.kind)


@contextlib.asynccontextmanager
async def _paid(kwargs: Dict[str, Any], *, payload: Any = None, max_output_tokens: Optional[int] = None,
                mode: str = "realtime", ttl_s: Optional[float] = None, provider: str = PROVIDER,
                publish: bool = True, finishing: bool = False) -> Any:
    """One paid call for this request -- inside its goal's task budget when
    the goal is known and its pool names a profile for one (``spend_pools``):
    the ledger then holds every call made for that goal to one cap. A batch
    names its own *payload*, output cap, *mode* and hold *ttl_s*; another
    provider's engine call (metered_doubleword) its *provider*. *finishing*:
    what the goal's own money does not cover may come out of its finishing money."""
    from backend.core import spend_pools, task_budget
    from backend.core.ouroboros.governance import live_preemption, preemption
    from backend.core.voice_brain_lane import BrainFault, paid_call

    held_as = ledger_job()
    # Work that yields to the user, for an operation the pool runs: a call in
    # flight may be stopped when the user starts (live_preemption), and a call
    # the ledger holds back while the user is served is a yield, not a failure.
    held_pool = spend_pools.caps_for(held_as)
    op_id = live_preemption.current_op()
    # (Never the owner's own operation: ``preemption.shielded``.)
    yields = (bool(op_id) and held_pool is not None and held_pool.pool.yields_to_live_s > 0
              and not preemption.is_shielded(op_id))
    # The goal's budget is the engine's (its pool's task profile), asked for or not.
    goal, pool = goal_var.get(), spend_pools.pool_of(job())
    profile = pool.task_profile if pool is not None else ""
    with contextlib.ExitStack() as stack:
        if goal and profile and task_budget.current() is None:
            # ONE task id for the goal: the ledger sums every hold made under
            # it, whichever operation, phase, worker or process made it.
            stack.enter_context(task_budget.task_scope(f"{JOB_PREFIX}:{goal}", profile, finishing=finishing))
        entry = stack.enter_context(live_preemption.inflight()) if yields else None
        model = str(kwargs.get("model") or "")

        try:
            async with paid_call(provider, model, job=held_as,
                                 payload=_words(kwargs) if payload is None else payload,
                                 max_output_tokens=int(kwargs.get("max_tokens") or 0) if max_output_tokens is None
                                 else max_output_tokens,
                                 tools=kwargs.get("tools"), mode=mode, ttl_s=ttl_s, publish=publish,
                                 admit=_session_allowance(provider, model)) as paid:
                with _told(paid, entry, op_id):
                    yield paid
        except BrainFault as fault:
            _refused(fault, op_id, yields)
            raise
        except asyncio.CancelledError as exc:
            swap = live_preemption.yielded(entry, exc)
            if swap is not None:
                raise swap from None                                       # settled at what it used, above
            raise


#: What a limit on spending says (``BrainFault.kind``).
_OUT_OF_MONEY = ("spend_cap", "task_budget_exhausted")


@contextlib.asynccontextmanager
async def _affordable(kwargs: Dict[str, Any], *, publish: bool = True) -> Any:
    """:func:`_paid` for this request or, when a spending limit refuses it,
    for the next cheaper model that may do it (``cheaper_model``), and last
    from the job's finishing money when it is getting closer
    (``finishing_money``): yields the call and the request as it is to be sent."""
    from backend.core.ouroboros.governance import cheaper_model, finishing_money
    from backend.core.voice_brain_lane import BrainFault
    name = job()
    asked, entered = cheaper_model.same_model(kwargs, name), False
    finishing = False
    while True:
        try:
            async with _paid(asked, publish=publish, finishing=finishing) as paid:
                entered = True
                cheaper_model.used(name)
                yield paid, asked
            return
        except BrainFault as fault:
            lower = None if entered or asked_var.get() else cheaper_model.instead(asked, fault, name)
            if lower is not None:
                asked = lower
                continue
            if not entered and not finishing and fault.kind in _OUT_OF_MONEY and await finishing_money.may_use():
                finishing = True
                continue
            if not entered:
                await cheaper_model.wait_if_halted(fault)
            raise


def batch_window_s() -> Optional[float]:
    """How long a batch's hold waits for its results (``claude_lane.batch_window_s``
    in the policy file); None when the policy names none (then the ledger's own TTL)."""
    try:
        from backend.core import policy_file
        value = (policy_file.section("claude_lane") or {}).get("batch_window_s")
        return float(value) if value is not None and float(value) > 0 else None
    except Exception:  # noqa: BLE001
        return None


def _summed(usages: Any) -> Any:
    """One usage report for many requests."""
    from backend.core.paid_prices import Usage

    total, writes = Usage(), {}
    for u in usages:
        total = Usage(input=total.input + u.input, output=total.output + u.output,
                      cache_read=total.cache_read + u.cache_read)
        for ttl, n in u.cache_write:
            writes[ttl] = writes.get(ttl, 0) + n
    return Usage(input=total.input, output=total.output, cache_read=total.cache_read,
                 cache_write=tuple(sorted(writes.items())))


class _SettledOnTheLastResult:
    """A batch's results as the SDK reads them; read to the end, the batch's
    hold is settled from the usage of the requests that succeeded."""

    def __init__(self, inner: Any, batch_id: str) -> None:
        self._inner, self._batch_id, self._usages = inner, batch_id, []
        self._settled = False

    def __aiter__(self) -> "_SettledOnTheLastResult":
        self._iter = self._inner.__aiter__()
        return self

    async def __anext__(self) -> Any:
        try:
            entry = await self._iter.__anext__()
        except StopAsyncIteration:
            await self._settle()
            raise
        result = getattr(entry, "result", None)
        if getattr(result, "type", "") == "succeeded":
            counted = _usage(getattr(getattr(result, "message", None), "usage", None))
            if counted is not None:
                self._usages.append(counted)
        return entry

    async def _settle(self) -> None:
        if self._settled:
            return
        self._settled = True
        from backend.core.voice_brain_lane import settle_handed_over
        settled = await settle_handed_over(self._batch_id, _summed(self._usages), "batch",
                                           {"succeeded": len(self._usages)})
        if not settled:
            import logging
            logging.getLogger(__name__).info("[MeteredClaude] batch %s had no open hold to settle", self._batch_id)


def _usage(found: Any) -> Any:
    from backend.core.paid_prices import usage_from_anthropic

    return usage_from_anthropic(found) if found is not None else None


def _refuse(what: str) -> Any:
    from backend.core.voice_brain_lane import BrainFault

    return BrainFault("not_configured", f"{what} is not metered for Ouroboros: nothing is sent unseen")


async def _leaving(sent: Dict[str, Any], paid: Any) -> Dict[str, Any]:
    """*sent* as it leaves now, under a lease of what the ledger holds for it:
    its price, and the most its whole output cap can cost. A lease that is
    refused raises before the call counts as sent: its hold is released."""
    from backend.core.ouroboros.governance.aegis_provider_bridge import size_call_lease
    sized = await size_call_lease(sent, estimated_cost_usd=paid.estimate.usd, max_cost_usd=paid.estimate.ceiling_usd)
    paid.sent()
    return sized


def _cut_off(exc: Any) -> Any:
    """The spending limit that ended an answer early (``aegis.forwarding``
    says so in the stream), as the fault the engine waits for money on; else None."""
    body = getattr(exc, "body", None)
    said = body.get("error") if isinstance(body, dict) else None
    if not isinstance(said, dict):
        return None
    from backend.core.ouroboros.aegis.forwarding import COST_CUT
    from backend.core.voice_brain_lane import BrainFault
    if said.get("type") != COST_CUT:
        return None
    return BrainFault("spend_cap", str(said.get("message") or COST_CUT))


class _MeteredStream:
    """``async with client.messages.stream(...) as stream``: the SDK's own
    stream, opened inside one paid call and settled when it is left."""

    def __init__(self, open_stream: Callable[[Dict[str, Any]], Any], kwargs: Dict[str, Any]) -> None:
        self._open, self._kwargs = open_stream, kwargs
        self._paid_cm: Any = None
        self._paid: Any = None
        self._inner: Any = None
        self._stream: Any = None

    async def __aenter__(self) -> Any:
        self._paid_cm = _affordable(self._kwargs, publish=False)     # its block is the caller's body: never theirs
        self._paid, self._kwargs = await self._paid_cm.__aenter__()
        try:
            from backend.core.claude_lane_transport import cache_marked
            sent, self._marked = cache_marked({**self._kwargs, **self._paid.payload})
            self._inner = self._open(await _leaving(sent, self._paid))
            self._stream = await self._inner.__aenter__()
        except BaseException as exc:
            # Not opened: the hold is released (or settled, had it left) and the error is the caller's.
            await self._paid_cm.__aexit__(type(exc), exc, exc.__traceback__)
            raise
        return self._stream

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Optional[bool]:
        from backend.core.ouroboros.governance import live_preemption
        try:
            snapshot = getattr(self._stream, "current_message_snapshot", None)
            counted = _usage(getattr(snapshot, "usage", None))
            from backend.core.claude_lane_transport import note_cache_outcome
            note_cache_outcome(str(self._kwargs.get("model") or ""), getattr(self, "_marked", 0),
                               getattr(snapshot, "usage", None))
            if counted is not None:
                # Read to its end: what the provider reported. Left early (an
                # error, a stop): its prompt as counted, and what it had written.
                (self._paid.report if exc_type is None else self._paid.report_input)(counted)
        except Exception:  # noqa: BLE001 -- uncounted: settled at what it can have cost
            pass
        suppressed = False
        try:
            suppressed = bool(await self._inner.__aexit__(exc_type, exc, tb))
        finally:
            if suppressed:
                await self._paid_cm.__aexit__(None, None, None)
            else:
                await self._paid_cm.__aexit__(exc_type, exc, tb)
        fault = None if suppressed else _cut_off(exc)
        if fault is not None:
            _refused(fault, live_preemption.current_op(), False)
            raise fault from exc
        return suppressed


@functools.lru_cache(maxsize=1)
def metered_class() -> Any:
    """``AsyncAnthropic``, with its Messages API on the paid seam. Built once
    (the SDK is imported only when a client is first made)."""
    from anthropic import AsyncAnthropic
    from anthropic.resources.messages import AsyncMessages

    class _Messages(AsyncMessages):          # create and stream, on the seam
        async def create(self, **kwargs: Any) -> Any:  # type: ignore[override]
            if kwargs.get("stream"):
                raise _refuse("a raw streamed create (use messages.stream)")
            kwargs = as_tiered(kwargs)
            from backend.core.claude_lane_transport import cache_marked, note_cache_outcome

            async with _affordable(kwargs) as (paid, kwargs):
                # Marked for the prompt cache AFTER the seam sanitized the words:
                # what is cached is what is sent.
                sent, marked = cache_marked({**kwargs, **paid.payload})
                sent = await _leaving(sent, paid)
                response = await AsyncMessages.create(self, **sent)
                counted = _usage(getattr(response, "usage", None))
                if counted is not None:
                    paid.report(counted)
                note_cache_outcome(str(sent.get("model") or ""), marked, getattr(response, "usage", None))
                return response

        def stream(self, **kwargs: Any) -> Any:  # type: ignore[override]
            return _MeteredStream(lambda sent: AsyncMessages.stream(self, **sent), as_tiered(kwargs))

    from anthropic.resources.messages.batches import AsyncBatches

    class MeteredBatches(AsyncBatches):
        async def create(self, *, requests: Any, **kwargs: Any) -> Any:  # type: ignore[override]
            asked = [dict(r) for r in requests]
            params = [as_tiered(dict(r.get("params") or {})) for r in asked]
            models = {str(p.get("model") or "") for p in params}
            if not params or len(models) != 1:
                raise _refuse("a batch that is empty or asks more than one model")
            words = {"requests": [_words(p) for p in params]}
            out_cap = sum(int(p.get("max_tokens") or 0) for p in params)
            async with _paid(params[0], payload=words, max_output_tokens=out_cap, mode="batch",
                             ttl_s=batch_window_s()) as paid:
                clean = paid.payload["requests"]
                sent = [{**r, "params": {**p, **c}} for r, p, c in zip(asked, params, clean)]
                batch = await AsyncBatches.create(self, requests=sent, **kwargs)
                paid.handed_over(batch.id)
                return batch

        async def results(self, message_batch_id: str, **kwargs: Any) -> Any:  # type: ignore[override]
            inner = await AsyncBatches.results(self, message_batch_id, **kwargs)
            return _SettledOnTheLastResult(inner, message_batch_id)

    class MeteredMessages(_Messages):
        @functools.cached_property
        def batches(self) -> Any:  # type: ignore[override]
            return MeteredBatches(self._client)

    class MeteredAsyncAnthropic(AsyncAnthropic):
        @functools.cached_property
        def messages(self) -> Any:  # type: ignore[override]
            return MeteredMessages(self)

        @property
        def beta(self) -> Any:  # type: ignore[override]
            raise _refuse("the beta surface")

    MeteredAsyncAnthropic.__name__ = "MeteredAsyncAnthropic"
    return MeteredAsyncAnthropic


__all__ = ["ASKED_PREFIX", "JOB_PREFIX", "PROVIDER", "as_tiered", "asked_by_a_person", "asked_var", "default_model", "batch_window_s", "enter", "operator_pin",
           "ledger_job", "goal_of", "goal_var", "job", "metered_class", "purpose",
           "tier"]
