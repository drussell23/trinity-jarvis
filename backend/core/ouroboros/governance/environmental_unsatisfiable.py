"""environmental_unsatisfiable - Policy-driven OS/TCC/hardware/credential boundary detector.

WHY THIS EXISTS
---------------
When sandbox validation fails because macOS TCC denied Screen Recording or
Accessibility, a physical CoreAudio device is disconnected, XNU Seatbelt blocked
an operation by policy, or an external provider API key is missing, **no edit to
repository Python code can legitimately satisfy the constraint**.

Allowing L2 iterative repair to loop on environmental boundaries causes two
severe pathologies:
1. Wasted frontier provider spend across futile repair iterations and soft-stop
   re-dispatches;
2. Reward-hacking pressure (mutating or mocking out production safety checks to
   force green tests).

This module compiles the hot-reloadable ``environmental_unsatisfiable`` taxonomy
from ``brain_selection_policy.yaml`` and returns a deterministic
:class:`UnsatisfiableMatch` so ``FailureClassifier``, ``RepairEngine``, and
``GovernedOrchestrator`` terminate immediately with the first-class
``ENVIRONMENTAL_UNSATISFIABLE`` verdict.
"""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Pattern, Sequence, Tuple

logger = logging.getLogger("Ouroboros.EnvironmentalUnsatisfiable")

ENVIRONMENTAL_UNSATISFIABLE = "ENVIRONMENTAL_UNSATISFIABLE"
STOP_REASON_PREFIX = "environmental_unsatisfiable"

_REGEX_FLAGS: Dict[str, int] = {
    "ignorecase": re.IGNORECASE,
    "multiline": re.MULTILINE,
    "dotall": re.DOTALL,
}

# Conservative built-in fallback used ONLY when the policy section is absent or
# unreadable in isolated unit tests; live runtime reads brain_selection_policy.yaml.
_FALLBACK_SPECS: Dict[str, Tuple[int, Tuple[str, ...]]] = {
    "macos_tcc_denied": (
        re.IGNORECASE,
        (
            r"kTCCService(?:ScreenCapture|Accessibility|Microphone|ListenEvent|PostEvent)",
            r"Screen recording permission (?:denied|not granted|required)",
            r"Accessibility permission (?:denied|not granted|required)",
            r"AXIsProcessTrusted\(\) returned [Ff]alse",
            r"CGPreflightScreenCaptureAccess\(\) returned [Ff]alse",
        ),
    ),
    "sandbox_policy_denied": (
        re.IGNORECASE,
        (
            r"sandbox-exec:.*deny",
            r"Operation not permitted.*sandbox",
        ),
    ),
    "missing_hardware_device": (
        re.IGNORECASE,
        (
            r"kAudioHardware(?:BadDeviceError|BadStreamError|NotRunningError)",
            r"No (?:audio )?input device (?:available|found)",
            r"virtual display (?:is )?not attached",
        ),
    ),
    "missing_credentials": (
        re.IGNORECASE,
        (
            r"API key (?:is )?not configured",
            r"No credentials found for provider",
        ),
    ),
}

_LOCK = threading.Lock()
_COMPILED_CACHE: Dict[str, Any] = {}
_SAID: set = set()


@dataclass(frozen=True)
class UnsatisfiableMatch:
    """Structured environmental boundary match."""

    subtype: str
    excerpt: str

    @property
    def stop_reason(self) -> str:
        return f"{STOP_REASON_PREFIX}:{self.subtype}"


def _compile_specs(
    raw_patterns: Mapping[str, Any],
) -> List[Tuple[str, Tuple[Pattern[str], ...]]]:
    compiled_groups: List[Tuple[str, Tuple[Pattern[str], ...]]] = []
    for raw_subtype, raw_spec in raw_patterns.items():
        subtype = str(raw_subtype or "").strip().lower()
        if not subtype or not isinstance(raw_spec, Mapping):
            continue
        mask = 0
        for flag_name in raw_spec.get("flags") or ():
            key = str(flag_name or "").strip().lower()
            if key in _REGEX_FLAGS:
                mask |= _REGEX_FLAGS[key]
        regex_list = raw_spec.get("regexes") or ()
        if not isinstance(regex_list, Sequence) or isinstance(regex_list, (str, bytes)):
            continue
        patterns: List[Pattern[str]] = []
        for expr in regex_list:
            if isinstance(expr, str) and expr.strip():
                patterns.append(re.compile(expr, mask))
        if patterns:
            compiled_groups.append((subtype, tuple(patterns)))
    return compiled_groups


def _active_groups() -> Tuple[bool, List[Tuple[str, Tuple[Pattern[str], ...]]]]:
    try:
        from backend.core import policy_file
        sec = policy_file.section("environmental_unsatisfiable")
        if sec:
            enabled = bool(sec.get("enabled", True))
            if not enabled:
                return False, []
            sig = repr(sorted(sec.items()))
            with _LOCK:
                if _COMPILED_CACHE.get("sig") == sig:
                    return True, list(_COMPILED_CACHE["groups"])
            raw_patterns = sec.get("patterns")
            if isinstance(raw_patterns, Mapping) and raw_patterns:
                groups = _compile_specs(raw_patterns)
                with _LOCK:
                    _COMPILED_CACHE["sig"] = sig
                    _COMPILED_CACHE["groups"] = groups
                _SAID.discard("policy")
                return True, groups
    except Exception as exc:  # noqa: BLE001
        if "policy" not in _SAID:
            _SAID.add("policy")
            logger.warning("[EnvironmentalUnsatisfiable] policy fallback (%s)", exc)

    with _LOCK:
        if "fallback" not in _COMPILED_CACHE:
            _COMPILED_CACHE["fallback"] = [
                (sub, tuple(re.compile(rx, mask) for rx in rxs))
                for sub, (mask, rxs) in _FALLBACK_SPECS.items()
            ]
        return True, list(_COMPILED_CACHE["fallback"])


def detect_unsatisfiable(text: str) -> Optional[UnsatisfiableMatch]:
    """Return :class:`UnsatisfiableMatch` if *text* hits an unsatisfiable OS/env wall."""
    if not text or not isinstance(text, str):
        return None
    enabled, groups = _active_groups()
    if not enabled:
        return None
    for subtype, patterns in groups:
        for rx in patterns:
            m = rx.search(text)
            if m:
                excerpt = text[max(0, m.start() - 24): min(len(text), m.end() + 64)].strip()
                excerpt = " ".join(excerpt.split())[:160]
                return UnsatisfiableMatch(subtype=subtype, excerpt=excerpt)
    return None


def reset_for_tests() -> None:
    with _LOCK:
        _COMPILED_CACHE.clear()
    _SAID.clear()


__all__ = [
    "ENVIRONMENTAL_UNSATISFIABLE",
    "STOP_REASON_PREFIX",
    "UnsatisfiableMatch",
    "detect_unsatisfiable",
    "reset_for_tests",
]
