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
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional

from backend.vision.understand import lanes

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


#: One answer (outcome, text, stages, usage, cost): the shape sight's understand stage uses too.
Answer = lanes.Answer


def job(path_name: str) -> str:
    """The spend ledger's name for a call of *path_name*: claimed by the benchmark's pool."""
    return f"{budget.JOB}:{path_name}"


def _sent(asked: Asked) -> lanes.Asked:
    return lanes.Asked(asked.role, asked.instruction, asked.question, (asked.jpeg,), asked.max_tokens)


def openai_messages(asked: Asked) -> List[Dict[str, Any]]:
    return lanes.openai_messages(_sent(asked))


def claude_payload(asked: Asked) -> Dict[str, Any]:
    return lanes.claude_payload(_sent(asked))


def _cleared(asked: Asked) -> None:
    """The case's picture cleared by the screen gate as the benchmark (``image_egress``: the paid
    seam sends no picture the gate did not clear). Raises ``PicturesWithheld``."""
    from backend.core.frame_gate import require_payload_egress
    require_payload_egress(budget.JOB, claude_payload(asked))


# ------------------------------------------------------------------ the three ways
async def _doubleword(name: str, path: Mapping[str, Any], asked: Asked, answer: Answer, started_ns: int) -> None:
    """DoubleWord, by the model the path names or its ``job``'s (``assistant_models.jobs``)."""
    from backend.core import voice_brain_lane as lane

    _cleared(asked)
    model = str(path.get("model") or lane.job_spec(str(path["job"]))["model"])
    await lanes.doubleword(job(name), model, str(path.get("effort") or ""), _sent(asked), answer, started_ns,
                           settings.number("understand", "first_token_timeout_s"))


async def _claude(name: str, path: Mapping[str, Any], asked: Asked, answer: Answer, started_ns: int) -> None:
    _cleared(asked)
    await lanes.claude(job(name), str(path["job"]), _sent(asked), answer, started_ns)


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
    lanes.counted(answer, usage, cost)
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
    answer.stages["held_ms"] = lanes.ms_since(started_ns)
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
    answer.stages["total_ms"] = lanes.ms_since(started_ns)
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
