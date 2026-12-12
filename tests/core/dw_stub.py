"""An in-process DoubleWord: ``/v1/models`` and streaming ``/v1/chat/completions``
over real HTTP on loopback, so the provider's own transport is what is tested.

A test scripts what each request streams back -- realistic OpenAI-shape SSE:
``reasoning_content`` deltas, content in pieces, ``tool_calls`` whose
arguments arrive in fragments, keep-alive comments, ``[DONE]``, stalls,
malformed lines, HTTP refusals -- and reads back what was asked and whether
the client closed the stream early. No network, no model.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional

from aiohttp import web


# ------------------------------------------------------------------- SSE pieces
def chunk(delta: Dict[str, Any], finish: Optional[str] = None, usage: Optional[dict] = None) -> tuple:
    event: Dict[str, Any] = {"id": "chatcmpl-stub", "object": "chat.completion.chunk",
                             "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage is not None:
        event["usage"] = usage
    return ("data", event)


def done() -> tuple:
    return ("raw", "data: [DONE]\n\n")


def keepalive() -> tuple:
    return ("raw", ": keep-alive\n\n")


def sleep(seconds: float) -> tuple:
    return ("sleep", seconds)


def malformed() -> tuple:
    return ("raw", "data: {not json\n\n")


USAGE = {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70}


def say(text: str, *, think: str = "", pieces: int = 3, gap: float = 0.0) -> List[tuple]:
    """A streamed answer: optional thinking, then *text* in *pieces*."""
    out: List[tuple] = [keepalive()]
    if think:
        out.append(chunk({"role": "assistant", "reasoning_content": think}))
    size = max(1, len(text) // pieces + 1)
    for i in range(0, len(text), size):
        if gap:
            out.append(sleep(gap))
        out.append(chunk({"content": text[i:i + size]}))
    out += [chunk({}, finish="stop", usage=USAGE), done()]
    return out


def call(name: str, args: Any, *, content: str = "", think: str = "", call_id: str = "call_1",
         raw_args: Optional[str] = None) -> List[tuple]:
    """A streamed tool call: its arguments arrive in fragments."""
    out: List[tuple] = []
    if think:
        out.append(chunk({"role": "assistant", "reasoning_content": think}))
    if content:
        out.append(chunk({"content": content}))
    text = raw_args if raw_args is not None else json.dumps(args)
    out.append(chunk({"tool_calls": [{"index": 0, "id": call_id, "type": "function",
                                      "function": {"name": name, "arguments": ""}}]}))
    step = max(1, len(text) // 4 + 1)
    for i in range(0, len(text), step):
        out.append(chunk({"tool_calls": [{"index": 0, "function": {"arguments": text[i:i + step]}}]}))
    out += [chunk({}, finish="tool_calls", usage=USAGE), done()]
    return out


def calls(*named: tuple) -> List[tuple]:
    """Several tool calls in ONE streamed reply (``(name, args)`` pairs), as a
    model makes parallel calls: each under its own index."""
    out: List[tuple] = []
    for index, (name, args) in enumerate(named):
        out.append(chunk({"tool_calls": [{"index": index, "id": f"call_{index + 1}", "type": "function",
                                          "function": {"name": name, "arguments": ""}}]}))
        out.append(chunk({"tool_calls": [{"index": index, "function": {"arguments": json.dumps(args)}}]}))
    out += [chunk({}, finish="tool_calls", usage=USAGE), done()]
    return out


def refuse(status: int, body: str = "", headers: Optional[Dict[str, str]] = None) -> List[tuple]:
    return [("status", status, body or json.dumps({"error": {"message": f"stub {status}"}}),
             headers or {})]


# ------------------------------------------------------------------- the server
@dataclass
class Exchange:
    kind: str
    body: Dict[str, Any]
    headers: Dict[str, str]
    started: float = field(default_factory=time.monotonic)
    finished: bool = False
    closed_early: bool = False
    ended: float = 0.0

    @property
    def system(self) -> str:
        """The system prompt's text, whatever its wire shape: a string, or
        blocks (its stable front marked for the prompt cache, then its tail --
        ``doubleword_provider.dw_cache_stable_system``)."""
        content = (self.body.get("messages") or [{}])[0].get("content")
        if isinstance(content, list):
            return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        return str(content or "")


#: How a request is told apart: (model role, tools offered, system prompt).
Classifier = Callable[[Dict[str, Any]], str]


def default_kind(body: Dict[str, Any], fast: str, deep: str) -> str:
    tools = {t["function"]["name"] for t in body.get("tools") or []}
    content = (body.get("messages") or [{}])[0].get("content")
    system = ("".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
              if isinstance(content, list) else str(content or ""))
    if body.get("model") == fast:
        if "delegate" in tools:
            return "turn"
        if "the one action you just took" in system:
            return "reflex"
        return "summary" if "how their request went" in system else "progress"
    if "decide_step" in tools:
        return "decide"
    return "plan"


class StubDW:
    """``async with StubDW(fast, deep) as dw:`` -- then ``dw.script("turn", ...)``."""

    def __init__(self, fast: str = "test/fast", deep: str = "test/deep",
                 catalog: Optional[List[str]] = None) -> None:
        self.fast, self.deep = fast, deep
        self.catalog = list(catalog) if catalog is not None else [fast, deep]
        self.scripts: Dict[str, Deque[Any]] = {}
        self.exchanges: List[Exchange] = []
        self.model_gets = 0
        self.models_status = 200
        self._runner: Optional[web.AppRunner] = None
        self.url = ""

    def script(self, kind: str, *responses: Any) -> "StubDW":
        """Queue responses (lists of SSE actions, or callables of the body
        returning one) for requests of *kind*."""
        self.scripts.setdefault(kind, deque()).extend(responses)
        return self

    def of(self, kind: str) -> List[Exchange]:
        return [e for e in self.exchanges if e.kind == kind]

    async def __aenter__(self) -> "StubDW":
        app = web.Application()
        app.router.add_get("/v1/models", self._models)
        app.router.add_post("/v1/chat/completions", self._chat)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self.url = f"http://127.0.0.1:{port}/v1"
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    async def _models(self, request: web.Request) -> web.Response:
        self.model_gets += 1
        if self.models_status != 200:
            return web.Response(status=self.models_status, text="no")
        return web.json_response({"object": "list", "data": [
            {"id": m, "object": "model", "owned_by": "stub"} for m in self.catalog]})

    async def _chat(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        kind = default_kind(body, self.fast, self.deep)
        exchange = Exchange(kind=kind, body=body, headers=dict(request.headers))
        self.exchanges.append(exchange)
        queue = self.scripts.get(kind)
        if not queue:
            return web.Response(status=500, text=f"stub: nothing scripted for {kind}")
        actions = queue.popleft()
        if callable(actions):
            actions = actions(body)
        if actions and actions[0][0] == "status":
            _, status, text, headers = actions[0]
            exchange.finished = True
            return web.Response(status=status, text=text, headers=headers)
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        try:
            for action in actions:
                if action[0] == "sleep":
                    # A client that hung up is noticed while waiting, not at
                    # the next write (aiohttp does not cancel the handler).
                    until = time.monotonic() + action[1]
                    while time.monotonic() < until:
                        if request.transport is None or request.transport.is_closing():
                            raise ConnectionResetError("client closed")
                        await asyncio.sleep(0.02)
                elif action[0] == "data":
                    await resp.write(f"data: {json.dumps(action[1])}\n\n".encode())
                else:
                    await resp.write(action[1].encode())
            await resp.write_eof()
            exchange.finished = True
        except (ConnectionResetError, asyncio.CancelledError):
            exchange.closed_early = True
            raise
        finally:
            exchange.ended = time.monotonic()
            if not exchange.finished:
                exchange.closed_early = True
        return resp
