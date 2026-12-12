"""The conversational brain's decision call, asked of two models side by
side on the user's own recorded turns -- so a choice of model (the lane's
own, a hedge's second, a replacement) is made on measurements, not on a
price list.

WHAT IS ASKED
-------------
Exactly the call a spoken turn makes: the fast brain's real system prompt in
its three tiers (``prompt_layout``), its real tools in their canonical form
(``delegate``, ``app_task``, the reflexes), and the words of a recorded turn.
Nothing a model answers is carried out: the stream is read and timed, and
that is all.

THE CASES
---------
Recorded turns the trace ring still holds whose outcome is known
(``turn_kind.label_of``: answered, not interrupted, no stage failed) and that
memory vouches for (``VoiceMemory.turn_hygiene``: kept as heard, settled, no
secret taken out) -- their words as memory keeps them (scrubbed), with what
the turn actually RAN. No sentence is written here.

WHAT IS MEASURED, per model
---------------------------
* time to the first word or tool call, and to the end of the answer;
* the decision: an answer in words, ``delegate``, ``app_task`` (with the
  effect it claimed), or a reflex by name -- and whether it ACTED when the
  recorded turn acted (and only talked when it only talked);
* how often it took a lane with no planner (a reflex, or ``app_task`` that
  the code would admit: ``DirectAppDispatch.problem``);
* prompt tokens, how many were read from cache, and what it cost
  (``paid_prices``), each call held and settled through the paid seam.

SPEND
-----
Every call is a paid call. A run stops before a call once what it has spent
reaches its budget (``budget_usd``: an argument, or ``brain_benchmark.
budget_usd`` in the policy); each case runs under the ``benchmark`` task
profile; the providers' daily caps apply as always.

Run it: ``python3 -m backend.core.brain_benchmark --against claude:<model>``.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

CONVERSATION = "conversation"
SEVERAL = "several"
JOB = "voice_fast:benchmark"
PROFILE = "benchmark"


@dataclass(frozen=True)
class Case:
    """One recorded turn: what was said, and what the turn ran."""

    words: str
    ran: Tuple[str, ...] = ()
    ref: str = ""


@dataclass
class Sample:
    """One model's answer to one case."""

    provider: str
    model: str
    case: int
    round: int
    decision: str = ""
    effect: str = ""                    # for app_task: the effect it claimed
    admitted: Optional[bool] = None     # for app_task: would the code let it run directly
    first_s: Optional[float] = None
    total_s: Optional[float] = None
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    usd: float = 0.0
    fault: str = ""


def settings() -> Dict[str, Any]:
    """``brain_benchmark`` from the policy file: ``budget_usd``, ``cases``,
    ``rounds``. Unreadable: no budget -- nothing is spent without one."""
    try:
        from backend.core import policy_file
        raw = policy_file.section("brain_benchmark") or {}
    except Exception:  # noqa: BLE001
        raw = {}

    def number(key: str, default: float) -> float:
        try:
            return max(0.0, float(raw.get(key, default)))
        except (TypeError, ValueError):
            return default
    return {"budget_usd": number("budget_usd", 0.0), "cases": int(number("cases", 0)), "rounds": int(number("rounds", 1))}


async def cases(limit: int) -> List[Case]:
    """Up to *limit* recorded turns to ask again, the newest first, one for
    each distinct wording. Read-only (the trace ring and memory)."""
    from backend.core import turn_kind
    from backend.core.voice_memory import get_voice_memory

    window_ms = float(turn_kind._settings()["window_ms"])
    records = await asyncio.to_thread(turn_kind._read_traces)
    known: Dict[str, Tuple[str, ...]] = {}
    for record in records:
        label, _why, ran = turn_kind.label_of(record, window_ms)
        if label is not None:
            known[str(record["turn_id"])] = ran
    hygiene = await get_voice_memory().turn_hygiene(list(known)) if known else {}
    found: Dict[str, Case] = {}
    for ref in reversed(list(known)):                        # newest first
        row = hygiene.get(ref)
        if not row or not row.get("settled") or not row.get("clean"):
            continue
        words = turn_kind.without_address(str(row.get("request") or "")).strip()
        if words and words.casefold() not in found:
            found[words.casefold()] = Case(words, known[ref], ref)
        if len(found) >= limit:
            break
    return list(found.values())


def decision_of(final: Any, said: str, heard: str = "") -> Tuple[str, str, Optional[bool]]:
    """``(decision, effect claimed, admitted)`` for one answer: what the
    turn would have done with it. Arguments that cannot be read are a fault
    of the answer, named as one."""
    from backend.core import direct_dispatch

    calls = list(getattr(final, "tool_calls", ()) or ())
    if not calls:
        return CONVERSATION, "", None
    if len(calls) > 1:
        return SEVERAL, "", None
    call = calls[0]
    if call.name != direct_dispatch.TOOL:
        try:
            call.parsed_arguments()
        except ValueError:
            return f"{call.name}:unreadable", "", None
        return call.name, "", None
    try:
        dispatch = direct_dispatch.DirectAppDispatch.parse(call.parsed_arguments())
    except ValueError:
        return f"{call.name}:unreadable", "", False
    return call.name, dispatch.effect, not dispatch.problem(heard)


async def _request(words: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The fast brain's turn request for *words*: its messages and tools, as a turn builds them."""
    from backend.core import direct_dispatch, prompt_layout, voice_two_brain as tb
    from backend.core.host_platform import now_display

    can, reflexes = await tb.abilities(), await tb.reflexes()
    tools = prompt_layout.stable_first(
        [tb.delegate_tool(can)] + ([direct_dispatch.tool()] if await tb.direct_app_offered() else [])
        + [tb.reflex_tool(name, contract) for name, contract in sorted(reflexes.items())])
    system = prompt_layout.compose(tb.fast_system(can), "", f"It is now {now_display()}.")
    return [{"role": "system", "content": system}, {"role": "user", "content": words}], tools


async def _events(provider: str, model: str, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]],
                  caller: str, max_tokens: int) -> Any:
    """The answer's stream events from *provider*'s *model*, each call held and settled through the paid seam."""
    from backend.core import voice_brain_lane as lane
    from backend.core.prime_client import closing_stream

    decision = lane.lane_decision()
    if not decision.allowed:
        raise lane.BrainFault("lane_off", decision.reason)
    fast = lane.brain_config(lane.FAST)
    if provider == lane.LANE and fast is not None and model == fast.model:
        async with closing_stream(lane.stream(lane.FAST, messages, decision=decision, caller_id=caller, tools=tools,
                                              max_tokens=max_tokens, hedge=False)) as events:
            async for event in events:
                yield event
        return
    from backend.core.ouroboros.governance.doubleword_provider import dw_cache_stable_system
    from backend.core.paid_prices import usage_from_openai

    transport = lane._transport(provider, decision)
    if transport is None:
        raise lane.BrainFault("not_configured", f"nothing streams from {provider}")
    async with lane.paid_call(provider, model, job=JOB, decision=decision, payload=messages, tools=tools,
                              max_output_tokens=max_tokens) as paid:
        body = {"model": model, "max_tokens": max_tokens, "tools": tools, "tool_choice": "auto",
                "messages": dw_cache_stable_system(paid.payload, kind=f"{model}|bench", model=model, tools=tools,
                                                   provider=provider, cache_ttl_s=lane.cache_lifetime_s(provider))}
        try:
            async with closing_stream(transport.stream_completion(
                    body, caller_id=caller, first_chunk_timeout_s=lane.first_chunk_timeout_s(lane.FAST, model),
                    think_budget_s=lane.think_budget_for(lane.FAST, model), job=JOB)) as events:
                async for event in events:
                    paid.sent()
                    if getattr(event, "usage", None):
                        (paid.report if getattr(event, "final", False) else paid.report_input)(usage_from_openai(event.usage))
                    yield event
        except (asyncio.CancelledError, GeneratorExit, lane.BrainFault):
            raise
        except Exception as exc:  # noqa: BLE001 -- classified; paid_call releases or settles from it
            raise lane.classify(exc) from exc


async def ask(provider: str, model: str, case: Case, index: int, round_no: int, *, max_tokens: int = 400) -> Sample:
    """One case asked of one model: timed, read, never carried out."""
    from backend.core import task_budget, voice_brain_lane as lane
    from backend.core.paid_prices import price_of, usage_from_openai

    sample = Sample(provider, model, index, round_no)
    messages, tools = await _request(case.words)
    said: List[str] = []
    final = None
    began = time.monotonic()
    try:
        with task_budget.task_scope(profile=PROFILE):
            # (The caller's name is what the lane makes its job from: "voice_fast:benchmark",
            # the benchmark pool's, for the lane's own model as for any other.)
            async for event in _events(provider, model, messages, tools, f"benchmark-{index}", max_tokens):
                if sample.first_s is None and lane.substantive(event):
                    sample.first_s = round(time.monotonic() - began, 3)
                if getattr(event, "content", ""):
                    said.append(event.content)
                if getattr(event, "final", False):
                    final = event
    except lane.BrainFault as fault:
        sample.fault = fault.kind
        return sample
    sample.total_s = round(time.monotonic() - began, 3)
    if final is None:
        sample.fault = "malformed"
        return sample
    sample.decision, sample.effect, sample.admitted = decision_of(final, "".join(said), case.words)
    usage = getattr(final, "usage", None) or {}
    sample.prompt_tokens = int(usage.get("prompt_tokens") or 0)
    sample.cached_tokens = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    sample.completion_tokens = int(usage.get("completion_tokens") or 0)
    price = price_of(provider, model)
    cost = price.cost(usage_from_openai(usage)) if price is not None and usage else None
    sample.usd = round(float(cost or 0.0), 6)
    return sample


def acted(decision: str) -> bool:
    return bool(decision) and decision != CONVERSATION


def summary(samples: Sequence[Sample], asked: Sequence[Case], reflexes: Sequence[str] = ()) -> Dict[str, Any]:
    """Per model: latency, the decisions, agreement with what each recorded
    turn did, the lanes taken, the cache and the cost."""
    from backend.core import direct_dispatch

    def quantile(values: List[float], q: float) -> Optional[float]:
        if not values:
            return None
        ordered = sorted(values)
        return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 3)

    out: Dict[str, Any] = {}
    for key in sorted({(s.provider, s.model) for s in samples}):
        mine = [s for s in samples if (s.provider, s.model) == key]
        good = [s for s in mine if not s.fault]
        firsts = [s.first_s for s in good if s.first_s is not None]
        totals = [s.total_s for s in good if s.total_s is not None]
        agree = [s for s in good if acted(s.decision) == bool(asked[s.case].ran)]
        direct = [s for s in good if s.decision in reflexes
                  or (s.decision == direct_dispatch.TOOL and s.admitted)]
        prompt = sum(s.prompt_tokens for s in good)
        decisions: Dict[str, int] = {}
        for s in good:
            name = s.decision + (f"({s.effect})" if s.effect else "")
            decisions[name] = decisions.get(name, 0) + 1
        out[f"{key[0]}:{key[1]}"] = {
            "calls": len(mine), "faults": {k: sum(1 for s in mine if s.fault == k) for k in sorted({s.fault for s in mine if s.fault})},
            "first_s": {"median": round(statistics.median(firsts), 3) if firsts else None, "p90": quantile(firsts, 0.9)},
            "total_s": {"median": round(statistics.median(totals), 3) if totals else None, "p90": quantile(totals, 0.9)},
            "acted_as_the_recorded_turn_did": {"of": len(good), "yes": len(agree)},
            "answered_on_a_lane_with_no_planner": len(direct),
            "decisions": dict(sorted(decisions.items(), key=lambda kv: -kv[1])),
            "prompt_tokens": prompt, "cache_read_ratio": round(sum(s.cached_tokens for s in good) / prompt, 4) if prompt else 0.0,
            "usd": round(sum(s.usd for s in mine), 6),
            "usd_per_call": round(sum(s.usd for s in good) / len(good), 6) if good else None,
        }
    return out


async def run(models: Sequence[Tuple[str, str]], *, limit: int, rounds: int, budget_usd: float,
              chosen: Optional[Sequence[Case]] = None) -> Dict[str, Any]:
    """Ask every case of every model, *rounds* times (the first finds each
    cache cold), one call at a time, the models taking turns to go first.
    Stops before a call once *budget_usd* is spent. Returns the report."""
    if budget_usd <= 0:
        raise ValueError("a benchmark spends real money: give it a budget (budget_usd)")
    from backend.core import voice_two_brain as tb

    asked = list(chosen) if chosen is not None else await cases(limit)
    samples: List[Sample] = []
    spent, stopped = 0.0, ""
    for round_no in range(max(1, rounds)):
        for index, case in enumerate(asked):
            order = list(models) if (index + round_no) % 2 == 0 else list(reversed(models))
            for provider, model in order:
                if spent >= budget_usd:
                    stopped = f"the budget of ${budget_usd:.2f} was reached"
                    break
                sample = await ask(provider, model, case, index, round_no)
                samples.append(sample)
                spent += sample.usd
            if stopped:
                break
        if stopped:
            break
    reflexes = sorted(await tb.reflexes())
    return {"cases": len(asked), "rounds": rounds, "spent_usd": round(spent, 6), "stopped": stopped,
            "models": summary(samples, asked, reflexes),
            "samples": [asdict(s) for s in samples],
            "asked": [{"ran": list(c.ran), "ref": c.ref} for c in asked]}      # (the words stay in memory, not in the report)


def _main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Ask the fast brain's decision call of two models on recorded turns.")
    parser.add_argument("--against", action="append", default=[], metavar="PROVIDER:MODEL",
                        help="a model to measure beside the lane's own fast model (repeatable)")
    parser.add_argument("--cases", type=int, default=0)
    parser.add_argument("--rounds", type=int, default=0)
    parser.add_argument("--budget-usd", type=float, default=0.0)
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    from backend.core.env_bootstrap import load_env_once
    load_env_once()
    from backend.core import voice_brain_lane as lane

    declared = settings()
    fast = lane.brain_config(lane.FAST)
    if fast is None:
        parser.error("no fast brain is configured")
    models = [(lane.LANE, fast.model)] + [tuple(item.split(":", 1)) for item in args.against if ":" in item]
    report = asyncio.run(run(models, limit=args.cases or declared["cases"] or 20,
                             rounds=args.rounds or declared["rounds"] or 1,
                             budget_usd=args.budget_usd or declared["budget_usd"]))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=1)
    print(json.dumps({k: v for k, v in report.items() if k not in ("samples", "asked")}, indent=1))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
