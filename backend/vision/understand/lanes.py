"""lanes -- one question about one or more pictures, put to Claude or DoubleWord, streamed, through
the one paid seam (``voice_brain_lane.paid_call``: the switches, the price table, the redactor,
the spend ledger and its caps). Sight's understand stage, the sight benchmark and the assistant's
looks at the screen (``backend.vision.vision_brain``, as a :class:`Conversation`) all ask here.

The prompt is in a stable prefix order so a provider's prompt cache can warm (operator lock,
fourth round): the fixed instruction (marked for Claude's cache), then the running context (the
scene as text), then the pictures, then the question. Nothing here retries or falls back: the
caller (``hedge``) decides what happens when one lane does not answer.
"""
from __future__ import annotations

import base64
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

#: How a provider says an answer stopped at its token limit (Anthropic's word, the OpenAI-compatible one).
CUT_SHORT = ("max_tokens", "length")


@dataclass(frozen=True)
class Asked:
    """One question as it is sent."""
    role: str
    instruction: str
    question: str
    pictures: Sequence[bytes]           # JPEGs, in the order they are shown
    max_tokens: int
    context: str = ""                   # the running scene, as text ("" none)

    def openai(self) -> List[Dict[str, Any]]:
        return openai_messages(self)

    def claude(self) -> Dict[str, Any]:
        return claude_payload(self)


@dataclass(frozen=True)
class Conversation:
    """A whole conversation as it is asked, in the OpenAI-compatible shape (system turns, then the
    turns, pictures as ``image_url`` data URIs), sent to each provider in its own shape."""
    messages: Sequence[Mapping[str, Any]]
    max_tokens: int

    def openai(self) -> List[Dict[str, Any]]:
        return [dict(message) for message in self.messages]

    def claude(self) -> Dict[str, Any]:
        """Anthropic's ``system`` and ``messages`` (``claude_lane_transport.turns``: a part it cannot
        send raises ``ValueError``, so a question never leaves with part of it gone)."""
        from backend.core.claude_lane_transport import turns

        system, messages = turns(self.messages)
        return {"messages": messages, **({"system": system} if system else {})}


@dataclass
class Answer:
    outcome: str = "ok"
    text: str = ""
    detail: str = ""
    model: str = ""
    grid: Optional[int] = None          # the grid the answer's positions are on (None: the picture's pixels)
    finish: str = ""                    # why the provider stopped writing, in its own word
    stages: Dict[str, float] = field(default_factory=dict)
    usage: Dict[str, int] = field(default_factory=dict)
    usd: Optional[float] = None

    @property
    def ok(self) -> bool:
        return self.outcome == "ok" and bool(self.text.strip())

    @property
    def cache_state(self) -> str:
        """``warm`` when the provider read any of the prompt from its cache, ``cold`` when it
        said it read none; "" when it reported no usage at all."""
        if not self.usage:
            return ""
        return "warm" if self.usage.get("cache_read") else "cold"

    @property
    def cut_short(self) -> bool:
        return self.finish in CUT_SHORT


def ms_since(since_ns: int) -> float:
    return round((time.monotonic_ns() - since_ns) / 1e6, 3)


def heard(answer: Answer, started_ns: int, kind: str, text: str) -> None:
    """*text* of the answer (``content``) or of the model's thinking (``reasoning``) arrived."""
    if not text:
        return
    answer.stages.setdefault("ttft_ms" if kind == "content" else "first_reasoning_ms", ms_since(started_ns))
    if kind == "content":
        answer.text += text


def counted(answer: Answer, usage: Any, usd: Optional[float]) -> None:
    """The provider's usage report (``paid_prices.Usage``) and what it cost, on the answer."""
    if usage is None:
        return
    answer.usage = {"input": int(usage.input), "output": int(usage.output), "cache_read": int(usage.cache_read),
                    "cache_write": sum(int(n) for _ttl, n in usage.cache_write)}
    answer.usd = usd


# ------------------------------------------------------------------ the question, in each provider's shape
def _b64(jpeg: bytes) -> str:
    return base64.b64encode(jpeg).decode("ascii")


def _context(asked: Asked) -> List[Dict[str, Any]]:
    return [{"type": "text", "text": asked.context}] if asked.context else []


def openai_messages(asked: Asked) -> List[Dict[str, Any]]:
    pictures = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _b64(p)}}
                for p in asked.pictures]
    return [{"role": "system", "content": asked.instruction},
            {"role": "user", "content": [*_context(asked), *pictures, {"type": "text", "text": asked.question}]}]


def claude_payload(asked: Asked) -> Dict[str, Any]:
    """The fixed instruction is marked for the prompt cache: a prefix long enough to be cached is."""
    pictures = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(p)}}
                for p in asked.pictures]
    return {"system": [{"type": "text", "text": asked.instruction, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user",
                          "content": [*_context(asked), *pictures, {"type": "text", "text": asked.question}]}]}


# ------------------------------------------------------------------ the two direct ways
async def doubleword(job: str, model: str, effort: str, asked: "Asked | Conversation", answer: Answer,
                     started_ns: int, first_chunk_timeout_s: float) -> None:
    """*asked* put to DoubleWord's *model*, streamed; ledger job *job*."""
    from backend.core import voice_brain_lane as lane
    from backend.core.prime_client import closing_stream

    answer.model = model
    body, mode = lane.doubleword_body(model, effort, asked.max_tokens)
    decision = lane.lane_decision()
    async with lane.paid_call(lane.LANE, model, job=job, decision=decision, payload=asked.openai(),
                              max_output_tokens=asked.max_tokens, mode=mode) as paid, \
            closing_stream(lane.provider_for(decision).stream_completion(
                {**body, "messages": paid.payload}, caller_id=job, first_chunk_timeout_s=first_chunk_timeout_s,
                spend_scope=decision.spend_scope())) as events:
        answer.stages["held_ms"] = ms_since(started_ns)
        async for event in events:
            _doubleword_event(event, paid, answer, started_ns)
        counted(answer, paid.usage, paid.price.cost(paid.usage, paid.mode) if paid.usage is not None else None)


def _doubleword_event(event: Any, paid: Any, answer: Answer, started_ns: int) -> None:
    from backend.core.paid_prices import usage_from_openai

    paid.sent()
    for kind in ("reasoning", "content"):
        text = getattr(event, kind, "") or ""
        paid.emitted(text)
        heard(answer, started_ns, kind, text)
    if getattr(event, "final", False):
        answer.finish = str(getattr(event, "finish_reason", "") or "")
        if getattr(event, "usage", None):
            paid.report(usage_from_openai(event.usage))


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
            heard(answer, started_ns, said, text)


async def claude(job: str, model_job: str, asked: "Asked | Conversation", answer: Answer, started_ns: int) -> None:
    """*asked* put to the model the policy names for *model_job* (``assistant_models.jobs``),
    streamed, asked as ``claude_lane.jobs`` says *job* is asked; ledger job *job*."""
    from backend.core import claude_lane_transport, voice_brain_lane as lane
    from backend.core.paid_prices import usage_from_anthropic

    spec = lane.job_spec(model_job)                      # the policy's model for that job, never one named here
    answer.model = model = spec["model"]
    async with lane.paid_call(spec["provider"], model, job=job, payload=asked.claude(),
                              max_output_tokens=asked.max_tokens, cache_write_ttl="5m") as paid:
        answer.stages["held_ms"] = ms_since(started_ns)
        paid.sent()
        request = claude_lane_transport.asked_as({"model": model, "max_tokens": asked.max_tokens, **paid.payload},
                                                 job)
        async with lane.claude_client().messages.stream(**request) as events:
            async for event in events:
                _claude_event(event, paid, answer, started_ns)
            final = await events.get_final_message()
            answer.finish = str(getattr(final, "stop_reason", "") or "")
            if getattr(final, "usage", None) is not None:
                paid.report(usage_from_anthropic(final.usage))
        counted(answer, paid.usage, paid.price.cost(paid.usage, paid.mode) if paid.usage is not None else None)


__all__ = ["Answer", "Asked", "CUT_SHORT", "Conversation", "claude", "claude_payload", "counted", "doubleword", "heard",
           "ms_since", "openai_messages"]
