"""Claude API fallback for Ouroboros cognitive layer.

Used when Doubleword 397B is unavailable (no API key, timeout, API error).
Same prompt structure, async call via the ``anthropic`` SDK.

Design principles
-----------------
- Zero hardcoding: model, max_tokens, and system message are parameterised.
- Graceful degradation: returns ``None`` on any failure so callers can
  fall back further or proceed with Tier 0 only.
- Async-native: uses ``anthropic.AsyncAnthropic`` for non-blocking calls.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

# System message priming the model for JSON-structured code analysis.
_SYSTEM_MESSAGE: str = (
    "You are a code analysis assistant for the Trinity AI ecosystem. "
    "Return valid JSON matching the requested schema. No markdown wrapping."
)

#: For a caller that asked for words (no ``response_format``): its own prompt
#: says what to write. Told to return JSON, the model wrapped a greeting in
#: ``{"answer": ...`` and the cockpit showed the code (2026-12-31).
_PLAIN_MESSAGE: str = "Answer in the form the message asks for."


def system_message(response_format: Optional[dict]) -> str:
    """What the model is told about its answer's form: JSON only when the
    caller asked for JSON."""
    return _SYSTEM_MESSAGE if response_format else _PLAIN_MESSAGE


async def claude_inference(
    prompt: str,
    caller_id: str = "ouroboros_fallback",
    response_format: Optional[dict] = None,
    max_tokens: int = 8000,
    model: Optional[str] = None,
) -> Optional[str]:
    """Call Claude API as fallback inference.

    Parameters
    ----------
    prompt:
        The full prompt text to send as the user message.
    caller_id:
        Logical identifier of the calling subsystem (for logging).
    response_format:
        What the caller wants back: anything here means JSON, None means
        words (:func:`system_message`).
    max_tokens:
        Maximum number of tokens in the response.
    model:
        Anthropic model identifier; by default the engine's own
        (``metered_claude.default_model()``, from the policy file), which
        the policy's tiers then apply to. Its job is ``ouroboros:<caller_id>``.

    Returns
    -------
    Optional[str]
        The response text, or ``None`` if the call failed for any reason.
    """
    from backend.core.ouroboros.governance.paid_lanes import allowed_verdict
    _verdict = allowed_verdict("claude")
    if not _verdict.allowed:
        # Its callers treat None as "no answer" and move on — the documented
        # contract — so a refused lane costs a log line, not a failed call.
        logger.debug("[claude_fallback] %s: paid lane refused — %s",
                     caller_id, _verdict.reason)
        return None
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")

    try:
        # Slice 2B-ii — route through Aegis Provider Bridge (transport
        # swap + per-call lease when JARVIS_AEGIS_ENABLED; byte-identical
        # legacy AsyncAnthropic when disabled).
        from backend.core.ouroboros.governance.aegis_provider_bridge import (
            acquire_call_lease as _aegis_acquire_call_lease,
            make_async_anthropic_client as _aegis_make_anthropic,
            merge_lease_header as _aegis_merge_lease,
        )

        client = _aegis_make_anthropic(api_key=api_key)

        messages = [{"role": "user", "content": prompt}]

        # Per-call Aegis lease (synthetic op_id — this entry point
        # predates the OperationContext threading).
        _aegis_lease = await _aegis_acquire_call_lease(
            op_id=f"claude-fallback:{caller_id}",
            route="standard",
            estimated_cost_usd=0.01,
        )
        from backend.core.ouroboros.governance.metered_claude import default_model, purpose
        # The caller names the job (ouroboros:<caller_id>); the policy says how
        # that job is asked (claude_lane.jobs -- self_critique is the review tier).
        with purpose(caller_id):
            response = await client.messages.create(
                model=model or default_model(),
                max_tokens=max_tokens,
                system=system_message(response_format),
                messages=messages,
                extra_headers=_aegis_merge_lease(None, _aegis_lease),
            )

        # Extract text content from response blocks.
        text = ""
        for block in response.content:
            if hasattr(block, "text"):
                text += block.text

        if not text:
            logger.warning(
                "[claude_fallback] Empty response from Claude (caller=%s)", caller_id
            )
            return None

        logger.info(
            "[claude_fallback] Claude response received (%d chars, caller=%s)",
            len(text),
            caller_id,
        )
        return text

    except Exception as exc:
        logger.warning("[claude_fallback] Claude API call failed: %s", exc)
        return None
