"""A voice-lane call asked of a Claude model: the lane's request translated
to Anthropic's Messages API, and the answer's stream translated back into the
lane's own events -- so a Claude model can be a call's second request (a
hedge, ``hedging.secondary``) or be measured beside the lane's own model,
with one answer shape for every consumer.

It is NOT a second client. The request is made through the lane's one
Anthropic client (``voice_brain_lane.claude_client``: the official SDK, the
credential the paid lanes allow) and its server-sent-event stream
(``messages.stream``) -- the transport ``voice_brain_lane.claude_stream``
already speaks through. The caller holds the spend (``paid_call``) and reads
the usage this reports, exactly as it does for the lane's own provider.

What is translated, and nothing else:

* the system message (a text, or the blocks ``prompt_layout``'s tiers were
  marked into -- their cache points kept) -> ``system``;
* user / assistant / tool messages -> ``messages`` (a call an earlier turn
  made is a ``tool_use`` block; what it returned, a ``tool_result``);
* function tools -> tools with ``input_schema``, their input streamed as it
  is written (``eager_input_streaming``): an argument the user will HEAR is
  spoken before the call is whole, as on the lane's own model. The call's
  arguments are therefore read by the consumer's own strict parse
  (``StreamedToolCall.parsed_arguments``), never trusted as complete here;
* text, thinking and tool-input deltas -> ``StreamDelta`` events; the final
  message's stop reason and usage -> the stream's last event, in the shape
  the lane prices (``paid_prices.usage_from_openai``).

A refusal (``stop_reason: "refusal"``) is a fault of this request (the
lane's "server" kind, its category in the detail), not an answer: raised,
so a hedge's other request can still be the answer.

How the model is asked is the policy's, PER JOB (``claude_lane.jobs`` in the
policy file, by the lane's own job name -- ``voice_fast:turn`` -- else by its
role, ``voice_fast``): its effort, whether it thinks, and how many tokens it
may write when the request does not say. A field the policy leaves empty is
not sent, and the model's own default applies; a request with no token limit
from either is not sent at all.

The stream is held to the lane's own budgets (``stream_rupture``, the ones
its own provider's stream is held to): something that BEGINS the answer --
words or a tool call, not an opening frame -- within the first-chunk budget;
no longer than the inter-chunk budget between any two events after it; and
no longer thinking with no answer than the thinking budget. What the request
cost so far is reported as it is known -- the prompt's exact counts with the
stream's first frame, what was written with each count the provider sends --
so a request cut short (a hedge that lost, a barge-in) is settled on real
tokens. Every error of the SDK is one of the lane's own fault kinds
(:func:`fault_of`), so a hedge and the lane's breaker read a Claude failure
exactly as they read their own provider's.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, AsyncIterator, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

PROVIDER = "claude"

def cache_lifetime_s() -> float:
    """How long the provider keeps a cache point this adapter sends
    (``claude_lane.cache_lifetime_s`` in the policy file: the provider's
    default lifetime, the only one :func:`_text_blocks` asks for). A prefix
    sent here less often than this is never read back, so the lane does not
    mark it. Unreadable: 0 -- nothing is ever marked, and nothing is paid
    for a cache write nobody reads."""
    try:
        from backend.core import policy_file

        return max(0.0, float((policy_file.section("claude_lane") or {}).get("cache_lifetime_s") or 0.0))
    except Exception:  # noqa: BLE001
        return 0.0


#: Anthropic's stop reasons, as the lane names a finish.
_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls", "max_tokens": "length",
           "pause_turn": "stop"}


def how_asked(job: str = "") -> Dict[str, Any]:
    """How *job* is asked of a Claude model (``claude_lane.jobs`` in the
    policy file): ``effort`` (``output_config.effort``), ``thinking`` (the
    request's ``thinking.type``) and ``max_tokens`` (when the request names
    none). The job's own entry (``voice_fast:turn``), else its role's
    (``voice_fast``); a field not given is empty / 0: not sent. ``max_tokens``
    bounds what a request of the job may ask (:func:`bounded_limit`). Unreadable,
    or a job the policy does not name: nothing beyond the request itself."""
    found: Mapping[str, Any] = {}
    try:
        from backend.core import policy_file

        jobs = (policy_file.section("claude_lane") or {}).get("jobs") or {}
        for name in (job, job.split(":", 1)[0]):
            if name and isinstance(jobs.get(name), Mapping):
                found = jobs[name]
                break
    except Exception:  # noqa: BLE001 -- unread: the model's own defaults
        found = {}
    try:
        limit = max(0, int(found.get("max_tokens") or 0))
    except (TypeError, ValueError):
        limit = 0
    escalate = found.get("escalate") if isinstance(found.get("escalate"), Mapping) else {}
    try:
        after = max(0, int(escalate.get("after_failures") or 0))
    except (TypeError, ValueError):
        after = 0
    return {"effort": str(found.get("effort") or "").strip(), "thinking": str(found.get("thinking") or "").strip(),
            "max_tokens": limit,
            # (A job may also name its model and provider -- the engine's phase
            # tiers do -- and the tier it moves to after so many failed attempts.
            # What the model's API accepts is the model's: core.model_profile.)
            "model": str(found.get("model") or "").strip(), "provider": str(found.get("provider") or "").strip(),
            "escalate_to": str(escalate.get("to") or "").strip(), "escalate_after": after}


def fault_of(exc: BaseException, caller_id: str = "") -> Any:
    """What an error of the Anthropic SDK means for the lane: one of the
    lane's own fault kinds, the same a DoubleWord failure of that kind gets
    (``voice_brain_lane.classify`` reads the HTTP status either answered
    with) -- so a hedge fails over and the breaker counts alike. What the
    status alone does not say is read here: a request the provider never
    answered in time has stalled; one it could not be reached for is
    unreachable; and a refusal for funds is economic whatever its status
    (Anthropic answers 400 "credit balance too low":
    ``economic_state.classify_refusal``)."""
    from backend.core.voice_brain_lane import BrainFault, classify

    if isinstance(exc, BrainFault):
        return exc
    detail = f"{caller_id}: {type(exc).__name__}: {exc}"[:240]
    try:
        import anthropic

        if isinstance(exc, anthropic.APITimeoutError):
            return BrainFault("stall", detail)
        if isinstance(exc, anthropic.APIConnectionError):
            return BrainFault("unreachable", detail)
        if isinstance(exc, anthropic.APIStatusError):
            status = int(getattr(exc, "status_code", 0) or 0)
            try:
                from backend.core.ouroboros.governance.economic_state import ECONOMIC, classify_refusal

                verdict, _why = classify_refusal(status, getattr(exc, "body", None) or str(exc),
                                                 dict(getattr(getattr(exc, "response", None), "headers", {}) or {}))
                if verdict == ECONOMIC:
                    return BrainFault("economic", detail, status)
            except Exception:  # noqa: BLE001 -- unread: the status decides
                pass
            # (Its status is read below, as the lane reads any provider's:
            # 429 rate_limited, 5xx -- 529 "overloaded" among them -- server.)
    except ImportError:
        pass
    if isinstance(exc, asyncio.TimeoutError):
        return BrainFault("stall", detail)
    read = classify(exc)                                  # the status, as the lane reads any provider's
    return BrainFault(read.kind, detail, read.status)


def _text_block(part: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """One text part as an Anthropic text block, its cache point kept (at the
    provider's default lifetime: what the lane's ledger prices a write at)."""
    if not part.get("text"):
        return None
    block: Dict[str, Any] = {"type": "text", "text": str(part["text"])}
    if part.get("cache_control"):
        block["cache_control"] = {"type": "ephemeral"}
    return block


def _text_blocks(content: Any) -> List[Dict[str, Any]]:
    """A message's text as Anthropic text blocks (what is cache-marked)."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    return [b for part in content or () if isinstance(part, Mapping) and part.get("type") == "text"
            for b in [_text_block(part)] if b is not None]


class _Media:
    """The pictures of one request, as Claude is sent them: each a type the
    policy sends Claude (``attachments.provider_types``), its bytes that type
    by their signature, all of them within the request's media bound
    (``request_media_bytes``) -- the rules every other attachment to Claude
    keeps (``attachment_admission.send_rules``). They reach here already
    cleared to leave (``voice_brain_lane``'s egress seam). Raises
    ``ValueError`` (why) for one that may not go: never dropped unsaid."""

    def __init__(self) -> None:
        self.rules: Any = None
        self.spent = 0

    def block(self, part: Mapping[str, Any]) -> Dict[str, Any]:
        mime, data = _picture_of(part)
        if self.rules is None:
            from backend.core.ouroboros.governance.attachment_admission import send_rules
            self.rules = send_rules("claude")
        if mime not in self.rules.types:
            raise ValueError(f"claude is not sent {mime or 'an untyped picture'}")
        from backend.core.ouroboros.governance.attachment_admission import check_type, _head_len
        head = _b64_head(data, _head_len(self.rules.policy))
        check_type(head, mime, self.rules.policy)
        self.spent += len(data)
        if self.spent > self.rules.request_bytes:
            raise ValueError(f"the request's pictures pass claude's bound of {self.rules.request_bytes} bytes")
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}


def _picture_of(part: Mapping[str, Any]) -> "tuple[str, str]":
    """``(media type, base64 data)`` of a picture part: an OpenAI ``image_url``
    carrying a data URI, or a Claude base64 ``image`` block. A picture by
    address is refused: what leaves is only what was cleared, here."""
    if part.get("type") == "image":
        source = part.get("source") if isinstance(part.get("source"), Mapping) else {}
        if source.get("type") == "base64":
            return str(source.get("media_type") or ""), str(source.get("data") or "")
        raise ValueError("a picture not carried in the request is not sent")
    url = part.get("image_url")
    url = str((url.get("url") if isinstance(url, Mapping) else url) or "")
    said, comma, data = url.partition(",")
    if not (said.startswith("data:") and said.endswith(";base64") and comma and data):
        raise ValueError("a picture not carried in the request is not sent")
    return said[len("data:"):-len(";base64")].strip().lower(), data


def _b64_head(data: str, size: int) -> bytes:
    """The first *size* bytes *data* (base64) decodes to; ValueError when it is not base64."""
    import base64
    import binascii

    take = -(-max(1, size) // 3) * 4
    try:
        return base64.b64decode(data[:take], validate=True)[:size]
    except (binascii.Error, ValueError) as exc:
        raise ValueError("a picture's data is not base64") from exc


def _content_blocks(content: Any, media: Optional[_Media]) -> List[Dict[str, Any]]:
    """A message's content as Anthropic blocks: its text, and its pictures
    when *media* takes them (a user turn's). Any other part -- or a picture
    where none may be -- raises ``ValueError``: a question is never sent
    with part of it silently gone (2026-12-13: every screenshot asked of
    Claude through this lane was dropped, and Claude answered blind)."""
    if isinstance(content, str) or not content:
        return _text_blocks(content)
    blocks: List[Dict[str, Any]] = []
    for part in content:
        kind = part.get("type") if isinstance(part, Mapping) else None
        if kind == "text":
            block = _text_block(part)
            blocks.extend([block] if block is not None else [])
        elif kind in ("image_url", "image") and media is not None:
            blocks.append(media.block(part))
        else:
            raise ValueError(f"a {kind or 'malformed'} part is not sent in a {'user' if media else 'system or assistant'} turn")
    return blocks


def cache_marked(request: Mapping[str, Any]) -> "tuple[Dict[str, Any], int]":
    """An Anthropic request (``system``, ``messages``) with the stable tiers its
    builder declared (``core.prompt_layout.compose``) marked for the prompt
    cache -- in the system text and in the first user message -- by the same
    rule as every other cached prompt (``doubleword_provider._dw_declared_tiers``:
    a tier is marked once its reuse has been seen within the cache's lifetime,
    and only when a prefix its size is one this model caches). Returns the
    request and how many characters (tools, then text) stand ahead of its last
    cache point, for :func:`note_cache_outcome` (0: nothing marked). Undeclared
    text, or a lifetime of 0 (``claude_lane.cache_lifetime_s``), is left as it
    is. The text is byte-identical however it is marked. NEVER raises."""
    out: Dict[str, Any] = dict(request)
    try:
        lifetime = cache_lifetime_s()
        if lifetime <= 0:
            return out, 0
        from backend.core import prompt_layout
        from backend.core.ouroboros.governance.doubleword_provider import _dw_declared_tiers

        model = str(out.get("model") or "")
        scope = f"claude|{model}"
        ahead = len(prompt_layout.tools_bytes(out.get("tools"))) if out.get("tools") else 0
        marked = 0

        def mark(text: Any) -> Any:
            nonlocal marked
            ends = prompt_layout.declared(text)
            if not ends:
                return None
            blocks = _dw_declared_tiers(text, ends, model=model, tools_chars=ahead, scope=scope, ttl_s=lifetime)
            if blocks is None:
                return None
            standing = 0
            for block in blocks:
                standing += len(block.get("text") or "")
                if block.get("cache_control"):
                    marked = ahead + standing
            return _text_blocks(blocks)

        system = out.get("system")
        if isinstance(system, str):
            blocks = mark(system)
            if blocks is not None:
                out["system"] = blocks
            ahead += len(system)
        messages = out.get("messages")
        if isinstance(messages, list) and messages and isinstance(messages[0], Mapping) \
                and messages[0].get("role") == "user" and isinstance(messages[0].get("content"), str):
            blocks = mark(messages[0]["content"])
            if blocks is not None:
                out["messages"] = [{**messages[0], "content": blocks}, *messages[1:]]
        return out, marked
    except Exception:  # noqa: BLE001 -- caching plumbing NEVER breaks a call
        logger.debug("[ClaudeLane] cache marking skipped", exc_info=True)
        return dict(request), 0


def note_cache_outcome(model: str, marked_chars: int, usage: Any) -> None:
    """What a request marked at *marked_chars* (:func:`cache_marked`) read from
    the cache and wrote to it -- teaching the size under which this model
    caches nothing (``doubleword_provider.dw_cache_outcome``). NEVER raises."""
    try:
        if marked_chars <= 0 or usage is None:
            return
        from backend.core.ouroboros.governance.doubleword_provider import dw_cache_outcome
        dw_cache_outcome(str(model or ""), int(marked_chars), usage_as_reported(usage))
    except Exception:  # noqa: BLE001
        pass


def _arguments(raw: Any) -> Dict[str, Any]:
    """An earlier call's arguments as an object ({} when they were not one:
    history is shown, never executed from)."""
    if isinstance(raw, Mapping):
        return dict(raw)
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return dict(value) if isinstance(value, Mapping) else {}


#: Combinators Anthropic's ``input_schema`` does not take at its top level
#: (400: "input_schema does not support oneOf, allOf, or anyOf at the top level").
_TOP_LEVEL_COMBINATORS = ("anyOf", "oneOf", "allOf")


def _input_schema(parameters: Any, description: str) -> "tuple[Dict[str, Any], str]":
    """A function tool's parameters as an ``input_schema``, and its
    description. A contract's "at least one of these arguments"
    (``ActionContract.one_of``: a top-level ``anyOf`` of ``required`` lists)
    cannot be said in the schema here, so it is said in the description, in
    the schema's own names; the rule itself is still enforced where the call
    is admitted (``DeepTask.admit_plan``), as for every model."""
    schema = dict(parameters) if isinstance(parameters, Mapping) else {"type": "object", "properties": {}}
    said = description
    for combinator in _TOP_LEVEL_COMBINATORS:
        branches = schema.pop(combinator, None)
        names = [str(name) for branch in branches or () if isinstance(branch, Mapping)
                 for name in branch.get("required") or ()]
        if names:
            rule = {"anyOf": "at least one of", "oneOf": "exactly one of", "allOf": "all of"}[combinator]
            said = f"{said} Give {rule}: {', '.join(dict.fromkeys(names))}.".strip()
    return schema, said


def turns(said: Any) -> "tuple[List[Dict[str, Any]], List[Dict[str, Any]]]":
    """Messages in the OpenAI-compatible shape as Anthropic ``(system, messages)``:
    consecutive turns of one role joined, tool results as the user's turn. For
    every Claude request built from that shape (this lane's, sight's lanes)."""
    system: List[Dict[str, Any]] = []
    messages: List[Dict[str, Any]] = []

    def add(role: str, blocks: List[Dict[str, Any]]) -> None:
        if not blocks:
            return
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)          # one turn: what several tools returned, together
        else:
            messages.append({"role": role, "content": list(blocks)})

    media = _Media()
    for message in said:
        if not isinstance(message, Mapping):
            continue
        role, content = message.get("role"), message.get("content")
        if role == "system":
            system.extend(_content_blocks(content, None))
        elif role == "tool":
            add("user", [{"type": "tool_result", "tool_use_id": str(message.get("tool_call_id") or ""),
                          "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)}])
        elif role == "assistant":
            blocks = _content_blocks(content, None)
            for call in message.get("tool_calls") or ():
                function = (call or {}).get("function") or {}
                blocks.append({"type": "tool_use", "id": str(call.get("id") or ""), "name": str(function.get("name") or ""),
                               "input": _arguments(function.get("arguments"))})
            add("assistant", blocks)
        elif role == "user":
            add("user", _content_blocks(content, media))
    return system, messages


def bounded_limit(own: Any, bound: int) -> int:
    """What a request may write: its own limit, never past its job's bound in
    the policy (``claude_lane.jobs.<job>.max_tokens``: the room that kind of
    answer gets, whoever asks); the bound alone when the request names none.
    0: neither says (refused by the caller)."""
    try:
        own = max(0, int(own or 0))
    except (TypeError, ValueError):
        own = 0
    return min(own, bound) if own and bound > 0 else (own or max(0, bound))


def request_from(body: Mapping[str, Any], job: str = "") -> Dict[str, Any]:
    """The lane's request *body* (OpenAI-compatible: what its own provider is
    sent) as the arguments of ``messages.stream``, asked the way the policy
    asks *job*. Raises ``ValueError`` on a body with no model, nothing to
    answer, or no token limit from the request or the policy."""
    model = str(body.get("model") or "")
    if not model:
        raise ValueError("the request names no model")
    system, messages = turns(body.get("messages") or ())
    if not messages or messages[0]["role"] != "user":
        raise ValueError("the request has no user message to answer")
    asked = how_asked(job)
    limit = bounded_limit(body.get("max_tokens"), asked["max_tokens"])
    if limit <= 0:
        raise ValueError(f"no limit on what may be written: the request names none and the policy none for {job or 'this job'}")
    request: Dict[str, Any] = {"model": model, "max_tokens": limit, "messages": messages}
    if system:
        request["system"] = system
    tools = []
    for tool in body.get("tools") or ():
        function = (tool or {}).get("function") if isinstance(tool, Mapping) else None
        if not isinstance(function, Mapping) or not function.get("name"):
            continue
        schema, said = _input_schema(function.get("parameters"), str(function.get("description") or ""))
        tools.append({"name": str(function["name"]), "description": said, "input_schema": schema,
                      "eager_input_streaming": True})
    if tools:
        request["tools"] = tools
        request["tool_choice"] = {"type": "auto"}
    return asked_as(request, job, asked)


def asked_as(request: Dict[str, Any], job: str = "", asked: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """An Anthropic *request* (its model final) asked the way the policy asks
    *job* -- its thinking mode and its effort (:func:`how_asked`; *asked*: that
    answer, when the caller already holds it) -- then made to fit what its
    MODEL accepts (``core.model_profile``). For every place a Claude request is
    assembled for a job, whatever shape its words came in."""
    asked = how_asked(job) if asked is None else asked
    if asked["thinking"]:
        request["thinking"] = {"type": asked["thinking"]}
    if asked["effort"]:
        # (This SDK release has no ``output_config`` argument of its own: sent in the body.)
        request["extra_body"] = {"output_config": {"effort": asked["effort"]}}
    # Asked the way the JOB asks; sent the way its MODEL accepts (core.model_profile).
    from backend.core import model_profile
    return model_profile.normalized(request, job=job)[0]


def usage_as_reported(usage: Any) -> Dict[str, Any]:
    """Anthropic's usage in the shape the lane prices: the whole prompt, of
    which so many were read from cache and so many written to it."""
    def count(name: str) -> int:
        try:
            return max(0, int(getattr(usage, name, 0) or 0))
        except (TypeError, ValueError):
            return 0
    read, written = count("cache_read_input_tokens"), count("cache_creation_input_tokens")
    return {"prompt_tokens": count("input_tokens") + read + written, "completion_tokens": count("output_tokens"),
            "prompt_tokens_details": {"cached_tokens": read}, "cache_creation_input_tokens": written}


class ClaudeLaneTransport:
    """``stream_completion`` as the lane's own provider has it, answered by a
    Claude model through the lane's one Anthropic client."""

    def __init__(self, client: Any = None) -> None:
        self._client = client

    def _the_client(self) -> Any:
        if self._client is None:
            from backend.core.voice_brain_lane import claude_client
            self._client = claude_client()
        return self._client

    async def stream_completion(self, body: Dict[str, Any], *, caller_id: str, first_chunk_timeout_s: float,
                                inter_chunk_timeout_s: Optional[float] = None,
                                think_budget_s: Optional[float] = None, spend_scope: Any = None,
                                job: str = "") -> AsyncIterator[Any]:
        from contextlib import nullcontext

        from backend.core.ouroboros.governance.doubleword_provider import StreamDelta
        from backend.core.ouroboros.governance.reasoning_stream import StreamedToolCall
        from backend.core.ouroboros.governance.stream_rupture import stream_inter_chunk_timeout_s
        from backend.core.voice_brain_lane import BrainFault

        try:
            request = request_from(body, job)
        except ValueError as exc:
            raise BrainFault("malformed", f"{caller_id}: {exc}") from exc
        between = float(inter_chunk_timeout_s if inter_chunk_timeout_s is not None else stream_inter_chunk_timeout_s())
        calls: Dict[int, Any] = {}
        counted: Dict[str, Any] = {}                 # the request's usage as far as the provider has said

        def so_far() -> tuple:
            return tuple(calls[index] for index in sorted(calls))

        def counts(usage: Any) -> Optional[Dict[str, Any]]:
            """*usage* folded into what is known; the whole, when it added anything."""
            if usage is None:
                return None
            said = usage_as_reported(usage)
            before = dict(counted)
            for key in ("prompt_tokens", "completion_tokens", "cache_creation_input_tokens"):
                counted[key] = max(int(counted.get(key) or 0), int(said.get(key) or 0))
            counted["prompt_tokens_details"] = {"cached_tokens": max(
                int((counted.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
                int(said["prompt_tokens_details"]["cached_tokens"]))}
            return dict(counted) if counted != before else None

        try:
            with (spend_scope or nullcontext)():
                opened = self._the_client().messages.stream(**request)
            async with opened as events:
                stream = events.__aiter__()
                began = time.monotonic()
                answering = False                    # has the ANSWER begun (words or a tool call)?
                thinking_since: Optional[float] = None
                while True:
                    now = time.monotonic()
                    if answering:
                        allowed = between
                    else:
                        # Until the answer begins: the first-chunk budget for it,
                        # never more than the gap allowed between two events --
                        # and, once it thinks, no longer thinking than its budget.
                        allowed = min(between, first_chunk_timeout_s - (now - began)) if thinking_since is None \
                            else between
                        if thinking_since is not None and think_budget_s:
                            allowed = min(allowed, float(think_budget_s) - (now - thinking_since))
                    if allowed <= 0:
                        raise asyncio.TimeoutError()
                    try:
                        event = await asyncio.wait_for(stream.__anext__(), allowed)
                    except StopAsyncIteration:
                        break
                    kind = getattr(event, "type", "")
                    if kind == "message_start":
                        # The prompt's exact counts (and what was read from and
                        # written to the cache), before a word is written: a
                        # request cut short from here on is settled on them.
                        usage = counts(getattr(getattr(event, "message", None), "usage", None))
                        if usage is not None:
                            yield StreamDelta(usage=usage)
                    elif kind == "message_delta":
                        usage = counts(getattr(event, "usage", None))
                        if usage is not None:
                            yield StreamDelta(usage=usage)
                    elif kind == "content_block_start":
                        block = getattr(event, "content_block", None)
                        if getattr(block, "type", "") == "tool_use":
                            index = int(getattr(event, "index", len(calls)))
                            calls[index] = StreamedToolCall(index=index, call_id=str(getattr(block, "id", "") or ""),
                                                            name=str(getattr(block, "name", "") or ""))
                            answering = True
                            yield StreamDelta(tool_call_fragment=True, partial_calls=so_far())
                    elif kind == "content_block_delta":
                        delta = getattr(event, "delta", None)
                        what = getattr(delta, "type", "")
                        if what == "text_delta" and getattr(delta, "text", ""):
                            answering = True
                            yield StreamDelta(content=delta.text)
                        elif what == "thinking_delta" and getattr(delta, "thinking", ""):
                            if thinking_since is None:
                                thinking_since = time.monotonic()
                            yield StreamDelta(reasoning=delta.thinking)
                        elif what == "input_json_delta":
                            call = calls.get(int(getattr(event, "index", -1)))
                            if call is not None and getattr(delta, "partial_json", ""):
                                call.arguments += delta.partial_json
                                answering = True
                                yield StreamDelta(tool_call_fragment=True, partial_calls=so_far())
                final = await asyncio.wait_for(events.get_final_message(), between)
        except asyncio.TimeoutError as exc:      # (a stop is not an Exception: it passes through untouched)
            waited = "thinking with no answer" if thinking_since is not None and not answering else \
                ("no answer begun" if not answering else "nothing more")
            raise BrainFault("stall", f"{caller_id}: {waited} within its budget") from exc
        except BrainFault:
            raise
        except Exception as exc:  # noqa: BLE001 -- every SDK error is one of the lane's fault kinds
            raise fault_of(exc, caller_id) from exc
        reason = str(getattr(final, "stop_reason", "") or "")
        if reason == "refusal":
            details = getattr(final, "stop_details", None)
            raise BrainFault("server", f"{caller_id}: the model declined "
                                       f"({getattr(details, 'category', None) or 'no category given'})")
        counts(getattr(final, "usage", None))
        yield StreamDelta(final=True, tool_calls=so_far(), finish_reason=_FINISH.get(reason, reason or "stop"),
                          usage=dict(counted) if counted else None)


def transport(_decision: Any = None) -> ClaudeLaneTransport:
    """The lane's transport factory for this provider (``voice_brain_lane.stream_transport``)."""
    return ClaudeLaneTransport()


__all__ = ["ClaudeLaneTransport", "PROVIDER", "cache_lifetime_s", "cache_marked", "fault_of", "how_asked",
           "note_cache_outcome", "request_from", "transport", "turns", "usage_as_reported"]
