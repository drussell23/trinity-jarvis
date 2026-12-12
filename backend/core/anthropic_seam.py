"""The one way an Anthropic client is made: never from ambient credentials, and
never sending a billed request outside a held paid call.

2026-11-27: anthropic 0.125 (dependabot #70721), given no API key, falls back
to an ambient credential chain:
- ``ANTHROPIC_AUTH_TOKEN``;
- ``ANTHROPIC_PROFILE``;
- workload identity;
- the signed-in ``ant`` CLI profile under ``~/.config/anthropic``.

On this Mac that profile is the operator's own account. Any JARVIS client built
without a key would have signed in as the operator and made paid calls, which
gets around "no key means the paid lane is off". In tests, two of them tried to
refresh the operator's OAuth token at api.anthropic.com.

Three gates, in order:

A. **No key, no client.** The key is the one the paid-lane authority resolves
   (``paid_lanes.lane_credential``), or one the caller names. Empty: raise
   :class:`~backend.core.paid_lanes.PaidLaneDisabled` before the SDK is even
   imported, so no credential chain can run.
B. **The key, explicitly, and nothing else.** Passing ``api_key=`` is what turns
   the SDK's ambient discovery off (0.125). No Bearer token is ever sent: the
   client's ``_bearer_auth`` is empty. ``auth_token=""`` keeps
   ``ANTHROPIC_AUTH_TOKEN`` from being read at all (0.75 reads it whenever the
   argument is None, and its ``""`` alone would still send ``Bearer ``). A
   caller may not pass any other credential.
   An HTTP client a caller hands over (a test's mock transport) gets the gate C
   hook attached like any other.
C. **Checked before it leaves.** Every request is checked twice:
   - in the SDK's own ``_prepare_request``, which runs before its send and
     outside its retry, so a refusal surfaces as itself, not as a "connection
     error" retried;
   - again by an httpx request hook, after any auth the SDK adds at send time
     (a backstop for whatever a future version attaches there).

   The checks:
   - it must carry exactly the bound ``x-api-key`` and no ``Authorization``,
     whatever a future SDK version adds;
   - a billed request (:data:`BILLED`) must be inside a held paid call
     (:func:`held`, entered by ``voice_brain_lane.paid_call``).
   Otherwise it is refused before it leaves.

``tests/core/test_anthropic_seam.py`` holds the static ratchet: no other module
constructs an Anthropic client.
"""
from __future__ import annotations

import contextlib
import threading
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

from backend.core.paid_lanes import PaidLaneDisabled, lane_credential

PROVIDER = "claude"

#: Requests Anthropic bills, by (method, path ending). Everything else the API
#: offers (listing models, reading a batch, counting tokens) is free.
BILLED: Tuple[Tuple[str, str], ...] = (
    ("POST", "/v1/messages"),
    ("POST", "/v1/messages/batches"),
    ("POST", "/v1/complete"),
)

#: Constructor arguments a caller may not pass: each is a credential (gate B).
FORBIDDEN_OPTIONS = frozenset({"api_key", "auth_token", "credentials", "config", "profile"})

#: The bearer token every client is built with: none, given explicitly so no
#: SDK version reads one from the environment (gate B).
NO_TOKEN = ""

#: Header names (lowercase) that carry a credential in a request's default headers.
CREDENTIAL_HEADERS = frozenset({"x-api-key", "authorization"})


class AmbientCredentialRefused(PermissionError):
    """A request carried a credential other than the client's bound key."""


class UnheldPaidRequest(PermissionError):
    """A billed request was about to leave outside a held paid call."""


#: The paid call this code runs inside (its ledger job), or None.
_held: "ContextVar[Optional[str]]" = ContextVar("anthropic_seam_held", default=None)


@contextlib.contextmanager
def held(job: str) -> Iterator[None]:
    """The block of one held paid call: billed requests sent inside it may
    leave. Entered by ``voice_brain_lane.paid_call``."""
    token = _held.set(job or "paid call")
    try:
        yield
    finally:
        try:
            _held.reset(token)
        except ValueError:                     # ended in another context: that context forgets it
            _held.set(None)


def held_job() -> Optional[str]:
    """The ledger job of the paid call this code runs inside, or None."""
    return _held.get()


def billed(method: str, path: str) -> bool:
    """Is this request one Anthropic bills (:data:`BILLED`)?"""
    clean = path.split("?", 1)[0].rstrip("/")
    return any(method.upper() == m and clean.endswith(p) for m, p in BILLED)


def resolve_key(key: Optional[str] = None) -> str:
    """Gate A: the key a client is bound to, or :class:`PaidLaneDisabled`.
    An explicit *key* wins; otherwise the paid-lane authority's."""
    resolved = (key if key is not None else lane_credential(PROVIDER)).strip()
    if not resolved:
        raise PaidLaneDisabled(PROVIDER, "no Anthropic key is set where the lane reads it: no client is built "
                                         "(ambient credentials are never used)")
    return resolved


def check_request(key: str, method: str, path: str, headers: Any) -> None:
    """Gate C, for one request about to leave. Raises; NEVER sends."""
    if headers.get("authorization"):
        raise AmbientCredentialRefused(f"{method} {path}: an Authorization header is not this client's credential")
    if headers.get("x-api-key") != key:
        raise AmbientCredentialRefused(f"{method} {path}: the request does not carry the client's bound key")
    if billed(method, path) and held_job() is None:
        raise UnheldPaidRequest(f"{method} {path}: a billed request outside a held paid call "
                                "(voice_brain_lane.paid_call) is not sent")


def _options(options: dict) -> dict:
    """Gate B: refuse any credential but the bound key."""
    named = sorted(FORBIDDEN_OPTIONS & set(options))
    if named:
        raise TypeError(f"the Anthropic seam binds the credential and the HTTP client itself; not {named}")
    headers = options.get("default_headers") or {}
    if any(str(name).lower() in CREDENTIAL_HEADERS for name in headers):
        raise TypeError("default_headers may not carry a credential")
    return options


def _sync_hook(key: str) -> Callable[[Any], None]:
    def hook(request: Any) -> None:
        check_request(key, request.method, request.url.path, request.headers)
    return hook


def _async_hook(key: str) -> Callable[[Any], Any]:
    async def hook(request: Any) -> None:
        check_request(key, request.method, request.url.path, request.headers)
    return hook


def _guarded(http_client: Any, hook: Callable[[Any], Any]) -> Any:
    """*http_client* with *hook* first among its request hooks: gate C holds
    on a client the caller made too."""
    hooks = dict(http_client.event_hooks)
    hooks["request"] = [hook] + [h for h in hooks.get("request", []) if h is not hook]
    http_client.event_hooks = hooks
    return http_client


#: One guarded subclass per (client class, bound key): a copy of a client
#: (``with_options``, ``copy``) is built from its class, so it keeps the key it
#: is checked against even when the copy is given another.
_GUARDED: Dict[Tuple[type, str], type] = {}
_GUARDED_LOCK = threading.Lock()


def _guarded_class(base: type, key: str, *, is_async: bool) -> type:
    with _GUARDED_LOCK:
        found = _GUARDED.get((base, key))
        if found is not None:
            return found
        if is_async:
            async def _prepare_request(self: Any, request: Any) -> None:
                check_request(key, request.method, request.url.path, request.headers)
                await base._prepare_request(self, request)
        else:
            def _prepare_request(self: Any, request: Any) -> None:  # type: ignore[misc]
                check_request(key, request.method, request.url.path, request.headers)
                base._prepare_request(self, request)
        guarded = type(base.__name__, (base,), {"_prepare_request": _prepare_request,
                                               "_bearer_auth": property(lambda self: {}),
                                               "__module__": base.__module__,
                                               "__qualname__": f"{base.__qualname__}[seam]",
                                               "__doc__": base.__doc__})
        _GUARDED[(base, key)] = guarded
        return guarded


def async_client(*, key: Optional[str] = None, client_class: Any = None, http_client: Any = None,
                 **options: Any) -> Any:
    """An ``AsyncAnthropic`` (or one of *client_class*, a subclass of it)
    bound to the lane's key, its every request checked (module docstring).
    *http_client*: an ``httpx.AsyncClient`` of the caller's (a test's mock
    transport); it gets the same hook. Raises :class:`PaidLaneDisabled` with no
    key, and TypeError for an option that names a credential."""
    bound = resolve_key(key)
    options = _options(options)
    import anthropic

    hook = _async_hook(bound)
    http = _guarded(http_client, hook) if http_client is not None else \
        anthropic.DefaultAsyncHttpxClient(event_hooks={"request": [hook]})
    cls = _guarded_class(client_class or anthropic.AsyncAnthropic, bound, is_async=True)
    return cls(api_key=bound, auth_token=NO_TOKEN, http_client=http, **options)


def sync_client(*, key: Optional[str] = None, http_client: Any = None, **options: Any) -> Any:
    """:func:`async_client`'s synchronous twin (an ``Anthropic``; *http_client*
    an ``httpx.Client``)."""
    bound = resolve_key(key)
    options = _options(options)
    import anthropic

    hook = _sync_hook(bound)
    http = _guarded(http_client, hook) if http_client is not None else \
        anthropic.DefaultHttpxClient(event_hooks={"request": [hook]})
    cls = _guarded_class(anthropic.Anthropic, bound, is_async=False)
    return cls(api_key=bound, auth_token=NO_TOKEN, http_client=http, **options)


def reply_text(message: Any) -> str:
    """The text of a Messages API reply: its text blocks, in order, joined.

    A reply is a list of blocks, and the first is not always text: with
    thinking on (a lane tier may turn it on for any job) the first block is a
    thinking block, and a tool round ends in tool-use blocks. Capture 3
    (2026-12-06): O+V's planner read ``content[0].text``, met a thinking block,
    raised ``'ThinkingBlock' object has no attribute 'text'`` and threw away a
    $0.0653 plan. Blocks may be SDK objects or plain dicts. NEVER raises; a
    reply with no text is ``""``."""
    try:
        blocks = getattr(message, "content", None) or ()
        return "".join(_block_text(block) for block in blocks)
    except Exception:  # noqa: BLE001 -- a malformed reply has no text
        return ""


def _block_text(block: Any) -> str:
    if isinstance(block, dict):
        kind, text = block.get("type"), block.get("text")
    else:
        kind, text = getattr(block, "type", None), getattr(block, "text", None)
    return text if kind == "text" and isinstance(text, str) else ""


__all__ = ["AmbientCredentialRefused", "BILLED", "PROVIDER", "UnheldPaidRequest", "async_client", "billed",
           "check_request", "held", "held_job", "reply_text", "resolve_key", "sync_client"]
