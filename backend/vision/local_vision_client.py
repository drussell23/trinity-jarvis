"""Local vision model client: screenshots -> text through an OpenAI-compatible server.

The paid vision lanes (Claude, DoubleWord) are off on a local-first host. This
client asks an OpenAI-compatible ``/chat/completions`` endpoint that accepts
``image_url`` data URIs. By default that is J-Prime -- the same Mind the
generation lane is served by (llama.cpp with the model's --mmproj projector),
so one process owns the card, the training lease covers vision too, and the
primary model is never evicted for a screenshot (J-Prime pins it).

Which model sees is the Mind's knowledge. Where the Mind is declared
(``backend.core.prime_endpoint``), this client asks it as the Mind
(:data:`MIND`) and the Mind picks its vision model -- on a host whose Mind
answers through an upstream lane, a screenshot costs what that lane charges,
and the operator's one spending switch is enforced there. 2026-11-11: with no
model named in the Body this client was "disabled", so JARVIS answered "I
don't have a vision model configured" beside a Mind that could see.

Positions in an answer are on the grid the answering model uses
(:attr:`VisionAnswer.grid`: 1000 for a 0-1000 grid, None for the pixels of
the image sent); :func:`to_pixels` turns one into a point of a target frame.

Configuration (no model name is hardcoded):
  JARVIS_VISION_MODEL_NAME      a model to ask by name instead of the Mind's
                                choice. Unset and no Mind declared = disabled.
                                Shared with InteractiveBrainRouter's vision lane.
  JARVIS_VISION_COORDINATE_GRID the grid of a model named here, when its
                                server does not say (the Mind does)
  JARVIS_LOCAL_VISION_URL       base URL override; default: J-Prime's endpoint
                                (trinity_siblings, the generation lane's own) + /v1
  JARVIS_LOCAL_VISION_ENABLED   "false" disables even when a model is named
  JARVIS_LOCAL_VISION_MAX_DIM   longest image side sent, default 1280
  JARVIS_LOCAL_VISION_TIMEOUT_S request timeout, default 120 (covers a cold load)

Use an INSTRUCT (non-thinking) model. Ollama's OpenAI endpoint ignores
``think``/``reasoning_effort``, so a thinking model spends the whole token
budget reasoning and returns empty content -- reported here as
``reasoning_only`` rather than as a blank answer.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Optional, Tuple

logger = logging.getLogger(__name__)

#: What the Mind is asked as: the Mind itself, not a model name.
MIND = "jarvis-prime"
#: Who this client is to the screen gate (backend.core.frame_gate): the policy
#: names what each caller's pictures are checked for.
MIND_CALLER = "mind"
GRID_ENV = "JARVIS_VISION_COORDINATE_GRID"


@dataclass
class VisionAnswer:
    ok: bool
    text: str = ""
    model: str = ""
    latency_ms: float = 0.0
    error: Optional[str] = None
    #: The grid positions in ``text`` are on: N for a 0..N grid whatever the
    #: image's size, None for the pixels of the image that was sent.
    grid: Optional[int] = None
    #: The vision role the Mind answered as (its roster: DOUBLEWORD_VISION_ROLES).
    role: Optional[str] = None
    #: Token usage as the answer reported it (what the look cost).
    usage: Optional[dict] = None


#: What a look is FOR -- the Mind picks the model that does it best (its
#: roster, ``DOUBLEWORD_VISION_ROLES``; measured 2026-11-15): LOOK reads and
#: judges a screen (asked most, so the model that bills least per image),
#: LOCATE finds where a control is (a click borrows the user's cursor, so the
#: most precise model). A role the Mind has not declared is its default model.
LOOK = "look"
LOCATE = "locate"
ROLE_KEY = "vision_role"          # the request metadata key the Mind reads


def position_of(value: Any) -> Optional[Tuple[float, float]]:
    """A position in a model's answer, in whatever shape the model uses:
    ``{"x", "y"}``, Qwen's native ``{"point_2d": [x, y]}``, or a box
    (``bbox_2d`` / ``bbox``: its centre). None when there is none."""
    if isinstance(value, dict):
        if "x" in value and "y" in value:
            try:
                return float(value["x"]), float(value["y"])
            except (TypeError, ValueError):
                return None
        for key in ("point_2d", "point"):
            point = value.get(key)
            if isinstance(point, (list, tuple)) and len(point) == 2:
                try:
                    return float(point[0]), float(point[1])
                except (TypeError, ValueError):
                    return None
        for key in ("bbox_2d", "bbox"):
            box = value.get(key)
            if isinstance(box, (list, tuple)) and len(box) == 4:
                try:
                    x0, y0, x1, y1 = (float(v) for v in box)
                except (TypeError, ValueError):
                    return None
                return (x0 + x1) / 2.0, (y0 + y1) / 2.0
    if isinstance(value, (list, tuple)) and value:
        return position_of(value[0])            # a list of points: the first
    return None


def _grid(value: Any) -> Optional[int]:
    try:
        grid = int(value)
    except (TypeError, ValueError):
        return None
    return grid if grid > 0 else None


def to_pixels(x: float, y: float, *, grid: Optional[int], sent: Tuple[int, int],
              target: Tuple[int, int]) -> Tuple[int, int]:
    """A position a vision model gave, as a point of *target* (width, height).

    *grid* is the answer's (:attr:`VisionAnswer.grid`); with None the position
    is in pixels of the image *sent* (its width, height). The result is
    clamped into the target: a model that answers just past an edge means
    the edge."""
    span_x, span_y = (grid, grid) if grid else sent
    width, height = target
    px = round(float(x) / max(span_x, 1) * width)
    py = round(float(y) / max(span_y, 1) * height)
    return min(max(px, 0), max(width - 1, 0)), min(max(py, 0), max(height - 1, 0))


def to_jpeg(image: Any, max_dim: int) -> Tuple[bytes, Tuple[int, int]]:
    """PNG/JPEG bytes, PIL image or RGB ndarray -> (JPEG bytes no larger than
    max_dim, their (width, height)): the size the model is shown, which is
    what a position in pixels of "the image sent" is measured against."""
    from PIL import Image

    if isinstance(image, (bytes, bytearray)):
        img = Image.open(io.BytesIO(image))
    elif hasattr(image, "save"):
        img = image
    else:
        img = Image.fromarray(image)
    img = img.convert("RGB")
    if max(img.size) > max_dim:
        img = img.copy()
        img.thumbnail((max_dim, max_dim))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue(), img.size


def _mind_v1() -> str:
    """The Mind's OpenAI surface, from the one place that says where the Mind
    is (``backend.core.prime_endpoint``)."""
    from backend.core.prime_endpoint import prime_base_url
    return prime_base_url().rstrip("/") + "/v1"


def _mind_declared() -> bool:
    from backend.core.prime_endpoint import prime_configured
    return prime_configured()


def _apis_answer() -> bool:
    """The policy puts looks to the APIs (``vision_brain.serves_from: apis``): no Mind is needed."""
    from backend.vision import vision_brain
    return vision_brain.serves_from() == vision_brain.APIS


def _images_in(messages: Any) -> list:
    """The pictures in an OpenAI-format conversation, as they would leave."""
    from backend.core.voice_brain_lane import _images
    return _images(messages, [])


class LocalVisionClient:
    def __init__(self, base_url: Optional[str] = None, model: Optional[str] = None,
                 timeout_s: Optional[float] = None, max_dim: Optional[int] = None) -> None:
        self._base_url = base_url
        #: A model asked for by name; "" asks the Mind as the Mind.
        self.named_model = model if model is not None else os.environ.get("JARVIS_VISION_MODEL_NAME", "").strip()
        self.timeout_s = timeout_s or float(os.environ.get("JARVIS_LOCAL_VISION_TIMEOUT_S", "120"))
        self.max_dim = max_dim or int(os.environ.get("JARVIS_LOCAL_VISION_MAX_DIM", "1280"))

    @property
    def base_url(self) -> str:
        """Read when asked: the supervisor moves the Mind while it runs."""
        return (self._base_url or os.environ.get("JARVIS_LOCAL_VISION_URL") or _mind_v1()).rstrip("/")

    @property
    def model(self) -> str:
        """What is asked: the model named here, else the Mind."""
        return self.named_model or MIND

    @property
    def enabled(self) -> bool:
        """There is someone to ask: a model named here, or a declared Mind
        (which says, when asked, whether it can see)."""
        flag = os.environ.get("JARVIS_LOCAL_VISION_ENABLED", "true").strip().lower()
        return flag != "false" and (bool(self.named_model) or _mind_declared() or _apis_answer())

    def why_disabled(self) -> str:
        """Why there is no one to ask ("" when there is)."""
        if self.enabled:
            return ""
        if os.environ.get("JARVIS_LOCAL_VISION_ENABLED", "true").strip().lower() == "false":
            return "disabled by JARVIS_LOCAL_VISION_ENABLED"
        return "no Mind is declared and JARVIS_VISION_MODEL_NAME is not set"

    def image_part(self, image: Any) -> dict:
        """One OpenAI ``image_url`` content part (JPEG, longest side <= max_dim)."""
        return self.encode(image)[0]

    def encode(self, image: Any) -> Tuple[dict, Tuple[int, int]]:
        """:meth:`image_part` and the (width, height) the model is shown --
        the *sent* of :func:`to_pixels` for an answer in image pixels."""
        jpeg, size = to_jpeg(image, self.max_dim)
        # The JPEG is the picture it was made from: painted and cleared to leave if that was.
        from backend.core import painted_pictures
        from backend.core.secret_vault import carry_clearance
        carry_clearance(image, jpeg)
        painted_pictures.carry(image, jpeg)
        return ({"type": "image_url",
                 "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
                size)

    async def describe(self, image: Any, prompt: str, *, max_tokens: int = 300,
                       priority: Optional[str] = None, role: Optional[str] = None) -> VisionAnswer:
        """Ask the model about one image. Never raises; failures come back as ``ok=False``."""
        if not self.enabled:
            return VisionAnswer(ok=False, error="disabled")
        try:
            # Decoded, resized and encoded off the event loop: a whole
            # screenshot's JPEG is tens of ms, more under memory pressure.
            from backend.core.async_offload import call_off_loop
            part = await call_off_loop(self.image_part, image)
        except Exception as e:  # noqa: BLE001 -- undecodable input
            return VisionAnswer(ok=False, model=self.model, error=f"bad_image: {e}")
        return await self.chat(
            [{"role": "user", "content": [part, {"type": "text", "text": prompt}]}],
            max_tokens=max_tokens, priority=priority, role=role,
        )

    async def chat(self, messages: list, *, max_tokens: int = 300,
                   temperature: float = 0.1, priority: Optional[str] = None,
                   role: Optional[str] = None) -> VisionAnswer:
        """OpenAI-format conversation (system prompt, multi-image turns) to the
        vision brain the policy names (``backend.vision.vision_brain``: the APIs
        directly, or J-Prime). Never raises; failures come back as ``ok=False``.

        ``priority``: "foreground" when a person is waiting on this answer
        (their own question, a task they gave). J-Prime may then swap out an
        idle primary model to admit the vision model; background reads
        (monitoring, sensors) never cost the primary a reload.
        """
        if not self.enabled:
            return VisionAnswer(ok=False, error="disabled")
        # Whoever answers, the pictures leave only as the one gate clears them
        # (backend.core.frame_gate), asked as the Mind: its profile is the
        # policy's (vision_egress.mask_gate.callers.mind); a screenshot taken after
        # this request typed a secret into a field does not leave in pixels.
        from backend.core.frame_gate import FrameFacts, evaluate_frame_egress
        verdict = evaluate_frame_egress(MIND_CALLER, FrameFacts(images=_images_in(messages)))
        looked = _turn_ledger(verdict, role)
        if not verdict.allowed:
            looked(False, "withheld")
            return VisionAnswer(ok=False, model=self.model,
                                error=f"withheld: {verdict.detail or verdict.reason.value}")
        from backend.vision import vision_brain
        if vision_brain.serves_from() == vision_brain.APIS:
            return await _via_apis(messages, max_tokens, role, looked)
        return await self._via_mind(messages, max_tokens=max_tokens, temperature=temperature,
                                    priority=priority, role=role, looked=looked)

    async def _via_mind(self, messages: list, *, max_tokens: int, temperature: float,
                        priority: Optional[str], role: Optional[str], looked: Any) -> VisionAnswer:
        """The look asked of J-Prime, which picks the model for *role* (LOOK / LOCATE)."""
        from backend.core import turn_trace

        headers = {"X-JPrime-Priority": priority} if priority else {}
        payload = {"model": self.model, "temperature": temperature, "max_tokens": max_tokens, "messages": messages}
        if role:
            payload["metadata"] = {ROLE_KEY: role}
        started = time.monotonic()
        # A stage of the turn it serves (core.turn_trace; outside a turn, nothing).
        try:
            async with turn_trace.span("vision.chat", model=self.model, role=role or "", priority=priority or ""):
                data = await self._post(payload, headers)
        except _NotAnswered as e:
            looked(False, "http", (time.monotonic() - started) * 1000)
            return VisionAnswer(ok=False, model=self.model, error=f"http_{e.status}: {e.body}",
                                latency_ms=(time.monotonic() - started) * 1000)
        except Exception as e:  # noqa: BLE001 -- refused, unreachable, timeout
            looked(False, _failure(e), (time.monotonic() - started) * 1000)
            return VisionAnswer(ok=False, model=self.model, error=f"{type(e).__name__}: {e}",
                                latency_ms=(time.monotonic() - started) * 1000)
        return _mind_answer(data, self.model, (time.monotonic() - started) * 1000, looked)

    async def _post(self, payload: dict, headers: dict) -> Any:
        """*payload* to the Mind, and its answer. Its pictures leave only as
        ``image_egress`` allows (approved, recorded, counted): raises
        ``ImageRefused`` before anything is sent, :class:`_NotAnswered` on a
        status other than 200."""
        import aiohttp

        from backend.core import image_egress
        send = image_egress.Send(MIND_CALLER, image_egress.LOCAL, "jprime", str(payload.get("model") or ""))
        async with image_egress.sending(payload, send), \
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout_s)) as s:
            async with s.post(f"{self.base_url}/chat/completions", json=payload, headers=headers) as r:
                if r.status != 200:
                    raise _NotAnswered(r.status, (await r.text())[:400])
                return await r.json()

    # -- the vision-analyzer contract -------------------------------------------------
    # PureVisionIntelligence (backend/api) talks to one "vision client" through
    # two calls, built for Claude. Serving them here makes the local model a
    # vision LANE, not just a helper: the handler picks Claude only where the
    # paid-lane authority allows it, and this otherwise. Failures RAISE, so the
    # intelligence's circuit breaker counts them instead of reading "" as an
    # answer.

    async def analyze_image_with_prompt(self, image: Any, prompt: str,
                                        max_tokens: int = 500) -> dict:
        answer = await self.describe(image, prompt, max_tokens=max_tokens)
        return self._as_analysis(answer)

    async def analyze_multiple_images_with_prompt(self, images: list, prompt: str,
                                                  max_tokens: int = 1000) -> dict:
        """*images*: ``[{"image": ..., "label": "Desktop 2"}, ...]`` -- each image
        is introduced by its label so the model can tell them apart."""
        if not self.enabled:
            return self._as_analysis(VisionAnswer(ok=False, error="disabled"))
        content: list = []
        from backend.core.async_offload import call_off_loop
        try:
            for item in images:
                if item.get("label"):
                    content.append({"type": "text", "text": f"{item['label']}:"})
                content.append(await call_off_loop(self.image_part, item["image"]))     # off the loop
        except Exception as e:  # noqa: BLE001 -- undecodable input
            return self._as_analysis(VisionAnswer(ok=False, model=self.model, error=f"bad_image: {e}"))
        content.append({"type": "text", "text": prompt})
        answer = await self.chat([{"role": "user", "content": content}], max_tokens=max_tokens)
        return self._as_analysis(answer)

    @staticmethod
    def _as_analysis(answer: VisionAnswer) -> dict:
        if not answer.ok:
            raise VisionUnavailable(answer.error or "unknown", model=answer.model)
        return {"content": answer.text, "success": True, "model": answer.model,
                "latency_ms": round(answer.latency_ms)}


def _turn_ledger(verdict: Any, role: Optional[str]) -> Any:
    """How the turn's ledger keeps one look (``core.turn_trace.looked``): the gate's answer and how
    the look ended -- never the picture, the answer or an error's text."""
    from backend.core import turn_trace

    def looked(ok: bool, failure: str = "", ms: float = 0.0) -> None:
        turn_trace.looked(caller=verdict.caller, profile=verdict.profile, reason=verdict.reason.value,
                          role=role or "", ms=ms, ok=ok, failure=failure)
    return looked


def _mind_answer(data: Any, asked: str, latency: float, looked: Any) -> VisionAnswer:
    """J-Prime's reply as a :class:`VisionAnswer`: the model that answered, not the one asked for."""
    msg = (data.get("choices") or [{}])[0].get("message", {})
    text = (msg.get("content") or "").strip()
    served = str(data.get("model") or asked)
    if not text:
        err = "reasoning_only" if msg.get("reasoning") or msg.get("reasoning_content") else "empty_answer"
        looked(False, err, latency)
        return VisionAnswer(ok=False, model=served, error=err, latency_ms=latency)
    routing = data.get("x_jarvis_routing") if isinstance(data.get("x_jarvis_routing"), dict) else {}
    grid = _grid(routing.get("coordinate_grid")) if "coordinate_grid" in routing else _grid(os.environ.get(GRID_ENV))
    looked(True, ms=latency)
    return VisionAnswer(ok=True, text=text, model=served, latency_ms=latency, grid=grid,
                        role=routing.get("vision_role"),
                        usage=data.get("usage") if isinstance(data.get("usage"), dict) else None)


async def _via_apis(messages: list, max_tokens: int, role: Optional[str], looked: Any) -> VisionAnswer:
    """The look asked of the APIs the policy names for *role* (``vision_brain``), hedged."""
    from backend.core import turn_trace
    from backend.vision import vision_brain

    started = time.monotonic()
    try:
        async with turn_trace.span("vision.chat", model=vision_brain.APIS, role=role or "", priority=""):
            seen = await vision_brain.ask(messages, max_tokens=max_tokens, role=role)
    except vision_brain.BrainUnreadable as exc:
        looked(False, "policy")
        return VisionAnswer(ok=False, error=f"policy: {exc}")
    latency, answer = (time.monotonic() - started) * 1000, seen.answer
    if not answer.ok:
        looked(False, answer.outcome, latency)
        return VisionAnswer(ok=False, model=answer.model, latency_ms=latency, role=seen.role,
                            error=f"{answer.outcome}: {answer.detail}"[:300])
    looked(True, ms=latency)
    return VisionAnswer(ok=True, text=answer.text.strip(), model=answer.model, latency_ms=latency,
                        grid=seen.grid, role=seen.role, usage=answer.usage or None)


class VisionUnavailable(RuntimeError):
    """The local vision model could not answer (disabled, unreachable,
    refused, or produced no text)."""

    def __init__(self, reason: str, model: str = "") -> None:
        super().__init__(f"local vision model{f' {model}' if model else ''} unavailable: {reason}")
        self.reason = reason
        self.model = model


_client: Optional[LocalVisionClient] = None


class _NotAnswered(RuntimeError):
    """The Mind answered with a status other than 200."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"http_{status}")
        self.status, self.body = status, body


def _failure(error: BaseException) -> str:
    """How a look that never got an answer ended, as the turn's ledger says it."""
    import aiohttp

    from backend.core.image_egress import ImageRefused
    if isinstance(error, ImageRefused):
        return "withheld"
    if isinstance(error, asyncio.TimeoutError):
        return "timeout"
    return "unreachable" if isinstance(error, (aiohttp.ClientConnectionError, OSError)) else "error"


def get_local_vision_client() -> LocalVisionClient:
    global _client
    if _client is None:
        _client = LocalVisionClient()
    return _client
