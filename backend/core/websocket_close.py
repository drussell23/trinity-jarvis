"""How a websocket handler ends: with the socket closed, and the code honest.

A handler that returns without sending a close frame does not close anything.
Measured on uvicorn 0.38 with websockets 15 (2026-11-21, loopback probe): the
server keeps the connection open and keeps answering pings, so the client
holds a live-looking socket that nothing will ever write to again. A handler
that lets its exception escape drops the transport instead, and the client
sees 1006 (abnormal closure) with no word about whose fault it was.

So every handler ends through this module:

* ``ended(websocket)`` in the handler's ``finally``. It closes whatever is
  still open and picks the code from how the handler is ending: 1000 when it
  simply finished, 1011 when an error is passing through, 1001 when the
  handler is being cancelled (the server is going away).
* ``close_after_error(websocket, error)`` where a handler catches an error and
  stops serving: 1011, so a client waiting on a reply is told at once.

Both are safe to call on any socket in any state, any number of times. A
socket already closed, or one whose peer is gone, is left alone. The close is
bounded (``JARVIS_WS_CLOSE_TIMEOUT_S``) because a half-closed peer that never
answers the close frame would otherwise hold the handler for the transport's
own close timeout. Neither function raises, so neither can replace the error
the caller is reporting; only cancellation passes through.

The reason sent to the client names the kind of failure, never its message:
exception text can carry paths, keys and other internals.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from typing import Any, Union

logger = logging.getLogger(__name__)

NORMAL = 1000
GOING_AWAY = 1001
SERVER_ERROR = 1011

# RFC 6455 section 5.5: a control frame carries at most 125 bytes, and the
# close code takes two of them.
_REASON_BYTES = 123

_DEFAULT_CLOSE_S = 2.0


def close_budget_s() -> float:
    """Seconds one close frame may take (``JARVIS_WS_CLOSE_TIMEOUT_S``)."""
    raw = os.environ.get("JARVIS_WS_CLOSE_TIMEOUT_S", "")
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_CLOSE_S
    return value if value > 0 else _DEFAULT_CLOSE_S


def _is(state: Any, name: str) -> bool:
    return getattr(state, "name", None) == name


def is_over(websocket: Any) -> bool:
    """True when no close frame can or need be sent: this side already sent
    one, or the peer has disconnected."""
    return _is(getattr(websocket, "application_state", None), "DISCONNECTED") or _is(
        getattr(websocket, "client_state", None), "DISCONNECTED"
    )


def fit(reason: str) -> str:
    """*reason* cut to what a close frame can carry, on a character boundary."""
    data = reason.encode("utf-8")
    if len(data) <= _REASON_BYTES:
        return reason
    return data[:_REASON_BYTES].decode("utf-8", "ignore")


def reason_for(error: Union[BaseException, str]) -> str:
    """What the client is told: the kind of failure, never its message."""
    if isinstance(error, BaseException):
        return f"server error: {type(error).__name__}"
    return error


async def close(websocket: Any, code: int = NORMAL, reason: str = "") -> bool:
    """Send one close frame within the budget. True when it was sent.

    NEVER raises (cancellation passes through).
    """
    if is_over(websocket):
        return False
    budget = close_budget_s()
    try:
        await asyncio.wait_for(
            websocket.close(code=code, reason=fit(reason)), timeout=budget
        )
    except asyncio.TimeoutError:
        # The frame is written before the wait for the peer's answer, so the
        # client has been told; only the transport's own teardown is left.
        logger.warning(
            "[websocket] close %s not confirmed within %.1fs; leaving the "
            "transport to the server", code, budget,
        )
        return False
    except Exception:  # noqa: BLE001 -- already closed, or the transport is gone
        return False
    return True


async def close_after_error(
    websocket: Any, error: Union[BaseException, str]
) -> bool:
    """Close *websocket* as the server's failure (1011). True when sent.

    Log the error before calling this; nothing here can replace it.
    """
    return await close(websocket, SERVER_ERROR, reason_for(error))


async def ended(websocket: Any) -> bool:
    """The handler is over: close whatever it left open. For ``finally``.

    The code follows how the handler is ending, read from the exception
    passing through the ``finally`` this is called from.
    """
    passing = sys.exc_info()[1]
    if passing is None:
        return await close(websocket, NORMAL)
    if isinstance(passing, asyncio.CancelledError):
        return await close(websocket, GOING_AWAY, "server going away")
    return await close(websocket, SERVER_ERROR, reason_for(passing))
