"""Every DoubleWord request the Ouroboros engine makes goes through the one paid seam.

The engine reaches DoubleWord through ONE HTTP session
(``DoublewordProvider._get_session``), which other parts of the engine borrow
(semantic triage, the cognition lanes, the preflight probe). That session is
built with :func:`middleware` as an aiohttp client middleware, so every
request on it -- whoever sent it -- is decided here:

* ``POST .../chat/completions`` is one paid call (``voice_brain_lane.paid_call``):
  the switches, the price table, the spend ledger and its pools, the goal's
  budget (``metered_claude._paid``: job ``ouroboros:<purpose>``), and the
  redactor -- its words leave as the seam sanitized them. Held at its ceiling
  at the tier it asked for (``service_tier: priority`` is DoubleWord's
  realtime tier; without it, the async tier), then settled at the usage the
  provider reports: from the JSON body, or from a stream's last chunk
  (``stream_options.include_usage`` is asked for), or -- a stream cut short --
  at its prompt and what it had written. A request the provider refuses with
  a status is released: it was not billed.
* A batch (``POST .../files``, ``POST .../batches``) is metered where it is
  submitted (:func:`batch_scope`, held for the batch's window and named by its
  id); the same requests outside such a scope are refused, never sent unseen.
* Everything else (reading a batch, its results, the model list, a cancel)
  costs nothing and passes through.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from contextvars import ContextVar
from typing import Any, Dict, Optional, Set

logger = logging.getLogger(__name__)

PROVIDER = "doubleword"
#: DoubleWord's realtime tier is asked for by this body field (doubleword_provider.apply_rt_service_tier).
_RT_TIER_FIELD, _RT_TIER = "service_tier", "priority"

_batch_scope: ContextVar[bool] = ContextVar("ouroboros_dw_batch_scope", default=False)
_finishing: Set["asyncio.Task[Any]"] = set()
#: The tap reading each tapped stream (by the reader's id; dropped when its stream ends).
_TAPS: Dict[int, "_StreamTap"] = {}
_TAPPED: Dict[type, type] = {}


def _tapped_class(reader: type) -> type:
    """*reader* (aiohttp's StreamReader) with what is fed to it read by its tap."""
    found = _TAPPED.get(reader)
    if found is None:
        def feed_data(self: Any, data: bytes, *args: Any) -> None:
            tap = _TAPS.get(id(self))
            if tap is not None:
                tap._read(data)
            reader.feed_data(self, data, *args)

        def feed_eof(self: Any) -> None:
            reader.feed_eof(self)
            tap = _TAPS.pop(id(self), None)
            if tap is not None:
                tap._finish(None)

        def set_exception(self: Any, exc: BaseException, *args: Any) -> None:
            reader.set_exception(self, exc, *args)
            tap = _TAPS.pop(id(self), None)
            if tap is not None:
                tap._finish(exc)
        found = type(f"Metered{reader.__name__}", (reader,), {"__slots__": (), "feed_data": feed_data,
                                                               "feed_eof": feed_eof, "set_exception": set_exception})
        _TAPPED[reader] = found
    return found


@contextlib.contextmanager
def batch_scope():
    """The batch requests made inside are the caller's to meter (it holds the
    batch on the seam itself: :func:`hold_batch`)."""
    token = _batch_scope.set(True)
    try:
        yield
    finally:
        _batch_scope.reset(token)


def batch_ttl_s(window: str) -> Optional[float]:
    """How long a DoubleWord batch's hold waits: the completion window the
    batch was given (``"1h"``, ``"24h"``, ``"90m"``, ``"3600s"``), then the
    ledger's own hold TTL to read its result. None when the window cannot be
    read (then the ledger's TTL alone)."""
    from backend.core import spend_ledger

    text = str(window or "").strip().lower()
    units = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
    try:
        seconds = float(text[:-1]) * units[text[-1]] if text and text[-1] in units else float(text)
    except (ValueError, KeyError):
        return None
    return seconds + spend_ledger.hold_ttl_s() if seconds > 0 else None


async def settle_batch(batch_id: str, usage: Any) -> bool:
    """A DoubleWord batch's result was read: its hold becomes what *usage*
    (the result's OpenAI-compatible report) costs at the batch rate."""
    from backend.core.paid_prices import usage_from_openai
    from backend.core.voice_brain_lane import settle_handed_over

    return await settle_handed_over(batch_id, usage_from_openai(usage or {}), "batch")


def open_session(**kwargs: Any) -> Any:
    """An aiohttp session to DoubleWord for engine code that cannot borrow the
    provider's own (a probe, an evaluator): every request on it is decided by
    :func:`middleware`, as on the provider's."""
    import aiohttp

    return aiohttp.ClientSession(middlewares=(middleware,), **kwargs)


def _kind(method: str, path: str) -> str:
    path = path.rstrip("/")
    if method == "POST" and path.endswith("/chat/completions"):
        return "chat"
    if method == "POST" and (path.endswith("/files") or path.endswith("/batches")):
        return "batch"
    return "free"


def mode_of(body: Dict[str, Any]) -> str:
    """The price mode a body asks for: DoubleWord's realtime tier, or its async one."""
    return "realtime" if str(body.get(_RT_TIER_FIELD) or "") == _RT_TIER else "async"


def _words(body: Dict[str, Any]) -> Dict[str, Any]:
    return {"messages": body.get("messages") or []}


def _out_cap(body: Dict[str, Any]) -> int:
    for key in ("max_completion_tokens", "max_tokens"):
        if body.get(key):
            return int(body[key])
    return 0


def _refuse(what: str) -> Exception:
    from backend.core.voice_brain_lane import BrainFault

    return BrainFault("not_configured", f"{what} is not metered for Ouroboros: nothing is sent unseen")


class _StreamTap:
    """Reads a streamed answer as it arrives (the provider's usage, what was
    written) and ends its paid call when the stream ends, however it ends.

    aiohttp's ``StreamReader`` has slots, so nothing can be set on it; the
    response's reader is retyped to :func:`_tapped_class` (a subclass with no
    slots of its own), which tells the tap what is fed to it."""

    def __init__(self, cm: Any, paid: Any, content: Any) -> None:
        self._cm, self._paid = cm, paid
        self._pending, self._done = b"", False
        _TAPS[id(content)] = self
        content.__class__ = _tapped_class(type(content))
        # What arrived before the tap: read as it stands (the caller has read nothing yet).
        for chunk in list(getattr(content, "_buffer", ()) or ()):
            self._read(bytes(chunk))
        failed = content.exception()
        if failed is not None or content.is_eof():
            _TAPS.pop(id(content), None)
            self._finish(failed)

    def _read(self, data: bytes) -> None:
        from backend.core.paid_prices import usage_from_openai

        self._pending += data
        *lines, self._pending = self._pending.split(b"\n")
        for line in lines:
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            raw = line[5:].strip()
            if not raw or raw == b"[DONE]":
                continue
            try:
                chunk = json.loads(raw)
            except ValueError:
                continue
            for choice in chunk.get("choices") or ():
                delta = choice.get("delta") or {}
                for key in ("content", "reasoning_content", "reasoning"):
                    if isinstance(delta.get(key), str):
                        self._paid.emitted(delta[key])
                for call in delta.get("tool_calls") or ():
                    self._paid.emitted(json.dumps(call))
            if chunk.get("usage"):
                self._paid.report(usage_from_openai(chunk["usage"]))

    def _finish(self, exc: Optional[BaseException]) -> None:
        if self._done:
            return
        self._done = True
        task = asyncio.get_running_loop().create_task(self._close(exc))
        _finishing.add(task)
        task.add_done_callback(_finishing.discard)

    async def _close(self, exc: Optional[BaseException]) -> None:
        try:
            if exc is None:
                await self._cm.__aexit__(None, None, None)
            else:
                await self._cm.__aexit__(type(exc), exc, exc.__traceback__)
        except BaseException:  # noqa: BLE001 -- the stream's own error is the caller's; the hold was closed
            pass


async def middleware(request: Any, handler: Any) -> Any:
    """The aiohttp client middleware on the engine's DoubleWord session."""
    kind = _kind(request.method, request.url.path)
    from backend.core.voice_brain_lane import open_call
    if kind == "free" or open_call() is not None:
        # A read is free; a request made inside a paid call (the assistant's
        # voice lane, a metered batch) is that call's -- held and sanitized already.
        return await handler(request)
    if kind == "batch":
        if not _batch_scope.get():
            raise _refuse(f"a DoubleWord batch request ({request.url.path}) outside a metered batch")
        return await handler(request)
    raw = await request.body.as_bytes() if request.body else b""
    try:
        body = json.loads(raw or b"{}")
    except ValueError as exc:
        raise _refuse("a chat completion whose body is not JSON") from exc
    from backend.core.ouroboros.governance import finishing_money, metered_claude

    streamed = bool(body.get("stream"))
    if streamed:
        body.setdefault("stream_options", {"include_usage": True})
    # Not published: a stream's call outlives this request, and the caller's
    # next request is its own (open_call must not answer for it).
    cm = metered_claude._paid(body, payload=_words(body), max_output_tokens=_out_cap(body), mode=mode_of(body), provider=PROVIDER,
               publish=False, finishing=await finishing_money.may_use())
    paid = await cm.__aenter__()
    try:
        await request.update_body(json.dumps({**body, **paid.payload}).encode("utf-8"))
        paid.sent()
        response = await handler(request)
        if response.status >= 400:
            paid.refused_by_provider()                     # answered with a status before generating: not billed
            await cm.__aexit__(None, None, None)
            return response
        if streamed:
            _StreamTap(cm, paid, response.content)         # ends the call when the stream ends
            entry = getattr(paid, "preemption", None)
            if entry is not None:
                # Handed back to its reader: stopped by the reader's next read raising the yield.
                from backend.core.ouroboros.governance.live_preemption import yield_error
                content = response.content
                entry.stop_with(lambda: content.set_exception(yield_error(entry.op_id)))
            return response
        report = await response.json(content_type=None)    # read once; the caller reads the same body
        from backend.core.paid_prices import usage_from_openai
        if isinstance(report, dict) and report.get("usage"):
            paid.report(usage_from_openai(report["usage"]))
    except BaseException as exc:
        await cm.__aexit__(type(exc), exc, exc.__traceback__)
        raise
    await cm.__aexit__(None, None, None)
    return response


__all__ = ["PROVIDER", "batch_scope", "batch_ttl_s", "middleware", "mode_of", "open_session", "settle_batch"]
