"""untrusted_thinking_guard - Mythos deliberative-thinking floor for untrusted tool/external prompts.

WHY THIS EXISTS
---------------
When untrusted external text enters a model's context -- live ``tool_result``
blocks from tool executions, ``role="tool"`` observations, or external content
envelopes (web pages, repositories, OCR, third-party messages) -- running with
thinking disabled (``thinking.type in ("disabled", "between_tools")`` or
``budget_tokens <= 0`` or ``reasoning_effort == "none"``) removes the model's
deliberative scratchpad before its next ``tool_use`` emission, exposing tool
dispatch to indirect prompt injection.

Purely conversational turns with no ``tool_result`` blocks and no untrusted
envelopes keep their fast low-latency thinking configuration untouched.

Configured dynamically via ``untrusted_input_thinking`` in
``brain_selection_policy.yaml``; hot-reloads automatically on policy edits.
Pure + fail-closed toward enabling thinking on untrusted inputs; NEVER raises.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Iterable, List, Mapping, Sequence, Tuple

logger = logging.getLogger(__name__)

_DEFAULT_MARKERS: Tuple[str, ...] = (
    "<untrusted",
    "[untrusted",
    "untrusted_source",
    "untrusted_content",
    "external_tool_output",
)

_LOCK = threading.Lock()
_CACHE: dict = {}


@dataclass(frozen=True)
class GuardPolicy:
    enabled: bool = True
    min_budget_tokens: int = 1024
    min_max_tokens_with_thinking: int = 2048
    dw_min_effort: str = "low"
    markers: Tuple[str, ...] = _DEFAULT_MARKERS


@dataclass(frozen=True)
class UntrustedInputVerdict:
    """Structural inspection result for a model request."""

    has_untrusted_input: bool
    has_zero_thinking_tool_prompt: bool
    reason: str
    policy: GuardPolicy

    @property
    def must_enforce_thinking(self) -> bool:
        return self.policy.enabled and (
            self.has_untrusted_input or self.has_zero_thinking_tool_prompt
        )


def policy() -> GuardPolicy:
    """Read and validate ``untrusted_input_thinking`` from ``brain_selection_policy.yaml``."""
    try:
        from backend.core import policy_file
        raw = policy_file.section("untrusted_input_thinking")
        if not raw:
            return GuardPolicy()
        sig = repr(sorted(raw.items()))
        with _LOCK:
            if _CACHE.get("sig") == sig:
                return _CACHE["policy"]
        markers = tuple(
            str(m).strip().lower()
            for m in (raw.get("markers") or _DEFAULT_MARKERS)
            if str(m).strip()
        ) or _DEFAULT_MARKERS
        min_budget = max(256, int(raw.get("min_budget_tokens", 1024)))
        min_max = max(min_budget + 256, int(raw.get("min_max_tokens_with_thinking", 2048)))
        dw_floor = str(raw.get("dw_min_effort") or "low").strip().lower()
        if dw_floor not in ("low", "medium", "high"):
            dw_floor = "low"
        cfg = GuardPolicy(
            enabled=bool(raw.get("enabled", True)),
            min_budget_tokens=min_budget,
            min_max_tokens_with_thinking=min_max,
            dw_min_effort=dw_floor,
            markers=markers,
        )
        with _LOCK:
            _CACHE["sig"] = sig
            _CACHE["policy"] = cfg
        return cfg
    except Exception:  # noqa: BLE001
        return GuardPolicy()


def _iter_strings_and_blocks(content: Any) -> Iterable[Tuple[str, str]]:
    """Yield ``(block_type, lowercased_text)`` pairs from message/system content."""
    if isinstance(content, str):
        yield ("text", content.lower())
        return
    if isinstance(content, Mapping):
        btype = str(content.get("type") or "").strip().lower()
        yield (btype, "")
        for field_name in ("text", "content"):
            sub = content.get(field_name)
            if sub is not None:
                yield from _iter_strings_and_blocks(sub)
        return
    if isinstance(content, Sequence) and not isinstance(content, (bytes, bytearray)):
        for item in content:
            yield from _iter_strings_and_blocks(item)


def inspect_request(request: Mapping[str, Any]) -> UntrustedInputVerdict:
    """Inspect an Anthropic or OpenAI/DW request mapping for untrusted tool/external inputs."""
    cfg = policy()
    if not isinstance(request, Mapping) or not cfg.enabled:
        return UntrustedInputVerdict(False, False, "", cfg)

    reasons: List[str] = []
    messages = request.get("messages")
    if isinstance(messages, Sequence) and not isinstance(messages, (str, bytes)):
        for msg in messages:
            if not isinstance(msg, Mapping):
                continue
            role = str(msg.get("role") or "").strip().lower()
            if role == "tool":
                reasons.append("tool_role_observation")
                break
            if bool(msg.get("untrusted")):
                reasons.append("message_flagged_untrusted")
                break
            for btype, text_low in _iter_strings_and_blocks(msg.get("content")):
                if btype == "tool_result":
                    reasons.append("tool_result_block")
                    break
                if text_low and any(marker in text_low for marker in cfg.markers):
                    reasons.append("untrusted_boundary_marker")
                    break
            if reasons:
                break

    if not reasons and request.get("system") is not None:
        for _btype, text_low in _iter_strings_and_blocks(request.get("system")):
            if text_low and any(marker in text_low for marker in cfg.markers):
                reasons.append("system_untrusted_boundary_marker")
                break

    # Explicit ban on thinking.budget_tokens <= 0 on tool-bearing prompts
    has_zero_budget_tool = False
    thinking = request.get("thinking")
    has_tools = bool(request.get("tools"))
    if isinstance(thinking, Mapping):
        raw_budget = thinking.get("budget_tokens")
        if raw_budget is not None:
            try:
                if int(raw_budget) <= 0 and (has_tools or bool(reasons)):
                    has_zero_budget_tool = True
                    if not reasons:
                        reasons.append("zero_thinking_budget_with_tools")
            except (TypeError, ValueError):
                pass

    return UntrustedInputVerdict(
        has_untrusted_input=bool(reasons) and reasons != ["zero_thinking_budget_with_tools"],
        has_zero_thinking_tool_prompt=has_zero_budget_tool,
        reason=reasons[0] if reasons else "",
        policy=cfg,
    )


def reset_for_tests() -> None:
    with _LOCK:
        _CACHE.clear()


__all__ = [
    "GuardPolicy",
    "UntrustedInputVerdict",
    "inspect_request",
    "policy",
    "reset_for_tests",
]
