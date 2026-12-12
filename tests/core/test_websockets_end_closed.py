"""Every websocket handler ends with its socket closed.

Measured 2026-11-21 (uvicorn 0.38, websockets 15, loopback): a handler that
returns without sending a close frame leaves the connection open and still
answering pings, so the client holds a live-looking socket nothing will write
to again. Seventeen handlers here ended that way on an error, on an idle
timeout, or both. ``backend.core.websocket_close`` is the one way out; these
tests hold its behaviour, and a reading of every handler's source holds that
each one goes through it.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union

import pytest
from fastapi import FastAPI, WebSocket
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect, WebSocketState

from backend.core import websocket_close as wc

REPO = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------
# What the client sees
# --------------------------------------------------------------------------

def _code_seen(handler) -> Tuple[int, str]:
    app = FastAPI()
    app.add_api_websocket_route("/t", handler)
    with TestClient(app).websocket_connect("/t") as client:
        with pytest.raises(WebSocketDisconnect) as closed:
            client.receive_json()
    return closed.value.code, closed.value.reason or ""


def test_a_handler_that_simply_finishes_closes_as_normal():
    async def handler(websocket: WebSocket):
        await websocket.accept()
        try:
            pass  # e.g. the idle timeout broke the loop
        finally:
            await wc.ended(websocket)

    assert _code_seen(handler) == (1000, "")


def test_a_caught_error_closes_as_the_servers_failure_and_names_only_its_kind():
    async def handler(websocket: WebSocket):
        await websocket.accept()
        try:
            raise RuntimeError("/Users/someone/secret/path and a key")
        except Exception as exc:  # noqa: BLE001
            assert await wc.close_after_error(websocket, exc) is True
        finally:
            # Already told: the second word is never sent.
            assert await wc.ended(websocket) is False

    assert _code_seen(handler) == (1011, "server error: RuntimeError")


def test_an_error_passing_through_the_finally_closes_as_the_servers_failure():
    seen: List[bool] = []

    async def handler(websocket: WebSocket):
        await websocket.accept()
        try:
            raise KeyError("boom")
        except KeyError:
            try:
                raise
            finally:
                seen.append(await wc.ended(websocket))

    app = FastAPI()
    app.add_api_websocket_route("/t", handler)
    with pytest.raises(KeyError):
        with TestClient(app).websocket_connect("/t") as client:
            with pytest.raises(WebSocketDisconnect) as closed:
                client.receive_json()
            assert closed.value.code == 1011
            assert closed.value.reason == "server error: KeyError"
    assert seen == [True]


def test_a_peer_that_already_left_is_not_written_to():
    left: List[bool] = []

    async def handler(websocket: WebSocket):
        await websocket.accept()
        try:
            await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            left.append(websocket.client_state is WebSocketState.DISCONNECTED)
            left.append(await wc.ended(websocket))

    app = FastAPI()
    app.add_api_websocket_route("/t", handler)
    with TestClient(app).websocket_connect("/t"):
        pass  # the client closes first
    assert left == [True, False]


# --------------------------------------------------------------------------
# The close itself: guarded, bounded, silent
# --------------------------------------------------------------------------

class _Socket:
    """A stand-in with the two states the module reads."""

    def __init__(self, *, close=None):
        self.application_state = WebSocketState.CONNECTED
        self.client_state = WebSocketState.CONNECTED
        self.closes: List[Tuple[int, str]] = []
        self._close = close

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closes.append((code, reason))
        self.application_state = WebSocketState.DISCONNECTED
        if self._close is not None:
            await self._close()


def _run(coro):
    return asyncio.run(coro)


def test_a_socket_this_side_already_closed_is_left_alone():
    sock = _Socket()

    async def go():
        assert await wc.close(sock, wc.SERVER_ERROR, "first") is True
        assert await wc.close(sock, wc.NORMAL) is False
        assert await wc.close_after_error(sock, "again") is False
        assert await wc.ended(sock) is False

    _run(go())
    assert sock.closes == [(1011, "first")]


def test_a_peer_that_never_answers_the_close_cannot_hold_the_handler(monkeypatch):
    monkeypatch.setenv("JARVIS_WS_CLOSE_TIMEOUT_S", "0.05")
    closes: List[Tuple[int, str]] = []

    async def go():
        never = asyncio.Event()
        sock = _Socket(close=never.wait)
        sock.closes = closes
        loop = asyncio.get_running_loop()
        began = loop.time()
        sent = await wc.close_after_error(sock, RuntimeError("x"))
        return sent, loop.time() - began

    sent, took = _run(go())
    assert sent is False
    assert took < 1.0
    # The frame was written before the wait, and nothing writes it twice.
    assert closes == [(1011, "server error: RuntimeError")]


def test_a_close_that_fails_never_replaces_the_callers_error():
    async def broken():
        raise RuntimeError("Cannot call send once a close message has been sent")

    sock = _Socket(close=broken)
    assert _run(wc.close_after_error(sock, ValueError("the real one"))) is False


def test_a_cancelled_handler_says_going_away_and_stays_cancelled():
    sock = _Socket()

    async def handler():
        try:
            await asyncio.Event().wait()
        finally:
            await wc.ended(sock)

    async def go():
        task = asyncio.ensure_future(handler())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return task.cancelled()

    assert _run(go()) is True
    assert sock.closes == [(1001, "server going away")]


def test_cancellation_during_the_close_is_not_swallowed():
    async def go():
        gate = asyncio.Event()

        async def hang():
            await gate.wait()

        sock = _Socket(close=hang)
        task = asyncio.ensure_future(wc.close(sock, wc.NORMAL))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _run(go())


def test_a_reason_is_cut_to_what_a_close_frame_carries_on_a_character_boundary():
    long = "é" * 100  # 200 bytes
    cut = wc.fit(long)
    assert len(cut.encode("utf-8")) <= 123
    assert cut == "é" * 61
    assert wc.fit("short") == "short"


def test_the_reason_never_carries_the_errors_message():
    assert wc.reason_for(OSError("/private/key.pem unreadable")) == "server error: OSError"
    assert wc.reason_for("service not available") == "service not available"


@pytest.mark.parametrize("raw", ["", "abc", "0", "-3"])
def test_a_bad_budget_falls_back_to_the_default(monkeypatch, raw):
    monkeypatch.setenv("JARVIS_WS_CLOSE_TIMEOUT_S", raw)
    assert wc.close_budget_s() == 2.0


def test_the_budget_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("JARVIS_WS_CLOSE_TIMEOUT_S", "0.5")
    assert wc.close_budget_s() == 0.5


# --------------------------------------------------------------------------
# Every handler goes through it
# --------------------------------------------------------------------------

# A handler whose last act is to hand its socket to a function in another
# file: the function's name and the file that defines it.
ELSEWHERE: Dict[str, str] = {
    "handle_connection": "backend/core/event_stream.py",
    "unified_websocket_endpoint": "backend/api/unified_websocket.py",
}

_MARKS = (".websocket(", "add_api_websocket_route(")

_Fn = Union[ast.AsyncFunctionDef, ast.FunctionDef]


def _called(node: ast.AST) -> Set[str]:
    names: Set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Name):
                names.add(sub.func.id)
            elif isinstance(sub.func, ast.Attribute):
                names.add(sub.func.attr)
    return names


def _functions(tree: ast.AST) -> Dict[str, _Fn]:
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))
    }


def _closers(functions: Dict[str, _Fn]) -> Set[str]:
    """``ended`` and every function of the file that calls it."""
    return {"ended"} | {name for name, fn in functions.items() if "ended" in _called(fn)}


def _ends_closed(fn: _Fn, closers: Set[str]) -> bool:
    return any(
        isinstance(node, ast.Try)
        and any(_called(stmt) & closers for stmt in node.finalbody)
        for node in ast.walk(fn)
    )


def _handed_to(fn: _Fn) -> Optional[str]:
    """The function a handler's last statement awaits, when it is given the
    handler's own socket."""
    last = fn.body[-1]
    if not (isinstance(last, ast.Expr) and isinstance(last.value, ast.Await)):
        return None
    call = last.value.value
    if not isinstance(call, ast.Call):
        return None
    if not any(isinstance(arg, ast.Name) and arg.id == "websocket" for arg in call.args):
        return None
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _handlers(tree: ast.AST, functions: Dict[str, _Fn]) -> List[_Fn]:
    found: List[_Fn] = []
    for fn in functions.values():
        for dec in fn.decorator_list:
            if (
                isinstance(dec, ast.Call)
                and isinstance(dec.func, ast.Attribute)
                and dec.func.attr == "websocket"
            ):
                found.append(fn)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_api_websocket_route"
            and len(node.args) > 1
        ):
            target = node.args[1]
            name = getattr(target, "attr", None) or getattr(target, "id", None)
            if name in functions and functions[name] not in found:
                found.append(functions[name])
    return found


def _takes_only_a_socket(fn: _Fn) -> bool:
    args = fn.args
    positional = [a.arg for a in args.posonlyargs + args.args if a.arg != "self"]
    required = positional[: len(positional) - len(args.defaults)] if args.defaults else positional
    required_kw = [a.arg for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is None]
    return required == ["websocket"] and not required_kw


def problems(source: str, path: str, read=None) -> List[str]:
    """What is wrong with the websocket handlers of one file."""
    tree = ast.parse(source)
    functions = _functions(tree)
    closers = _closers(functions)
    out: List[str] = []
    for fn in _handlers(tree, functions):
        where = f"{path}:{fn.lineno} {fn.name}"
        if not _takes_only_a_socket(fn):
            out.append(f"{where}: a websocket route on a function that takes more than the socket")
            continue
        if _ends_closed(fn, closers):
            continue
        target = _handed_to(fn)
        if target in functions and _ends_closed(functions[target], closers):
            continue
        if target in ELSEWHERE and read is not None:
            other = ast.parse(read(ELSEWHERE[target]))
            theirs = _functions(other)
            if target in theirs and _ends_closed(theirs[target], _closers(theirs)):
                continue
        out.append(f"{where}: can end without closing its socket (no `finally` calls ended())")
    return out


def _sources() -> Dict[str, str]:
    listed = subprocess.run(
        ["git", "ls-files", "backend/*.py", "unified_supervisor.py"],
        cwd=REPO, capture_output=True, text=True, check=True,
    ).stdout.split("\n")
    out: Dict[str, str] = {}
    for rel in listed:
        if not rel or rel.startswith(("backend/venv/", "backend/tests/")):
            continue
        try:
            text = (REPO / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if any(mark in text for mark in _MARKS):
            out[rel] = text
    return out


def test_every_websocket_handler_ends_through_the_shared_close():
    sources = _sources()
    read = lambda rel: (REPO / rel).read_text(encoding="utf-8")  # noqa: E731
    found: List[str] = []
    handlers = 0
    for rel, text in sorted(sources.items()):
        tree = ast.parse(text)
        handlers += len(_handlers(tree, _functions(tree)))
        found.extend(problems(text, rel, read))
    assert handlers >= 20, f"only {handlers} handlers read: the reading has gone blind"
    assert found == []


def test_the_reading_sees_a_handler_that_returns_with_its_socket_open():
    source = '''
@router.websocket("/x")
async def handler(websocket):
    await websocket.accept()
    try:
        while True:
            await websocket.receive_text()
    except Exception as e:
        logger.error(e)
        manager.disconnect(websocket)
'''
    assert len(problems(source, "x.py")) == 1


def test_the_reading_sees_a_route_left_on_the_wrong_function():
    # The shape of the mistake in #70983: a helper slipped in under the
    # decorator, so the route pointed at the helper and the real endpoint
    # had none.
    source = '''
@router.websocket("/ws")
async def _close_after_error(websocket, reason: str) -> None:
    try:
        await websocket.close(code=1011, reason=reason)
    except Exception:
        pass

async def endpoint(websocket):
    try:
        await serve(websocket)
    finally:
        await ended(websocket)
'''
    found = problems(source, "x.py")
    assert len(found) == 1 and "takes more than the socket" in found[0]


def test_the_reading_accepts_a_handler_that_hands_its_socket_to_one_that_closes():
    source = '''
async def real(websocket):
    try:
        await serve(websocket)
    finally:
        await ended(websocket)

@router.websocket("/alias")
async def alias(websocket):
    """Same stream, older address."""
    await real(websocket)
'''
    assert problems(source, "x.py") == []


def test_the_unified_routers_ws_route_is_the_unified_endpoint():
    import backend.api.unified_websocket as uw

    routed = [r.endpoint for r in uw.router.routes if getattr(r, "path", None) == "/ws"]
    assert routed == [uw.unified_websocket_endpoint]
