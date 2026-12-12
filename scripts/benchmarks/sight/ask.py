"""ask -- one question about one picture, put to one provider path: what came back, when, and what it cost.

Three ways a model is reached (a path's ``via`` in the policy):

``mind``        as a live session asks: ``LocalVisionClient.chat`` -> J-Prime -> DoubleWord.
                Not streamed, so it has a total time and no time to first token. J-Prime
                spends with its own key, where this process's ledger cannot see it: the call
                is held here first at the most it can cost (``budget.reserve``) and settled
                at the usage the Mind reports.
``doubleword``  DoubleWord asked directly, streamed (``DoublewordProvider.stream_completion``).
``claude``      Claude asked directly, streamed (the seam's own client).

The two direct ways leave through the one paid seam (``voice_brain_lane.paid_call``): the
switches, the price table, the redactor, the spend ledger, and the run's and the baseline's
caps (the frame the run is inside: ``budget.run_scope``). A call that would pass a cap is
never sent: :class:`budget.Capped` is raised and the run ends ``capped``.

Nothing here retries, and nothing falls back to another path: a row says what its own path did.
"""
from __future__ import annotations

import asyncio
import base64
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional

from . import budget, settings
from .settings import Refused

#: The paid seam's refusals that mean "the money is spent": the run stops.
CAPPED = ("task_budget_exhausted", "spend_cap")
#: ...and the one that means a live session is being served: a benchmark never runs beside one.
LIVE = "yield_to_live"
#: How a provider says an answer stopped at its token limit (Anthropic's word, the OpenAI-compatible one).
CUT_SHORT = ("max_tokens", "length")
#: Outcomes that say a path cannot be asked at all here (a switch, a key, credit, a price, a
#: model that is not there): asking it again would say the same. Its path is left after one row.
UNUSABLE = ("lane_off", "auth", "economic", "unpriced", "model_missing", "not_configured", "gated")


@dataclass(frozen=True)
class Asked:
    """One question as it is sent: the fixed instruction, the question, the picture (JPEG)."""
    role: str
    instruction: str
    question: str
    jpeg: bytes
    max_tokens: int


@dataclass
class Answer:
    outcome: str = "ok"
    text: str = ""
    detail: str = ""
    model: str = ""
    #: The grid the answer's positions are on, when its path says (None: the path's own, or pixels).
    grid: Optional[int] = None
    #: Why the provider stopped writing, in its own word ("" when it did not say).
    finish: str = ""
    stages: Dict[str, float] = field(default_factory=dict)
    usage: Dict[str, int] = field(default_factory=dict)
    usd: Optional[float] = None

    @property
    def cache_state(self) -> str:
        """``warm`` when the provider read any of the prompt from its cache, ``cold`` when it
        said it read none; "" when it reported no usage at all."""
        if not self.usage:
            return ""
        return "warm" if self.usage.get("cache_read") else "cold"

    @property
    def cut_short(self) -> bool:
        """The answer stopped at its token limit: what it says is not all it would have said."""
        return self.finish in CUT_SHORT


def job(path_name: str) -> str:
    """The spend ledger's name for a call of *path_name*: claimed by the benchmark's pool."""
    return f"{budget.JOB}:{path_name}"


def _ms(since_ns: int) -> float:
    return round((time.monotonic_ns() - since_ns) / 1e6, 3)


def _heard(answer: Answer, started_ns: int, kind: str, text: str) -> None:
    """*text* of the answer (``content``) or of the model's thinking (``reasoning``) arrived."""
    if not text:
        return
    answer.stages.setdefault("ttft_ms" if kind == "content" else "first_reasoning_ms", _ms(started_ns))
    if kind == "content":
        answer.text += text


def _counted(answer: Answer, usage: Any, usd: Optional[float]) -> None:
    """The provider's usage report (``paid_prices.Usage``) and what it cost, on the answer."""
    if usage is None:
        return
    answer.usage = {"input": int(usage.input), "output": int(usage.output), "cache_read": int(usage.cache_read),
                    "cache_write": sum(int(n) for _ttl, n in usage.cache_write)}
    answer.usd = usd


# ------------------------------------------------------------------ the question, in each provider's shape
def _data_b64(asked: Asked) -> str:
    return base64.b64encode(asked.jpeg).decode("ascii")


def openai_messages(asked: Asked) -> List[Dict[str, Any]]:
    picture = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _data_b64(asked)}}
    return [{"role": "system", "content": asked.instruction},
            {"role": "user", "content": [picture, {"type": "text", "text": asked.question}]}]


def claude_payload(asked: Asked) -> Dict[str, Any]:
    """The fixed instruction is marked for the prompt cache: a prefix long enough to be cached is."""
    picture = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _data_b64(asked)}}
    return {"system": [{"type": "text", "text": asked.instruction, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": [picture, {"type": "text", "text": asked.question}]}]}


# ------------------------------------------------------------------ the three ways
async def _doubleword(name: str, path: Mapping[str, Any], asked: Asked, answer: Answer, started_ns: int) -> None:
    from backend.core import voice_brain_lane as lane
    from backend.core.ouroboros.governance import doubleword_provider as dw
    from backend.core.ouroboros.governance.metered_doubleword import mode_of
    from backend.core.paid_prices import usage_from_openai
    from backend.core.prime_client import closing_stream

    answer.model = model = str(path["model"])
    thinking = dw._reasoning_request_params(effort=str(path.get("effort") or ""), model=model)
    body = dw.apply_rt_service_tier({"model": model, "max_tokens": asked.max_tokens,
                                     **dw._wire_reasoning_params(thinking)}, model)
    decision = lane.lane_decision()
    async with lane.paid_call(lane.LANE, model, job=job(name), decision=decision, payload=openai_messages(asked),
                              max_output_tokens=asked.max_tokens, mode=mode_of(body)) as paid, \
            closing_stream(lane.provider_for(decision).stream_completion(
                {**body, "messages": paid.payload}, caller_id=job(name),
                first_chunk_timeout_s=settings.number("understand", "first_token_timeout_s"),
                spend_scope=decision.spend_scope())) as events:
        answer.stages["held_ms"] = _ms(started_ns)
        async for event in events:
            paid.sent()
            for kind in ("reasoning", "content"):
                text = getattr(event, kind, "") or ""
                paid.emitted(text)
                _heard(answer, started_ns, kind, text)
            if getattr(event, "final", False):
                answer.finish = str(getattr(event, "finish_reason", "") or "")
                if getattr(event, "usage", None):
                    paid.report(usage_from_openai(event.usage))
        _counted(answer, paid.usage, paid.price.cost(paid.usage, paid.mode) if paid.usage is not None else None)


def _claude_event(event: Any, paid: Any, answer: Answer, started_ns: int) -> None:
    """One event of Claude's stream: the prompt's usage (its first), then thinking and answer text."""
    from backend.core.paid_prices import usage_from_anthropic

    kind = getattr(event, "type", "")
    if kind == "message_start" and getattr(getattr(event, "message", None), "usage", None) is not None:
        paid.report_input(usage_from_anthropic(event.message.usage))
    elif kind == "content_block_delta":
        for said, field_name in (("reasoning", "thinking"), ("content", "text")):
            text = getattr(getattr(event, "delta", None), field_name, "") or ""
            paid.emitted(text)
            _heard(answer, started_ns, said, text)


async def _claude(name: str, path: Mapping[str, Any], asked: Asked, answer: Answer, started_ns: int) -> None:
    from backend.core import claude_lane_transport, voice_brain_lane as lane
    from backend.core.paid_prices import usage_from_anthropic

    spec = lane.job_spec(str(path["job"]))               # the policy's model for that job, never one named here
    answer.model = model = spec["model"]
    async with lane.paid_call(spec["provider"], model, job=job(name), payload=claude_payload(asked),
                              max_output_tokens=asked.max_tokens, cache_write_ttl="5m") as paid:
        answer.stages["held_ms"] = _ms(started_ns)
        paid.sent()
        # Asked the way the policy asks this job (claude_lane.jobs), as that model accepts it.
        request = claude_lane_transport.asked_as({"model": model, "max_tokens": asked.max_tokens, **paid.payload},
                                                 job(name))
        async with lane.claude_client().messages.stream(**request) as events:
            async for event in events:
                _claude_event(event, paid, answer, started_ns)
            final = await events.get_final_message()
            answer.finish = str(getattr(final, "stop_reason", "") or "")
            if getattr(final, "usage", None) is not None:
                paid.report(usage_from_anthropic(final.usage))
        _counted(answer, paid.usage, paid.price.cost(paid.usage, paid.mode) if paid.usage is not None else None)


def _mind_ceiling(model: str, messages: Any, max_tokens: int) -> Any:
    """``(price, the most a call of *model* with *messages* can cost)``; :class:`Refused` when unpriced."""
    from backend.core import paid_prices, voice_brain_lane as lane

    price = paid_prices.price_of(lane.LANE, model)
    most = price.upper_bound(lane.prompt_ceiling_tokens(messages), max_tokens) if price is not None else None
    if most is None:
        raise Refused(f"{model} has no realtime price in paid_model_prices: a call through the Mind cannot be held")
    return price, most


async def _mind_settled(name: str, hold: Any, found: Any, price: Any, most: float, answer: Answer) -> None:
    """The Mind's call closed in the ledger: never sent -> released; else at the usage it
    reported (priced as the model that answered, when the table has it), else at its ceiling."""
    from backend.core import paid_prices, spend_ledger, voice_brain_lane as lane

    if not found.ok and str(found.error or "").split(":", 1)[0] in ("withheld", "disabled"):
        await spend_ledger.release(hold, str(found.error))
        return
    usage = paid_prices.usage_from_openai(found.usage) if found.usage else None
    served = paid_prices.price_of(lane.LANE, str(found.model or "")) or price
    cost = served.cost(usage) if usage is not None else None
    _counted(answer, usage, cost)
    answer.usd = most if cost is None else cost          # unreported: it may have cost the most it could
    await spend_ledger.settle(hold, answer.usd, {"job": job(name), "settled_at": "reported" if cost is not None
                                                 else "ceiling (the Mind reported no usage)"})


async def _mind(name: str, path: Mapping[str, Any], asked: Asked, answer: Answer, started_ns: int) -> None:
    from backend.core import spend_ledger, task_budget
    from backend.vision.local_vision_client import LocalVisionClient

    client = LocalVisionClient()
    if not client.enabled:
        answer.outcome, answer.detail = "not_configured", client.why_disabled()
        return
    messages = openai_messages(asked)
    price, most = _mind_ceiling(str((path.get("priced_as") or {}).get(asked.role) or ""), messages, asked.max_tokens)
    frame = task_budget.current()
    if frame is None:
        raise Refused("a call through the Mind is held against the run's cap: there is no run to hold it against")
    hold = await budget.reserve(frame, "doubleword", price.model, most)
    answer.stages["held_ms"] = _ms(started_ns)
    try:
        found = await client.chat(messages, max_tokens=asked.max_tokens, priority="foreground", role=asked.role)
    except BaseException:
        await spend_ledger.settle(hold, most, {"job": job(name), "settled_at": "ceiling (the call was cut)"})
        raise
    await _mind_settled(name, hold, found, price, most, answer)
    answer.text, answer.model, answer.grid = found.text, found.model, found.grid
    if not found.ok:
        answer.outcome, answer.detail = "mind_" + str(found.error or "error").split(":", 1)[0], str(found.error)[:240]


VIA: Dict[str, Callable[..., Awaitable[None]]] = {"mind": _mind, "doubleword": _doubleword, "claude": _claude}


async def mind_reachable() -> str:
    """"" when the Mind answers where a live session would ask it, else why not. One free
    request (its model list); nothing is started."""
    import aiohttp

    from backend.vision.local_vision_client import LocalVisionClient

    client = LocalVisionClient()
    if not client.enabled:
        return client.why_disabled()
    limit = aiohttp.ClientTimeout(total=settings.number("understand", "mind_probe_timeout_s"))
    try:
        async with aiohttp.ClientSession(timeout=limit) as session, session.get(f"{client.base_url}/models") as reply:
            return "" if reply.status == 200 else f"the Mind answered {reply.status}"
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        return f"the Mind did not answer at {client.base_url}: {type(exc).__name__}"


def _refused(fault: Any, answer: Answer) -> None:
    """A fault of the paid seam or the provider, as the row's outcome -- or the end of the run."""
    if fault.kind in CAPPED:
        raise budget.Capped(fault.detail or fault.kind) from fault
    if fault.kind == LIVE:
        raise Refused(f"a live session is being served ({fault.detail}): the benchmark does not run beside one")
    answer.outcome, answer.detail = fault.kind, str(fault.detail)[:240]
    if getattr(fault, "status", 0):
        answer.stages["status"] = int(fault.status)


async def ask(name: str, path: Mapping[str, Any], asked: Asked) -> Answer:
    """*asked* put to the path *name*. Raises :class:`budget.Capped` (nothing was sent) when the
    call does not fit a cap; every other way it can end is the answer's ``outcome``."""
    from backend.core import voice_brain_lane as lane

    answer, started_ns = Answer(), time.monotonic_ns()
    sender = VIA[str(path.get("via") or "")]
    try:
        await asyncio.wait_for(sender(name, path, asked, answer, started_ns),
                               settings.number("understand", "answer_timeout_s"))
    except asyncio.TimeoutError:
        answer.outcome = "timeout"
    except (budget.Capped, Refused):
        raise
    except Exception as exc:  # noqa: BLE001 -- classified: the row says what its path did
        _refused(lane.classify(exc), answer)
    answer.stages["total_ms"] = _ms(started_ns)
    if answer.outcome == "ok" and not answer.text.strip():
        # (every token it was allowed went on thinking, or nothing was written at all)
        answer.outcome = "reasoning_only" if "first_reasoning_ms" in answer.stages else "empty"
    return answer


async def close() -> None:
    """The providers' connections a run opened, closed (the lane keeps one per credential)."""
    from backend.core import voice_brain_lane as lane

    await lane.reset_providers()


__all__ = ["Answer", "Asked", "CUT_SHORT", "UNUSABLE", "VIA", "ask", "claude_payload", "close", "job", "mind_reachable",
           "openai_messages"]
