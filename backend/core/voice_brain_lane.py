"""
voice_brain_lane - JARVIS's two voice brains on DoubleWord: which models,
whether a call may be made, how long to wait, and what a failure means.

Two brains serve a spoken turn (``backend.core.voice_two_brain``):

* the FAST brain speaks first on every turn and has one tool, ``delegate``;
* the DEEP brain plans and carries out what was delegated
  (``backend.core.voice_deep_brain``).

Everything here composes an existing authority; nothing is decided twice:

    which model          brain_selection_policy.yaml ``doubleword_topology.callers``
                         (voice_fast / voice_deep), env overrides
                         JARVIS_VOICE_{FAST,DEEP}_MODEL; the reasoning effort
                         is the caller's ``reasoning_effort`` or
                         JARVIS_VOICE_{FAST,DEEP}_REASONING_EFFORT, sent through
                         the provider's ``_wire_reasoning_params`` (per-model floor)
    does the model exist the live catalog (``dw_catalog_client``): a missing or
                         renamed id is detected, never assumed
    may we spend         ``paid_lanes`` -- the lane allowed outright, or held in
                         reserve (``JARVIS_PAID_LANES_STANDBY=doubleword``) and
                         entered through ``standby_scope`` for the credential
                         reads of these calls only
    the transport        ``DoublewordProvider.stream_completion`` (priority tier,
                         Aegis, shared SSE reader, rupture / stall watchdogs,
                         refusal owners: entitlement, economic ledger, pool flush)
    how long to wait     learned: the TTFT observer's envelope for the model
                         (``dw_ttft_observer``) above an env floor, capped by the
                         existing first-token ceiling; the deep brain's thinking
                         by its learned think budget (``reasoning_stream``)
    repeated failure     a ``component_circuit_breaker`` per brain: open, the
                         lane is not tried until its recovery window passes

Privacy: what goes to DoubleWord is built by the two brain modules from the
turn's TEXT (transcript, the conversation's text, tool results) -- never
audio, embeddings or voiceprint data (``voice_deep_brain.sanitize_result``).
DoubleWord's data-usage policy asks for a written agreement before personal
data is sent; that is the operator's to arrange.
"""
from __future__ import annotations

from contextvars import ContextVar

import asyncio
import json
import time
import hashlib
import logging
import os
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, ContextManager, Dict, List, Optional, Sequence, Tuple

from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

FAST = "voice_fast"
DEEP = "voice_deep"
LANE = "doubleword"

_TRUTHY = ("1", "true", "yes", "on")
_FALSY = ("0", "false", "no", "off")


# ---------------------------------------------------------------------------
# Settings (env, read fresh; a typo is the default, logged)
# ---------------------------------------------------------------------------

def _env_number(name: str, default: float, cast: Any = float, least: float = 0.0) -> Any:
    raw = (os.getenv(name, "") or "").strip()
    if not raw:
        return cast(default)
    try:
        value = cast(raw)
        if value >= least:
            return value
    except (TypeError, ValueError):
        pass
    logger.warning("[VoiceBrains] invalid %s=%r; using %r", name, raw, default)
    return cast(default)


def setting_float(name: str, default: float, least: float = 0.0) -> float:
    """A float setting (``least`` is the smallest accepted value)."""
    return float(_env_number(name, default, float, least))


def setting_int(name: str, default: int, least: int = 1) -> int:
    """An integer setting (``least`` is the smallest accepted value)."""
    return int(_env_number(name, default, int, least))


TWO_BRAIN_ENV = "JARVIS_VOICE_TWO_BRAIN_ENABLED"
MODE_AUTO = "auto"
MODE_ON = "on"
MODE_OFF = "off"


def two_brain_mode() -> str:
    """``JARVIS_VOICE_TWO_BRAIN_ENABLED`` as the operator set it: ``on``,
    ``off``, or -- unset, or ``auto`` -- ``auto``. Anything else is ``off``,
    logged: this switch spends money, and a typo must not."""
    raw = (os.getenv(TWO_BRAIN_ENV, "") or "").strip().lower()
    if not raw or raw == MODE_AUTO:
        return MODE_AUTO
    if raw in _TRUTHY:
        return MODE_ON
    if raw not in _FALSY:
        logger.warning("[VoiceBrains] invalid %s=%r; treating as off", TWO_BRAIN_ENV, raw)
    return MODE_OFF


def two_brain_enabled() -> bool:
    """Do spoken turns go to the fast brain first?

    ``on`` / ``off`` are the operator's word. Unset (``auto``) follows the
    one authority on spending: the two brains serve wherever
    :func:`lane_decision` says DoubleWord may be called NOW -- the lane
    switched on with a credential, or held in reserve for this -- and
    nowhere else. So a plain ``python unified_supervisor.py`` on a host with
    a DoubleWord key converses through them (it used to need a launcher to
    set this), while a host whose operator declared paid lanes off
    (``JARVIS_PAID_LANES_ENABLED=false``, no standby) stays on the existing
    path without anyone setting anything. A lane that goes dry mid-session
    turns it off the same way, and back on when it is funded. NEVER raises."""
    mode = two_brain_mode()
    if mode != MODE_AUTO:
        return mode == MODE_ON
    try:
        return lane_decision().allowed
    except Exception:  # noqa: BLE001 -- no verdict is not a licence to spend
        logger.debug("[VoiceBrains] lane decision unavailable", exc_info=True)
        return False


def _role_env(role: str) -> str:
    return "JARVIS_VOICE_" + role.split("_", 1)[1].upper()


@dataclass(frozen=True)
class BrainConfig:
    """One brain's configuration as resolved now."""

    role: str
    model: str
    reasoning_effort: str
    max_tokens: int


#: Output ceilings per call when the operator sets none: the fast brain says
#: a sentence or two (and a delegate call); the deep brain writes a plan.
_DEFAULT_MAX_TOKENS = {FAST: 400, DEEP: 2000}


def brain_config(role: str) -> Optional[BrainConfig]:
    """The configuration of *role* (FAST / DEEP), or None when no model is
    configured for it (the yaml caller and the env override both absent)."""
    prefix = _role_env(role)
    entry = None
    try:
        from backend.core.ouroboros.governance.provider_topology import get_topology
        entry = get_topology().caller(role)
    except Exception:  # noqa: BLE001 -- an unreadable policy leaves only the env
        logger.debug("[VoiceBrains] topology unreadable", exc_info=True)
    model = (os.getenv(f"{prefix}_MODEL", "") or "").strip() or (entry.dw_model if entry else "")
    if not model:
        return None
    effort = ((os.getenv(f"{prefix}_REASONING_EFFORT", "") or "").strip().lower()
              or (entry.reasoning_effort if entry else ""))
    return BrainConfig(role=role, model=model, reasoning_effort=effort,
                       max_tokens=setting_int(f"{prefix}_MAX_TOKENS", _DEFAULT_MAX_TOKENS[role]))


# ---------------------------------------------------------------------------
# May a paid call be made? (paid_lanes is the authority)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LaneDecision:
    allowed: bool
    reason: str
    #: Allowed only inside ``paid_lanes.standby_scope`` (the lane is held in
    #: reserve; O+V outside that scope still sees it switched off).
    scoped: bool = False

    def spend_scope(self) -> Callable[[], ContextManager[Any]]:
        """The context the credential reads of a call run in."""
        if not self.scoped:
            return nullcontext
        from backend.core.ouroboros.governance.paid_lanes import standby_scope
        return lambda: standby_scope(LANE)


def lane_decision() -> LaneDecision:
    """Whether the voice brains may call DoubleWord now, and how."""
    from backend.core.ouroboros.governance import paid_lanes as pl

    verdict = pl.allowed_verdict(LANE)
    if verdict.allowed:
        return LaneDecision(True, verdict.reason)
    if pl.standby_configured(LANE):
        with pl.standby_scope(LANE):
            scoped = pl.allowed_verdict(LANE)
        return LaneDecision(scoped.allowed, f"standby: {scoped.reason}", scoped=True)
    return LaneDecision(False, verdict.reason)


# ---------------------------------------------------------------------------
# The provider (one per credential; its session is reused across turns)
# ---------------------------------------------------------------------------

_PROVIDERS: Dict[str, Any] = {}


def provider_for(decision: LaneDecision) -> Any:
    """The DoublewordProvider these calls use, built with the credential the
    lane allows (the standby key inside its scope). Kept per credential, so a
    turn does not pay a new TLS handshake; a rotated key gets a new one."""
    from backend.core.ouroboros.governance.paid_lanes import lane_credential

    with decision.spend_scope()():
        key = lane_credential(LANE)
    fingerprint = hashlib.sha256(f"{decision.scoped}:{key}".encode()).hexdigest()[:16]
    provider = _PROVIDERS.get(fingerprint)
    if provider is None:
        from backend.core.ouroboros.governance.doubleword_provider import DoublewordProvider
        provider = DoublewordProvider(api_key=key)
        _PROVIDERS.clear()  # the previous credential's provider is no longer usable
        _PROVIDERS[fingerprint] = provider
    return provider


async def reset_providers() -> None:
    """Close and forget the cached providers (shutdown, tests)."""
    providers = list(_PROVIDERS.values())
    _PROVIDERS.clear()
    for provider in providers:
        try:
            await provider.close()
        except Exception:  # noqa: BLE001
            logger.debug("[VoiceBrains] provider close failed", exc_info=True)


# ---------------------------------------------------------------------------
# Is the model there? (the live catalog)
# ---------------------------------------------------------------------------

async def missing_models(provider: Any, decision: LaneDecision, models: Sequence[str]) -> str:
    """"" when every model in *models* is in DoubleWord's catalog, otherwise
    the ids missing from it. A stale or absent cache is refreshed first (a
    free GET); a catalog that cannot be read and was never read raises
    :class:`BrainFault` ("unreachable") -- an id is never assumed present."""
    from backend.core.ouroboros.governance.dw_catalog_client import DwCatalogClient

    with decision.spend_scope()():
        session = await provider._get_session()
        client = DwCatalogClient(session=session, base_url=provider._base_url,
                                 api_key=provider._api_key)
        snapshot = client.cached()
        if snapshot is None or client.stale():
            snapshot = await client.fetch()
    if snapshot is None or (not snapshot.models and snapshot.fetch_failure_reason):
        raise BrainFault("unreachable",
                         f"catalog unreadable ({getattr(snapshot, 'fetch_failure_reason', 'none')})")
    present = {m.strip().lower() for m in snapshot.model_ids()}
    absent = [m for m in models if m.strip().lower() not in present]
    return f"not in the DoubleWord catalog: {', '.join(absent)}" if absent else ""


# ---------------------------------------------------------------------------
# How long to wait (learned, above an operator floor)
# ---------------------------------------------------------------------------

#: First-chunk floors when the operator sets none (seconds). The probe's p90
#: first answer token is 0.51 s (fast) and first tool call 1.5 s (deep, after
#: thinking); the floor only matters before the TTFT observer has evidence.
_FIRST_CHUNK_FLOOR = {FAST: 4.0, DEEP: 12.0}


def first_chunk_timeout_s(role: str, model: str) -> float:
    """How long *role* may stay silent before its first chunk: the learned
    TTFT envelope for *model* (mean + k*stddev, the observer's own k), never
    below ``JARVIS_VOICE_{FAST,DEEP}_FIRST_CHUNK_FLOOR_S`` and never above the
    existing first-token ceiling (``stream_rupture_timeout_s``)."""
    floor = setting_float(f"{_role_env(role)}_FIRST_CHUNK_FLOOR_S", _FIRST_CHUNK_FLOOR[role], 0.1)
    learned = 0.0
    try:
        from backend.core.ouroboros.governance import dw_ttft_observer as obs_mod
        from backend.core.ouroboros.governance.dw_discovery_runner import get_ttft_observer
        observer = get_ttft_observer()
        stats = observer.stats(model) if observer is not None else None
        if stats is not None and stats.n >= obs_mod._MIN_N_FOR_NONDEGENERATE_VARIANCE:
            learned = (stats.mean_ms + obs_mod._forecast_k() * stats.stddev_ms) / 1000.0
    except Exception:  # noqa: BLE001 -- no evidence: the floor
        learned = 0.0
    timeout = max(floor, learned)
    try:
        from backend.core.ouroboros.governance.stream_rupture import stream_rupture_timeout_s
        ceiling = stream_rupture_timeout_s(thinking_enabled=role == DEEP)
        if ceiling > floor:
            timeout = min(timeout, ceiling)
    except Exception:  # noqa: BLE001
        pass
    return timeout


def think_budget_for(role: str, model: str) -> float:
    """How long *role* may think with no answer and no tool call. The deep
    brain: its learned think budget (``reasoning_stream.think_budget_s``).
    The fast brain speaks with thinking off, so thinking past its own
    first-chunk budget is a stall."""
    if role == DEEP:
        from backend.core.ouroboros.governance.reasoning_stream import think_budget_s
        return think_budget_s(model)
    return first_chunk_timeout_s(role, model)


# ---------------------------------------------------------------------------
# Failure: what happened, said honestly, and the breaker
# ---------------------------------------------------------------------------

#: One honest spoken line per kind of failure (the turn then goes local).
_SPOKEN = {
    "lane_off": "My cloud brain is switched off, so I'll answer with my local one.",
    "economic": "My cloud brain's account is out of credit, so I'll answer with my local one.",
    "auth": "My cloud brain didn't accept my credentials, so I'll answer with my local one.",
    "rate_limited": "My cloud brain is too busy right now, so I'll answer with my local one.",
    "model_missing": "The cloud model I'm set to use isn't available, so I'll answer with my local one.",
    "breaker_open": "My cloud brain has been failing, so I'll use my local one for now.",
    "unreachable": "I can't reach my cloud brain, so I'll answer with my local one.",
    "server": "My cloud brain is having trouble, so I'll answer with my local one.",
    "stall": "My cloud brain stopped responding, so I'll answer with my local one.",
    "malformed": "My cloud brain sent a reply I couldn't read, so I'll answer with my local one.",
    "invalid_tool_args": "My cloud brain gave me instructions I couldn't read, so I'll answer with my local one.",
    "not_configured": "No cloud model is configured for me, so I'll answer with my local one.",
    "budget": "That was taking my cloud brain too long, so I'll answer with my local one.",
    "unfinished": "My cloud brain ran out of room before it finished a sentence, so I'll answer with my local one.",
    "spend_cap": "I've reached today's spending limit for my cloud brain, so I'll answer with my local one.",
    "yield_to_live": "That work waits while I'm helping you, so I'll answer with my local one.",
    "unpriced": "The cloud model I'm set to use has no known price, so I won't spend on it; I'll answer with my local one.",
    "ledger": "I can't check today's cloud spending right now, so I'll answer with my local one.",
    "unsanitized": "I couldn't check that request for private details, so I won't send it to my cloud brain; I'll answer with my local one.",
    "gated": "That job isn't allowed to use my most expensive cloud model, so I'll answer with my local one.",
    "task_budget_exhausted": "This task has used all the cloud spending it's allowed, so I'll stop here.",
}


@dataclass(frozen=True)
class Wanted:
    """The paid call a spending limit refused, as it was asked of the ledger."""

    provider: str
    model: str
    job: str
    task_id: str
    usd: float


class BrainFault(Exception):
    """A brain could not serve: *kind* (a key of the spoken lines), *detail*
    for the log. Never raised for a user's stop (CommandInterrupted)."""

    def __init__(self, kind: str, detail: str = "", status: int = 0, *, waits_s: float = 0.0,
                 wanted: Optional[Wanted] = None) -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail
        #: The HTTP status the endpoint answered with (0: none).
        self.status = status
        #: ``yield_to_live``: about how long until the call may be made.
        self.waits_s = waits_s
        #: ``spend_cap``: what was asked for.
        self.wanted = wanted

    @property
    def request_refused(self) -> bool:
        """The endpoint refused the request ITSELF (a 4xx that is not about the
        account: not auth, credit or rate) -- a shape it does not take, not an
        outage."""
        return 400 <= self.status < 500 and self.status not in (401, 402, 403, 429)

    @property
    def spoken(self) -> str:
        return _SPOKEN.get(self.kind, _SPOKEN["unreachable"])

    @property
    def spoken_without_local(self) -> str:
        """The same reason, when no local brain is reachable either."""
        return self.spoken.split(", so I", 1)[0] + ", and my local brain isn't reachable right now."


def classify(exc: BaseException) -> BrainFault:
    """What a transport exception means for the turn."""
    if isinstance(exc, BrainFault):
        return exc
    from backend.core.ouroboros.governance.doubleword_provider import DoublewordInfraError
    from backend.core.ouroboros.governance.paid_lanes import PaidLaneDisabled
    from backend.core.ouroboros.governance.stream_rupture import StreamRuptureError

    detail = f"{type(exc).__name__}: {exc}"[:240]
    if isinstance(exc, PaidLaneDisabled):
        return BrainFault("lane_off", detail)
    if isinstance(exc, StreamRuptureError):
        return BrainFault("stall", detail)
    if isinstance(exc, DoublewordInfraError):
        status = int(getattr(exc, "status_code", 0) or 0)
        if status in (401, 403):
            return BrainFault("auth", detail)
        if status == 402 or "budget_exhausted" in str(exc):
            return BrainFault("economic", detail)
        if status == 429:
            return BrainFault("rate_limited", detail)
        if status == 404:
            return BrainFault("model_missing", detail, status)   # (as any provider's 404 is read, below)
        if status >= 500:
            return BrainFault("server", detail, status)
        if "malformed" in str(exc):
            return BrainFault("malformed", detail, status)
        return BrainFault("server" if status else "unreachable", detail, status)
    # Any other provider's error that carries the HTTP status it was answered with
    # (Anthropic's APIStatusError does): read the same way.
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status:
        if status in (401, 403):
            return BrainFault("auth", detail, status)
        if status == 402:
            return BrainFault("economic", detail, status)
        if status == 429:
            return BrainFault("rate_limited", detail, status)
        if status == 404:
            return BrainFault("model_missing", detail, status)
        return BrainFault("server" if status >= 500 else "unreachable", detail, status)
    return BrainFault("unreachable", detail)


#: Breaker defaults when the operator sets none.
_BREAKER_FAILURES = 3
_BREAKER_RECOVERY_S = 60.0


def breaker(role: str) -> Any:
    """The circuit breaker of *role* (``component_circuit_breaker``):
    ``JARVIS_VOICE_BRAIN_BREAKER_FAILURES`` consecutive failures open it for
    ``JARVIS_VOICE_BRAIN_BREAKER_RECOVERY_S``, then one probe is let through."""
    from backend.core.component_circuit_breaker import BreakerConfig, get_circuit_breaker_registry

    return get_circuit_breaker_registry().get_or_create(
        f"voice_brain:{role}",
        BreakerConfig(
            failure_threshold=setting_int("JARVIS_VOICE_BRAIN_BREAKER_FAILURES", _BREAKER_FAILURES),
            recovery_timeout_s=setting_float("JARVIS_VOICE_BRAIN_BREAKER_RECOVERY_S",
                                             _BREAKER_RECOVERY_S, 0.0),
        ),
    )


# ---------------------------------------------------------------------------
# One streamed call
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# The paid-call seam: every paid call the assistant makes passes here
# ---------------------------------------------------------------------------
#
# In order, before anything leaves the machine: the operator's switches
# (paid_lanes); the request's words through the one redactor and the turn's
# secret vault (secret_vault.tokenized: keys removed, spoken secrets swapped
# for this turn's placeholders) -- what cannot be read is not sent, and is
# never priced or held; the price of exactly that payload (paid_prices -- a
# model not in the one table is refused); a hold on today's cap for the most
# it can cost (spend_ledger). After it: the hold settled to the provider's
# usage report -- or, for a stream cut before its report (a barge-in), to
# the prompt plus what it had written; released when the provider refused
# the request outright, which it does not bill.

#: Keys whose values are structure or opaque data (an image's bytes), never words to redact.
_OPAQUE_KEYS = frozenset({"role", "type", "name", "id", "tool_call_id", "tool_use_id", "model", "url", "data",
                          "media_type", "detail", "cache_control", "image_url", "source"})


def _words(node: Any, into: List[str]) -> None:
    if isinstance(node, str):
        into.append(node)
    elif isinstance(node, list):
        for item in node:
            _words(item, into)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key not in _OPAQUE_KEYS:
                _words(value, into)


def _sanitized(node: Any, known: Any) -> Any:
    from backend.core.secret_vault import tokenized

    if isinstance(node, str):
        return tokenized(node, known)
    if isinstance(node, list):
        return [_sanitized(item, known) for item in node]
    if isinstance(node, dict):
        return {key: (value if key in _OPAQUE_KEYS else _sanitized(value, known)) for key, value in node.items()}
    return node


def _images(node: Any, found: List[Any]) -> List[Any]:
    """Every picture in *node*, as it would leave (``image_egress.pictures``,
    the one walk every exit uses): its base64 or ``data:`` URI, or None for
    one whose bytes cannot be read (never cleared)."""
    from backend.core.image_egress import pictures
    found.extend(pictures(node))
    return found


def _screen_text_opened(payload: Any, tools: Any) -> Any:
    """*payload* with the screen text that may leave opened as fenced data
    (``screen_text.for_prompt``). What may not leave refuses the whole
    request; a tool's schema, which is priced and never read, holds none."""
    from backend.core import screen_text
    from backend.core.secret_vault import Unsanitized

    if screen_text.carries(tools):
        raise Unsanitized(screen_text.Refusal.MISPLACED.value)
    try:
        return screen_text.for_prompt(payload, _OPAQUE_KEYS)
    except screen_text.ScreenTextRefused as refused:
        raise Unsanitized(refused.reason.value) from None


def _outbound_now(payload: Any, tools: Any = None) -> Any:
    from backend.core import synthetic_audio
    from backend.core.secret_vault import Unsanitized, frames_leave_unmasked, known_values

    payload = _screen_text_opened(payload, tools)
    # Audio leaves only as JARVIS's own sealed synthetic probe: the owner's
    # voice is biometric, and ``data`` (opaque to the scrub below) would
    # otherwise carry microphone bytes out unread.
    refused = synthetic_audio.refusal(payload)
    if refused:
        raise Unsanitized(refused)
    images = _images(payload, [])
    if images:
        held = frames_leave_unmasked(images)
        if held:
            raise Unsanitized(held)          # pixels are not redacted: an uncleared frame does not leave
    words: List[str] = []
    _words(payload, words)
    # A secret one part names is found in every other part that repeats it --
    # and what this turn already holds (typed into a field, now read back).
    return _sanitized(payload, known_values(*words))


async def outbound(payload: Any, tools: Any = None) -> Any:
    """*payload* (messages, a system prompt, any request part) as it may
    leave the machine: keys removed, spoken secrets swapped for this turn's
    placeholders (secret_vault), on a worker thread that carries the turn's
    context. Deterministic within a turn, so a cached prompt prefix stays the
    same. Raises ``secret_vault.Unsanitized`` when it cannot be read, or when
    it (or *tools*) holds screen text that may not leave."""
    from backend.core.async_offload import call_off_loop

    return await call_off_loop(_outbound_now, payload, tools)


#: Anthropic bills an image at (width x height) / 750 tokens, at most -- its
#: own resizing only lowers that (Claude API vision docs).
_PIXELS_PER_IMAGE_TOKEN = 750


def _image_tokens(data_b64: str) -> Optional[int]:
    """The most tokens an image can be billed as, from its own pixel size;
    None when it cannot be read (its bytes are then counted instead)."""
    try:
        import base64
        import io

        from PIL import Image
        with Image.open(io.BytesIO(base64.b64decode(data_b64, validate=False))) as image:
            width, height = image.size                   # the header only: nothing is decoded
        return -(-width * height // _PIXELS_PER_IMAGE_TOKEN)
    except Exception:  # noqa: BLE001
        return None


def _without_images(node: Any, images: List[int]) -> Any:
    if isinstance(node, list):
        return [_without_images(item, images) for item in node]
    if isinstance(node, dict):
        source = node.get("source") if node.get("type") == "image" else None
        if isinstance(source, dict) and source.get("type") == "base64" and isinstance(source.get("data"), str):
            tokens = _image_tokens(source["data"])
            if tokens is not None:
                images.append(tokens)
                return {**node, "source": {**source, "data": ""}}
        return {key: _without_images(value, images) for key, value in node.items()}
    return node


def _ceiling_text(value: Any) -> str:
    """A non-JSON part as its weight on the wire: a sealed audio probe by its
    encoded bytes, anything else as text."""
    weigh = getattr(value, "ceiling_text", None)
    return weigh() if callable(weigh) else str(value)


def prompt_ceiling_tokens(*parts: Any, images_by_pixels: bool = False) -> int:
    """The most tokens *parts* can be: their words' UTF-8 bytes (no tokenizer
    gives a token less than a byte). With *images_by_pixels* (a provider that
    bills images by their pixels: Anthropic), each image as the most its
    pixel size can be billed -- so a screenshot is not held as millions of
    tokens of base64; otherwise its bytes, the bound that holds anywhere."""
    total = 0
    for part in parts:
        if not part:
            continue
        images: List[int] = []
        words = _without_images(part, images) if images_by_pixels else part
        total += len(json.dumps(words, ensure_ascii=False, default=_ceiling_text).encode("utf-8")) + sum(images)
    return total


class PaidCall:
    """One paid call in flight (:func:`paid_call`). :attr:`payload` is what
    may be sent (sanitized). The caller marks it :meth:`sent` when an answer
    is coming, counts what it streams (:meth:`emitted`), and gives it the
    provider's usage report (:meth:`report`) when it has one -- or only the
    prompt's part of it (:meth:`report_input`), as a stream says first."""

    def __init__(self, provider: str, model: str, job: str, mode: str, price: Any, hold: Any,
                 payload: Any, prompt_tokens: int, max_output_tokens: int) -> None:
        self.provider, self.model, self.job, self.mode = provider, model, job, mode
        self.price, self.hold, self.payload = price, hold, payload
        self.prompt_tokens, self.max_output_tokens = prompt_tokens, max_output_tokens
        self.usage: Any = None
        self.input_usage: Any = None
        self.emitted_bytes = 0
        self.was_sent = False
        self.handed_to = ""
        #: What it was held at and why (spend_estimate.Estimate); None for a call built by hand.
        self.estimate: Any = None

    def sent(self) -> None:
        self.was_sent = True

    def refused_by_provider(self) -> None:
        """The provider answered with an error status before generating: not
        billed, so the hold is released, not settled."""
        self.was_sent = False
        self.handed_to = ""

    def handed_over(self, ref: str) -> None:
        """Its work is the provider's now, under *ref* (a batch id): the hold
        is not closed when the call's block ends -- it stays held under that
        name until :func:`settle_handed_over` or :func:`release_handed_over`,
        from this process or another, or until its TTL."""
        self.handed_to = str(ref or "")
        self.was_sent = True

    def emitted(self, text: str) -> None:
        if text:
            self.emitted_bytes += len(text.encode("utf-8"))

    def report(self, usage: Any) -> None:
        self.usage = usage

    def report_input(self, usage: Any) -> None:
        self.input_usage = usage

    def cut_short_usage(self) -> Any:
        """What a stream that ended before its usage report cost at most:
        its prompt (as reported, else its ceiling) and what it had written
        (its bytes, which no tokenizer undercounts), within the output cap."""
        from backend.core.paid_prices import Usage

        written = min(self.emitted_bytes, self.max_output_tokens)
        if self.input_usage is not None:
            seen = self.input_usage
            return Usage(input=seen.input, output=max(written, seen.output), cache_read=seen.cache_read,
                         cache_write=seen.cache_write)
        return Usage(input=self.prompt_tokens, output=written)


@asynccontextmanager
async def paid_call(provider: str, model: str, *, job: str, payload: Any, max_output_tokens: int,
                    tools: Any = None, mode: str = "realtime", cache_write_ttl: Optional[str] = None,
                    decision: Optional["LaneDecision"] = None, ttl_s: Optional[float] = None,
                    publish: bool = True, admit: Optional[Callable[[Any], Any]] = None) -> AsyncIterator[PaidCall]:
    """The one way out to a paid provider. *payload*: every part of the
    request that carries words (messages, a system prompt); the caller sends
    ``call.payload``, never its own. *tools*: their schemas (priced, not
    rewritten). Raises :class:`BrainFault` before anything is sent:
    ``lane_off`` (a switch), ``unsanitized`` (its words could not be read
    for secrets), ``unpriced`` (the model is not in the price table),
    ``spend_cap`` (today's cap would be passed), ``ledger`` (the spend could
    not be checked -- so it is not spent). What it holds is a prediction
    (``spend_estimate.estimate``: its own prompt, its class's usual output),
    settled to what the provider reports and the rest given back. *admit*:
    called with that prediction before anything is held -- a caller with an
    allowance of its own (the engine's session budget) refuses the call by
    raising, and its exception leaves as it is. *decision*: the lane's own verdict
    when the caller already holds one. *ttl_s*: how long its hold may wait
    (a batch's window; see :meth:`PaidCall.handed_over`). *publish*: the call
    is :func:`open_call` for what its block sends (a transport below it then
    knows the request is held already); False for a call whose block
    outlives the request it holds (a stream handed back to its caller)."""
    from backend.core import paid_prices, spend_ledger
    from backend.core.ouroboros.governance import paid_lanes
    from backend.core.secret_vault import Unsanitized

    if decision is None:
        verdict = paid_lanes.allowed_verdict(provider)
        if not verdict.allowed:
            raise BrainFault("lane_off", verdict.reason)
    elif not decision.allowed:
        raise BrainFault("lane_off", decision.reason)
    try:
        clean = await outbound(payload, tools)
    except Unsanitized as exc:
        raise BrainFault("unsanitized", str(exc)) from exc
    lane = paid_lanes.lane_for(provider)
    prompt_tokens = prompt_ceiling_tokens(clean, tools, images_by_pixels=lane is not None and lane.name == "claude")
    price = paid_prices.price_of(provider, model)
    if price is None:
        raise BrainFault("unpriced", f"{provider}/{model} is not in paid_model_prices "
                                     f"(version {paid_prices.table_version() or 'none'})")
    from backend.core import spend_estimate
    predicted = await spend_estimate.estimate(price, job=job, prompt_tokens=prompt_tokens,
                                              max_output_tokens=max_output_tokens, mode=mode,
                                              cache_write_ttl=cache_write_ttl)
    if predicted is None:
        raise BrainFault("unpriced", f"{provider}/{model} has no {mode} price"
                                     + (f" or no {cache_write_ttl} cache-write rate" if cache_write_ttl else ""))
    if admit is not None:
        admit(predicted)                       # the caller's own allowance: its refusal leaves as raised
    from backend.core import task_budget
    task = task_budget.current()
    try:
        hold = await spend_ledger.reserve(provider, model, job=job, usd=predicted.usd, mode=mode,
                                          task=task.caps if task is not None else None, ttl_s=ttl_s)
    except spend_ledger.TaskBudgetExhausted as exc:
        if task is not None:
            task.conserve([exc.task_id])   # that frame's loops wrap up instead of asking again
        raise BrainFault("task_budget_exhausted", str(exc)) from exc
    except spend_ledger.BudgetExhausted as exc:
        if getattr(exc, "waits_s", 0.0) > 0:
            # Nothing is wrong but timing: the pool yields to the user being served.
            raise BrainFault("yield_to_live", str(exc), waits_s=exc.waits_s) from exc
        wanted = Wanted(provider, model, job, task.task_id if task is not None else "", predicted.usd)
        raise BrainFault("spend_cap", str(exc), wanted=wanted) from exc
    except Exception as exc:  # noqa: BLE001 -- fail closed: unchecked spend is not spent
        raise BrainFault("ledger", f"{type(exc).__name__}: {exc}") from exc
    if hold.conserve and task is not None:
        # The frames at their soft cap or last call (a job's, the task's):
        # every fork inside them sees it -- cheaper models, and finish.
        task.conserve(hold.conserve_scopes)
    call = PaidCall(provider, model, job, mode, price, hold, clean, prompt_tokens, max_output_tokens)
    call.estimate = predicted
    opened = _open.set(call) if publish else None
    try:
        try:
            # Held: a billed Anthropic request sent in this block may leave
            # (anthropic_seam, gate C), and only the pictures cleared for its
            # job's caller. Whether or not the call is published.
            async with _pictures_checked(call, clean, hold):
                yield call
        finally:
            if opened is not None:
                try:
                    _open.reset(opened)
                except ValueError:             # ended in another task's context: that context forgets it
                    _open.set(None)
    except BaseException as exc:
        if call.handed_to:
            # The provider has the work: its hold stays, by name, whatever failed here after.
            await _close_quietly(spend_ledger.name_hold(hold, call.handed_to))
            raise
        fault = classify(exc) if isinstance(exc, Exception) else None
        # A stall is a request that left and went quiet: it may be billed.
        sent = call.was_sent or (fault is not None and fault.kind == "stall")
        # Refused by the provider (a status, and no usage counted: it had not begun)
        # or never sent: not billed. Otherwise it may have been: settled at its
        # usage when there is one, else at what it reserved.
        refused = fault is not None and bool(fault.status) and call.usage is None and call.input_usage is None
        if not sent or refused:
            await _close_quietly(spend_ledger.release(hold, fault.kind if fault else type(exc).__name__))
        else:
            await _close_quietly(_settle(call))
        raise
    else:
        if call.handed_to:
            await _close_quietly(spend_ledger.name_hold(hold, call.handed_to))
            return
        await _close_quietly(_settle(call) if call.was_sent else spend_ledger.release(hold, "not sent"))


@asynccontextmanager
async def _pictures_checked(call: "PaidCall", clean: Any, hold: Any) -> AsyncIterator[None]:
    """Around a paid call's block: held (a billed Anthropic request may leave,
    ``anthropic_seam`` gate C), with its pictures checked, recorded and
    counted (``image_egress``) as its job's caller -- after its spend is held
    and before anything is sent. A picture that may not leave raises
    ``BrainFault("image_refused")`` with the closed reason."""
    from backend.core import anthropic_seam, image_egress

    send = image_egress.Send(image_egress.caller_for_job(call.job) or call.job, image_egress.CLOUD,
                             call.provider, call.model, str(getattr(hold, "id", "") or ""))
    try:
        with anthropic_seam.held(call.job):
            async with image_egress.sending(clean, send):
                yield
    except image_egress.ImageRefused as exc:
        raise BrainFault("image_refused", str(exc)) from exc


#: The paid call whose block is running in this context (paid_call, publish=True).
_open: "ContextVar[Optional[PaidCall]]" = ContextVar("voice_brain_lane_open_call", default=None)


def open_call() -> Optional[PaidCall]:
    """The paid call this code runs inside, or None: a request sent inside it
    is that call's request -- held, priced and sanitized already."""
    return _open.get()


async def settle_handed_over(ref: str, usage: Any, mode: str, detail: Optional[Dict[str, Any]] = None) -> bool:
    """The work handed over under *ref* is done and the provider reported
    *usage* (summed over its requests): its hold becomes that cost at
    *mode*'s rates, by the one price table -- even above what was held, since
    a report is what was billed. False when no hold of that name is open."""
    from backend.core import paid_prices, spend_ledger

    hold = await spend_ledger.hold_named(ref)
    if hold is None:
        return False
    price = paid_prices.price_of(hold.provider, hold.model)
    cost = price.cost(usage, mode) if price is not None else None
    kept: Dict[str, Any] = dict(detail or {}, ref=ref, usage=usage.__dict__, mode=mode)
    if cost is None:
        kept["settled_at"] = "reserved (its usage could not be priced)"
        cost = hold.reserved_usd
    return await spend_ledger.settle(hold, cost, kept)


async def release_handed_over(ref: str, why: str) -> bool:
    """The work handed over under *ref* ended with nothing billed (cancelled
    before it ran, expired untouched): its hold is released. False when no
    hold of that name is open."""
    from backend.core import spend_ledger

    hold = await spend_ledger.hold_named(ref)
    return await spend_ledger.release(hold, why) if hold is not None else False


async def _settle(call: PaidCall) -> bool:
    from backend.core import spend_ledger

    detail: Dict[str, Any] = {"job": call.job, "priced": call.price.version}
    usage = call.usage
    if usage is None:
        # Cut before its report (a barge-in, a broken stream): what it can have cost.
        usage = call.cut_short_usage()
        detail["settled_at"] = "cut short: prompt + what it wrote"
    cost = call.price.cost(usage, call.mode)
    if cost is None:
        detail["settled_at"] = "reserved (its usage could not be priced)"
        cost = _most(call)
    elif call.usage is None:
        # An estimate never exceeds the most the call could cost (its hold is a prediction, not that bound).
        cost = min(cost, _most(call))
    detail["usage"] = usage.__dict__
    predicted = call.estimate
    if predicted is not None:
        detail["class"] = predicted.task_class          # what the next call of this class is predicted from
        detail["estimate"] = predicted.kept()
    # A real report is what was billed: kept as it is, even above the hold.
    return await spend_ledger.settle(call.hold, cost, detail)


def _most(call: PaidCall) -> float:
    """The most *call* can have cost: its ceiling (its hold is a prediction at or below it)."""
    predicted = call.estimate
    return predicted.ceiling_usd if predicted is not None else call.hold.reserved_usd


async def _close_quietly(close: Any) -> None:
    """The ledger write that ends a call; a failure is logged, never raised
    over the call's own outcome (the hold then lapses on its TTL)."""
    try:
        await close
    except Exception:  # noqa: BLE001
        logger.warning("[VoiceBrains] the spend ledger did not record a call's end; its hold lapses on its TTL",
                       exc_info=True)


# ---------------------------------------------------------------------------
# The assistant's other jobs: their provider and model, from the policy
# ---------------------------------------------------------------------------

def job_model(job: str) -> Tuple[str, str]:
    """``(provider, model)`` for *job*, from ``assistant_models`` in the
    policy file -- its ``conserve`` model while the task is conserving
    (``task_budget``). Raises :class:`BrainFault`: ``not_configured`` when the
    policy names none, ``gated`` when it names a dear model the job has not
    opted into."""
    spec = job_spec(job)
    return spec["provider"], spec["model"]


def job_spec(job: str) -> Dict[str, Any]:
    """*job*'s whole entry (provider, model, and what its transport needs:
    a tool version, a beta), with the model it uses NOW. See :func:`job_model`."""
    try:
        from backend.core import policy_file

        # Parsed once per change of the file (policy_file: its path, mtime
        # and size), never per call: this parsed the whole file on every ask
        # -- 2.04 s and 0.53 s of a wedged loop at boot (2026-11-25 13:16).
        section = policy_file.section("assistant_models")
    except Exception as exc:  # noqa: BLE001 -- unreadable policy: nothing is configured
        raise BrainFault("not_configured", f"assistant_models unreadable: {type(exc).__name__}") from exc
    entry = (section.get("jobs") or {}).get(job) or {}
    provider, model = str(entry.get("provider") or ""), str(entry.get("model") or "")
    if not provider or not model:
        raise BrainFault("not_configured", f"assistant_models.jobs.{job} names no provider and model")
    gated = set(section.get("gated_models") or ())
    from backend.core import task_budget
    task = task_budget.current()
    cheaper = str(entry.get("conserve") or "")
    if task is not None and task.conserving and cheaper and cheaper not in gated:
        model = cheaper
    if model in gated and entry.get("opt_in") is not True:
        raise BrainFault("gated", f"{job} names {model}, a gated model, without opt_in: true")
    return {**entry, "provider": provider, "model": model}


_CLAUDE_CLIENTS: Dict[str, Any] = {}


def claude_client() -> Any:
    """The one Anthropic client, built through the seam
    (``backend.core.anthropic_seam``) with the credential the lanes allow
    (``paid_lanes.lane_credential``); a rotated key gets a new one. No key:
    ``PaidLaneDisabled`` -- no client, so no ambient credential is ever used."""
    from backend.core import anthropic_seam

    key = anthropic_seam.resolve_key()
    fingerprint = hashlib.sha256(key.encode()).hexdigest()[:16]
    client = _CLAUDE_CLIENTS.get(fingerprint)
    if client is None:
        client = anthropic_seam.async_client(key=key)
        _CLAUDE_CLIENTS.clear()
        _CLAUDE_CLIENTS[fingerprint] = client
    return client


async def claude_request(job: str, payload: Dict[str, Any], *, max_tokens: int, **params: Any) -> Any:
    """One Claude request for *job*, through the seam, its whole response
    (for a caller that reads tool_use blocks). *payload*: the parts that
    carry words (``messages``, ``system``) -- sanitized before they leave;
    *params*: the rest of the request (``tools``, ``thinking``), sent as
    given. The job's policy entry may name a ``beta`` (sent with the beta
    client). Raises :class:`BrainFault` when it cannot be had."""
    from backend.core.paid_prices import usage_from_anthropic

    spec = job_spec(job)
    provider, model = spec["provider"], spec["model"]
    async with paid_call(provider, model, job=job, payload=payload, max_output_tokens=max_tokens,
                         tools=params.get("tools")) as paid:
        paid.sent()
        client = claude_client()
        try:
            if spec.get("beta"):
                response = await client.beta.messages.create(model=model, max_tokens=max_tokens,
                                                             betas=[str(spec["beta"])], **paid.payload, **params)
            else:
                response = await client.messages.create(model=model, max_tokens=max_tokens, **paid.payload, **params)
        except Exception as exc:  # noqa: BLE001 -- classified; paid_call releases or settles from it
            raise classify(exc) from exc
        if getattr(response, "usage", None) is not None:
            paid.report(usage_from_anthropic(response.usage))
        return response


def text_of(response: Any) -> str:
    """A Claude response's answer: its text blocks joined, trimmed."""
    return "".join(getattr(block, "text", "") for block in (getattr(response, "content", None) or ())
                   if getattr(block, "type", "") == "text").strip()


async def claude_message(job: str, messages: List[Dict[str, Any]], *, max_tokens: int,
                         system: Optional[str] = None) -> str:
    """One Claude answer's text for *job* (:func:`claude_request`)."""
    payload: Dict[str, Any] = {"messages": messages}
    if system:
        payload["system"] = system
    return text_of(await claude_request(job, payload, max_tokens=max_tokens))


def _relay_stream_event(paid: "PaidCall", event: Any) -> str:
    """One server-sent event of a held stream: the prompt's usage told to
    *paid* (``message_start``), or a text delta counted as written and
    returned to be relayed. "" for any other event."""
    from backend.core.paid_prices import usage_from_anthropic

    kind = getattr(event, "type", "")
    if kind == "message_start":
        usage = getattr(getattr(event, "message", None), "usage", None)
        if usage is not None:
            paid.report_input(usage_from_anthropic(usage))
        return ""
    if kind != "content_block_delta":
        return ""
    text = getattr(getattr(event, "delta", None), "text", "") or ""
    if text:
        paid.emitted(text)
    return text


async def claude_stream(job: str, messages: List[Dict[str, Any]], *, max_tokens: int,
                        system: Optional[str] = None, **params: Any) -> AsyncIterator[str]:
    """Claude's answer for *job* as it is written (Anthropic's server-sent
    events), through the seam: text deltas as they arrive, then one
    ``speech_segments.Ended`` -- text-free, so a consumer that only joins
    text is unaffected -- saying why it stopped ("max_tokens" is a cut), as
    the local lane ends its streams. The prompt's usage is taken from the
    stream's first event; the whole usage from its last. A stream the caller
    stops reading (a barge-in) settles to the prompt and what was written so
    far -- never the worst case it held."""
    from backend.core.paid_prices import usage_from_anthropic
    from backend.core.speech_segments import Ended

    spec = job_spec(job)
    provider, model = spec["provider"], spec["model"]
    payload: Dict[str, Any] = {"messages": messages}
    if system:
        payload["system"] = system
    async with paid_call(provider, model, job=job, payload=payload, max_output_tokens=max_tokens,
                         tools=params.get("tools")) as paid:
        paid.sent()
        try:
            async with claude_client().messages.stream(model=model, max_tokens=max_tokens,
                                                       **paid.payload, **params) as events:
                async for event in events:
                    text = _relay_stream_event(paid, event)
                    if text:
                        yield text
                final = await events.get_final_message()
                if getattr(final, "usage", None) is not None:
                    paid.report(usage_from_anthropic(final.usage))
            yield Ended(getattr(final, "stop_reason", "") or "")
        except (asyncio.CancelledError, GeneratorExit):
            raise
        except BrainFault:
            raise
        except Exception as exc:  # noqa: BLE001 -- classified; paid_call releases or settles from it
            raise classify(exc) from exc


def substantive(event: Any) -> bool:
    """Is this stream event an ANSWER beginning or going on -- words of the
    reply, a tool call, or the stream's end? Not a frame that carries
    neither (an opening header, a keep-alive) and not thinking alone. The
    one meaning of "its first token" here: the trace's milestone, what
    pre-empts an acknowledgement, and what wins a hedge all ask this."""
    return bool(getattr(event, "content", "") or getattr(event, "tool_call_fragment", False)
                or getattr(event, "final", False))


#: provider -> ``(decision) -> transport``: what a streamed call of that
#: provider is made through (an object with ``stream_completion``, yielding
#: the lane's stream events). DoubleWord's is the lane's own; another
#: provider's is registered by whatever adapts it (:func:`stream_transport`).
_TRANSPORTS: Dict[str, Callable[["LaneDecision"], Any]] = {}

#: provider -> the module that adapts it (its ``transport(decision)`` is the
#: factory), loaded the first time a call is to be made to that provider --
#: so the policy naming it (``hedging.secondary``) is all it takes.
_ADAPTERS = {"claude": "backend.core.claude_lane_transport"}


def stream_transport(provider: str, factory: Optional[Callable[["LaneDecision"], Any]]) -> None:
    """Register (None: remove) how streamed calls reach *provider* -- so a
    hedge's second request can be made to a provider other than the first's
    (``hedging.secondary`` in the policy file)."""
    if factory is None:
        _TRANSPORTS.pop(provider, None)
    else:
        _TRANSPORTS[provider] = factory


def cache_lifetime_s(provider: str) -> Optional[float]:
    """How long *provider*'s prompt cache keeps what a request of ours writes
    to it, as its adapter says (``cache_lifetime_s``); None for the lane's
    own provider (it has no adapter: its own setting applies) and for one
    with no adapter loaded."""
    import sys

    said = getattr(sys.modules.get(_ADAPTERS.get(provider, "")), "cache_lifetime_s", None)
    try:
        return float(said()) if callable(said) else None
    except Exception:  # noqa: BLE001 -- unsaid: counted over the whole window
        return None


def _transport(provider: str, decision: "LaneDecision") -> Any:
    """What streams *provider* here, or None when nothing does."""
    if provider == LANE:
        return provider_for(decision)
    factory = _TRANSPORTS.get(provider)
    if factory is None and provider in _ADAPTERS:
        try:
            import importlib
            factory = getattr(importlib.import_module(_ADAPTERS[provider]), "transport")
        except Exception as exc:  # noqa: BLE001 -- no adapter here: the call is not hedged to it, and says so
            logger.warning("[VoiceBrains] no transport for %s: %s: %s", provider, type(exc).__name__, exc)
            return None
        _TRANSPORTS[provider] = factory
    return factory(decision) if factory is not None else None


class LaneBrain:
    """The voice lane as a prompt-in, text-out brain: what the HUD's router,
    question answerer and tool loop are given. A *role* (the fast or deep
    brain), never a model: the policy names the model, and the call goes
    through the lane's seam, realtime -- never the batch queue a person
    would wait hours on."""

    async def prompt_only(self, prompt: str, *, caller_id: str, max_tokens: int, role: str = FAST) -> str:
        return await complete(role, [{"role": "user", "content": prompt}], caller_id=caller_id,
                              max_tokens=max_tokens)


def _finished(event: Any, paid: Any, stage: Any, model: str, mark: Tuple[int, Dict[str, str]],
              seen: Dict[str, int]) -> None:
    """A request's final event: its usage reported to its spending hold, and
    what it did recorded on its stage of the turn's trace."""
    from backend.core.ouroboros.governance.doubleword_provider import dw_cache_outcome
    from backend.core import turn_trace
    from backend.core.paid_prices import usage_from_openai
    usage = getattr(event, "usage", None) or {}
    if usage:
        paid.report(usage_from_openai(usage))
    size, tiers = mark
    # What the provider did with the marked prefix teaches what size of prefix it caches at all.
    dw_cache_outcome(model, size, usage)
    turn_trace.annotate(stage, reasoning_chars=seen["reasoning"], content_chars=seen["content"],
                        tool_calls=len(getattr(event, "tool_calls", ()) or ()),
                        finish=getattr(event, "finish_reason", ""),
                        prompt_tokens=usage.get("prompt_tokens"),
                        # of them, served from DoubleWord's prompt cache
                        cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                        # written to it by this call, and whether a prefix was marked at all
                        cache_written_tokens=usage.get("cache_creation_input_tokens"),
                        cache_marked=bool(size),
                        # the stable tiers this call sent (same digest: same cached bytes)
                        **{f"prefix_{name}": digest[:12] for name, digest in tiers.items()},
                        completion_tokens=usage.get("completion_tokens"))


async def stream(
    role: str,
    messages: List[Dict[str, Any]],
    *,
    decision: LaneDecision,
    caller_id: str,
    tools: Optional[List[Dict[str, Any]]] = None,
    max_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    hedge: Optional[bool] = None,
) -> AsyncIterator[Any]:
    """One streamed call of *role*: ``StreamDelta`` events. *temperature*,
    when given, is sent with this call only (None: the model's own). A transport
    failure is raised as :class:`BrainFault` and counted on the brain's
    breaker; a clean end closes it. A stop (CommandInterrupted) or a
    consumer that stops reading counts as neither. The provider's stream is
    always closed before this returns.

    A call that is slow to START answering may be asked a second time, and
    the first request to send anything is the answer (``brain_hedge``: only
    for a role the policy lists, never while money is tight; the request is
    pure -- words and tool NAMES come back, and what they name is run by the
    caller, once). *hedge* False forbids it for this call. Each request holds
    its own spend; the one that loses is settled as a request cut short."""
    from backend.core.ouroboros.governance.doubleword_provider import (
        _reasoning_request_params, _wire_reasoning_params, dw_cache_stable_system,
    )
    from backend.core import prompt_layout
    from backend.core.prime_client import closing_stream

    cfg = brain_config(role)
    if cfg is None:
        raise BrainFault("not_configured", role)
    # Tools are the first bytes of the prefix a provider caches: sent in one
    # canonical form, whoever built them (core.prompt_layout).
    tools = prompt_layout.canonical(tools) if tools else tools
    #: For each model asked: how much of its request stood at or ahead of a
    #: cache point (tools + system text, in characters; 0: none marked), and
    #: the digests of the prompt's stable tiers.
    marks: Dict[str, Tuple[int, Dict[str, str]]] = {}
    provider = provider_for(decision)
    call_kind = caller_id.rstrip('0123456789-')
    limit = int(max_tokens or cfg.max_tokens)

    def body_for(messages: List[Dict[str, Any]], model: str, to: str = LANE) -> Dict[str, Any]:
        """The request to *model* of provider *to*, from the messages as the seam sanitized them (``paid.payload``)."""
        body: Dict[str, Any] = {
            "model": model,
            # The prompt's fixed front is marked for DoubleWord's cache, per kind
            # of call (the caller's id without its counter: "hands-3" is "hands").
            # (Its reuse is counted for THIS provider and model, within that
            # provider's own cache lifetime: a second request made to another
            # provider once in a while is not marked for a cache nobody reads.)
            "messages": dw_cache_stable_system(messages, kind=f"{model}|{call_kind}", model=model, tools=tools,
                                               provider="" if to == LANE else to,
                                               cache_ttl_s=cache_lifetime_s(to)),
            "max_tokens": limit,
            **_wire_reasoning_params(_reasoning_request_params(effort=cfg.reasoning_effort,
                                                               model=model)),
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if temperature is not None:
            body["temperature"] = float(temperature)
        marked = prompt_layout.marked_chars(body["messages"])
        system = messages[0].get("content") if messages and isinstance(messages[0], dict) else None
        marks[model] = (marked + len(prompt_layout.tools_bytes(tools)) if marked else 0,
                        prompt_layout.digests(system, tools))
        return body
    gate = breaker(role)
    from backend.core import brain_hedge, turn_trace
    from backend.core.paid_prices import usage_from_openai
    brain = role.split("_", 1)[-1]
    #: Each leg's spending hold and when it was asked (for a leg that loses a hedge).
    legs: Dict[int, Dict[str, Any]] = {}
    sent = asyncio.Event()
    #: Whom each request is made to: the first to the role's own provider and
    #: model; a second to wherever the hedge's plan says (set below).
    targets: Dict[int, Tuple[str, str, Any]] = {0: (LANE, cfg.model, provider)}

    async def leg(index: int) -> AsyncIterator[Any]:
        """One request of this call: its own spending hold, its own stage of
        the turn's trace (core.turn_trace), its first token a milestone the
        watchdog expects, its thinking and answer apart."""
        to, model, transport = targets[index]
        stage = turn_trace.start(f"brain.{brain}", model=model, tools=len(tools or ()),
                                 **({"leg": "hedge"} if index else {}), **({"provider": to} if to != LANE else {}))
        turn_trace.expect(f"{brain}_first_token")
        began, seen = time.monotonic(), {"reasoning": 0, "content": 0}
        legs[index] = {"began": began, "stage": stage}
        failed: Optional[BaseException] = None
        try:
            async with paid_call(to, model, job=f"{role}:{call_kind}", decision=decision,
                                 payload=messages, tools=tools, max_output_tokens=limit) as paid, \
                    closing_stream(transport.stream_completion(
                        body_for(paid.payload, model, to), caller_id=caller_id,
                        first_chunk_timeout_s=first_chunk_timeout_s(role, model),
                        think_budget_s=think_budget_for(role, model),
                        spend_scope=decision.spend_scope(),
                        # Another provider's transport is told the job, to ask it as the policy asks that job.
                        **({"job": f"{role}:{call_kind}"} if to != LANE else {}),
                    )) as events:
                legs[index].update(paid=paid, sent=time.monotonic())
                if index == 0:
                    sent.set()                           # in the provider's hands: the hedge window opens
                async for event in events:
                    paid.sent()                          # an answer is coming: the request was taken
                    for kind in ("reasoning", "content"):
                        text = getattr(event, kind, "") or ""
                        paid.emitted(text)
                        if text:
                            if not seen[kind]:
                                turn_trace.annotate(stage, **{f"first_{kind}_ms": round((time.monotonic() - began) * 1000)})
                            seen[kind] += len(text)
                    if substantive(event):
                        turn_trace.milestone(f"{brain}_first_token")
                    if not getattr(event, "final", False) and getattr(event, "usage", None):
                        # What the request has cost so far, as its provider counts it (the
                        # prompt's exact tokens, what was read from and written to the cache):
                        # a request cut short from here is settled on these, not on a ceiling.
                        paid.report_input(usage_from_openai(event.usage))
                    if getattr(event, "final", False):
                        gate.record_success()
                        _finished(event, paid, stage, model, marks.get(model, (0, {})), seen)
                    yield event
        except (asyncio.CancelledError, GeneratorExit) as exc:
            failed = exc
            raise
        except Exception as exc:  # noqa: BLE001 -- classified; a stop passes through
            failed = exc
            from backend.core.command_cancel import CommandInterrupted
            if isinstance(exc, CommandInterrupted):
                raise
            fault = classify(exc)
            gate.record_failure(fault)
            logger.warning("[VoiceBrains] %s call failed (%s): %s", role, fault.kind, fault.detail)
            raise fault from exc
        finally:
            turn_trace.finish(stage, failed if isinstance(failed, Exception) else None)

    # Each request is a generator of its own, relayed here: closed on the way
    # out however that way is taken (``closing_stream``). ``async for`` does
    # not close what it reads -- a listener who stops reading (a barge-in)
    # would leave the request, and its spending hold, open until the garbage
    # collector found it.
    hedging = brain_hedge.window(role, cfg.model, provider=LANE, allowed=hedge)
    if hedging is not None:
        second = _transport(hedging.provider, decision)
        if second is None:
            # Named in the policy, and nothing here streams from it: said, not
            # quietly made to the first provider instead.
            logger.info("[VoiceBrains] %s is not hedged: hedging.secondary names %s, and the lane has no streaming "
                        "transport for it", role, hedging.provider)
            hedging = None
        else:
            targets[1] = (hedging.provider, hedging.model, second)
    if hedging is None:
        async with closing_stream(leg(0)) as only:
            async for event in only:
                yield event
        return

    async def may_hedge() -> bool:
        """Asked only once the first request has been silent for the whole
        window: may a second be paid for now?"""
        yes, why = await brain_hedge.affordable(hedging.provider)
        if not yes:
            turn_trace.annotate((legs.get(0) or {}).get("stage"), hedge=f"not made: {why}")
            logger.info("[VoiceBrains] %s (%s) sent nothing in %.2fs; not asked a second time: %s", role, call_kind,
                        hedging.delay_s, why)
        return yes

    def hedged() -> None:
        logger.info("[VoiceBrains] %s (%s) sent nothing in %.2fs (%s): asking a second time (%s %s)", role,
                    call_kind, hedging.delay_s, hedging.basis, hedging.provider, hedging.model)
        # A second request was made: the model IS slow to start. The turn's
        # ladder may say so (``progress_feedback``: "One second.").
        from backend.core import progress_feedback
        progress_feedback.hedge_fired()

    def decided(winner: int, loser: Optional[int]) -> None:
        """A leg sent its first event: the call is its. The other -- a request
        that LEFT -- is settled as one cut short (its prompt, and what it had
        written), never released as if it had not been sent; and the time it
        had already taken is kept as evidence of how slow a first token can be."""
        won = legs.get(winner) or {}
        if loser is not None or 1 in legs:
            turn_trace.annotate(won.get("stage"), hedge="won")
        turn_trace.annotate(won.get("stage"), hedge_after_ms=round(hedging.delay_s * 1000))
        lost = legs.get(loser) if loser is not None else None
        if lost is None or "sent" not in lost:
            return                                       # never sent: its wait says nothing of the model
        waited_ms = (time.monotonic() - lost["sent"]) * 1000.0
        turn_trace.annotate(lost.get("stage"), hedge="lost", cancelled_after_ms=round(waited_ms))
        if lost.get("paid") is not None:
            lost["paid"].sent()
        try:
            from backend.core.ouroboros.governance.dw_discovery_runner import get_ttft_observer
            observer = get_ttft_observer()
            if observer is not None:
                # At least this long, for the model that was waited on: the tail is not forgotten.
                observer.record_ttft(targets[loser][1], int(waited_ms))
        except Exception:  # noqa: BLE001 -- evidence, never a reason to fail the call
            logger.debug("[VoiceBrains] a lost leg's wait was not recorded", exc_info=True)
        logger.info("[VoiceBrains] %s (%s): the %s request answered first; the other was cancelled after %.2fs",
                    role, call_kind, "second" if winner else "first", waited_ms / 1000.0)

    async with closing_stream(brain_hedge.race(leg(0), lambda: leg(1), hedging.delay_s, may_hedge=may_hedge,
                                               substantive=substantive, on_hedge=hedged,
                                               on_decided=decided, sent=sent)) as raced:
        async for event in raced:
            yield event


def doubleword_body(model: str, effort: str, max_tokens: int) -> Tuple[Dict[str, Any], str]:
    """A DoubleWord request for *model* without its messages, and the price
    mode it asks for: *effort*'s reasoning as the provider writes it, and its
    realtime tier where the model takes one (``apply_rt_service_tier``).

    For a caller that may not import O+V itself -- the desktop engine ships to
    consumers and O+V does not (desktop_distribution.md D2); sight's
    understand stage asks DoubleWord through here."""
    from backend.core.ouroboros.governance import doubleword_provider as dw
    from backend.core.ouroboros.governance.metered_doubleword import mode_of

    thinking = dw._reasoning_request_params(effort=effort, model=model)
    body = dw.apply_rt_service_tier({"model": model, "max_tokens": int(max_tokens),
                                     **dw._wire_reasoning_params(thinking)}, model)
    return body, mode_of(body)


__all__ = ["DEEP", "FAST", "BrainConfig", "BrainFault", "LaneBrain", "LaneDecision", "PaidCall", "brain_config",
           "breaker", "call", "claude_client", "claude_message", "claude_request", "claude_stream", "classify", "doubleword_body",
           "job_model", "job_spec", "first_chunk_timeout_s", "lane_decision", "missing_models", "outbound",
           "open_call", "paid_call", "prompt_ceiling_tokens", "release_handed_over", "settle_handed_over", "provider_for", "reset_providers", "setting_float", "setting_int",
           "stream", "stream_transport", "substantive", "text_of", "think_budget_for", "two_brain_enabled", "two_brain_mode"]


async def call(role: str, messages: List[Dict[str, Any]], *, caller_id: str,
               tools: Optional[List[Dict[str, Any]]] = None,
               max_tokens: Optional[int] = None,
               temperature: Optional[float] = None) -> Tuple[str, Any]:
    """One whole call of *role* (:func:`stream`), for a caller that is not a
    voice: its text and its final event (``tool_calls``). The lane's own
    decision, breaker and faults; raises :class:`BrainFault` when the lane
    cannot serve."""
    from backend.core.prime_client import closing_stream

    decision = lane_decision()
    if not decision.allowed:
        raise BrainFault("lane_off", decision.reason)
    parts: List[str] = []
    final = None
    async with closing_stream(stream(role, messages, decision=decision, caller_id=caller_id,
                                     tools=tools, max_tokens=max_tokens, temperature=temperature)) as events:
        async for event in events:
            if getattr(event, "content", None):
                parts.append(event.content)
            if getattr(event, "final", False):
                final = event
    if final is None:
        raise BrainFault("malformed", "the stream ended without its end")
    return "".join(parts).strip(), final


async def complete(role: str, messages: List[Dict[str, Any]], *, caller_id: str,
                   max_tokens: Optional[int] = None) -> str:
    """A whole answer from one streamed call of *role* (:func:`stream`), for a
    caller that wants text, not a voice: the lane's own decision, breaker and
    faults. Raises :class:`BrainFault` when the lane cannot serve (switched
    off, not configured, a transport fault)."""
    from backend.core.prime_client import closing_stream

    decision = lane_decision()
    if not decision.allowed:
        raise BrainFault("lane_off", decision.reason)
    parts: List[str] = []
    async with closing_stream(stream(role, messages, decision=decision, caller_id=caller_id,
                                     max_tokens=max_tokens)) as events:
        async for event in events:
            if getattr(event, "content", None):
                parts.append(event.content)
    return "".join(parts).strip()


# ---------------------------------------------------------------------------
# Work nobody is waiting on
# ---------------------------------------------------------------------------

#: Who answered a background call (``background_text``).
SERVED_LOCAL = "local"
SERVED_LANE = LANE


def _is_this_network(host: str) -> bool:
    """Is *host* this machine or the operator's own network -- a brain that
    costs nothing per call? (A name other than localhost is not looked up:
    that would be a blocking read, and a public endpoint is not this.)"""
    import ipaddress

    host = (host or "").strip().strip("[]").lower()
    if host in ("localhost", ""):
        return host == "localhost"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host.endswith(".local")
    return address.is_loopback or address.is_private


async def _local_text(messages: List[Dict[str, Any]], max_tokens: int) -> Optional[str]:
    """The local brain's whole answer, or None when this host has none that
    is serving NOW. Asked only when it already reports itself available:
    nothing is started, woken or waited for on behalf of background work.
    A fault of the local brain is not this call's failure -- the lane may
    still serve -- so it is logged and None is returned."""
    from backend.core.ouroboros.governance.provider_topology import local_lane_available

    if not local_lane_available():
        return None
    try:
        from backend.core.prime_client import get_prime_client

        client = await get_prime_client()
        if not client.is_available() or not _is_this_network(getattr(client._config, "prime_host", "")):
            return None
        system = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
        said = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") != "system")
        response = await client.generate(prompt=said, system_prompt=system or None, max_tokens=int(max_tokens),
                                         temperature=0.0)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- parked, breaker open, unreachable: the lane is asked instead
        logger.info("[VoiceBrains] the local brain did not take background work: %s: %s",
                    type(exc).__name__, str(exc)[:160])
        return None
    text = str(getattr(response, "content", "") or "").strip()
    if getattr(response, "fallback_used", False) or not text:
        return None                                      # not the local brain's own answer
    return text


async def background_text(messages: List[Dict[str, Any]], *, caller_id: str,
                          max_tokens: Optional[int] = None) -> Tuple[str, str]:
    """A whole answer for work nobody is waiting on (reading settled turns
    for facts): from whichever brain can serve it at the least cost NOW.
    The caller names no provider and no model.

    1. The local brain, when this host has one on its own network and it is
       already serving -- at no cost per call.
    2. Else the fast brain's lane, under that lane's own decision, breaker
       and budget (:func:`complete`), exactly as a spoken turn is served.

    Returns ``(text, served_by)``. Raises :class:`BrainFault` when neither
    can serve -- ``lane_off`` and its kin are standing conditions, not
    failures of the work: the caller keeps it for later."""
    budget = int(max_tokens or _DEFAULT_MAX_TOKENS[FAST])
    local = await _local_text(messages, budget)
    if local is not None:
        from backend.core import spend_ledger
        await spend_ledger.note_local("local_jprime", f"{FAST}:{caller_id.rstrip('0123456789-')}")
        return local, SERVED_LOCAL
    try:
        return await complete(FAST, messages, caller_id=caller_id, max_tokens=budget), SERVED_LANE
    except BrainFault:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- a transport fault, said in the lane's own terms
        raise classify(exc) from exc


#: Faults that are a standing condition of the lane, not a failed attempt:
#: work kept for later is not counted as having been tried.
STANDING_FAULTS = frozenset({"lane_off", "economic", "not_configured", "breaker_open", "model_missing", "auth",
                             "spend_cap", "yield_to_live", "unpriced", "ledger", "gated", "task_budget_exhausted"})
# (``unsanitized`` is not standing: the next request's words may read fine.)

