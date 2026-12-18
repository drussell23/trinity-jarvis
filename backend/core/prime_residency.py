"""
prime_residency - whether J-Prime has a text model loaded, and loading one.

J-Prime's engine loads a model on its first request and swaps the text model
out to admit vision for a foreground request. Every timeout JARVIS sets for
the Mind assumes a resident model, so two facts are asked here, of the one
place the Mind is (``backend.core.prime_endpoint``):

* how much longer the next text request needs because none is resident
  (:func:`cold_load_allowance_s`) -- without it a command right after a
  screen question expired mid-reload at the classifier;
* loading the default text model during the boot
  (:func:`ensure_text_model_resident`) -- the first command after a boot
  otherwise paid the whole load (~15 s against ~0.6 s, 2026-10-14 10:29).

Both read the server fresh (a swap is seconds old). Unknown health grants
nothing extra and loads nothing. NEVER raises.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Tuple

logger = logging.getLogger(__name__)

#: How long a load may take, and the allowance added while one is needed.
_COLD_LOAD_ENV = "JARVIS_PRIME_COLD_LOAD_BUDGET_S"
#: The listing whose entries say which models are loaded.
_HEALTH_ENDPOINT_ENV = "JARVIS_PRIME_HEALTH_ENDPOINT"
#: How long a health read may take.
_HEALTH_TIMEOUT_S = 5.0


def cold_load_budget_s() -> float:
    return float(os.getenv(_COLD_LOAD_ENV, "90"))


def text_model_loaded(data: Any) -> bool:
    """Whether the server's model listing shows a text model resident.

    J-Prime's OpenAI listing marks each model ``loaded`` (and ``vision``); a
    server that reports a single ``model_loaded`` flag is read as such."""
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        return any(isinstance(m, dict) and m.get("loaded") and not m.get("vision") for m in data["data"])
    return bool(isinstance(data, dict) and data.get("model_loaded", False))


async def health() -> Tuple[bool, bool]:
    """``(answering, text_model_loaded)`` as J-Prime says now; ``(False,
    False)`` when it does not answer."""
    import httpx

    from backend.core.prime_endpoint import prime_base_url

    url = prime_base_url() + os.getenv(_HEALTH_ENDPOINT_ENV, "/v1/models")
    try:
        async with httpx.AsyncClient(timeout=_HEALTH_TIMEOUT_S) as client:
            resp = await client.get(url)
        if resp.status_code != 200:
            return False, False
        return True, text_model_loaded(resp.json())
    except Exception as exc:  # noqa: BLE001 -- not answering is an answer
        logger.debug("[PrimeResidency] health unknown: %s: %s", type(exc).__name__, exc)
        return False, False


async def cold_load_allowance_s() -> float:
    """Extra time the next text request needs because J-Prime answers with
    no text model resident; 0 when one is, or when J-Prime does not answer."""
    answering, loaded = await health()
    return cold_load_budget_s() if answering and not loaded else 0.0


async def ensure_text_model_resident() -> bool:
    """Load J-Prime's default text model now, if none is: an empty generate
    loads the default model and returns once it is resident (the engine's
    load is Ollama's). True when a text model is resident afterwards."""
    answering, loaded = await health()
    if not answering or loaded:
        return loaded
    import httpx

    from backend.core.prime_endpoint import prime_base_url

    try:
        async with httpx.AsyncClient(timeout=cold_load_budget_s()) as client:
            resp = await client.post(prime_base_url() + "/api/generate", json={})
    except Exception as exc:  # noqa: BLE001 -- the first request loads it instead
        logger.info("[PrimeResidency] text model preload failed: %s", exc)
        return False
    if resp.status_code != 200:
        logger.info("[PrimeResidency] text model preload refused: HTTP %s", resp.status_code)
        return False
    return (await health())[1]


__all__ = ["cold_load_allowance_s", "cold_load_budget_s", "ensure_text_model_resident", "health",
           "text_model_loaded"]
