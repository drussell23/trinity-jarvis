"""GCP settings that no longer do anything, said once and never fatal.

JARVIS runs every startup mode on this machine: the cloud modes
(``cloud_first`` / ``cloud_only``) and the GCP availability probe that chose
between them are gone. A ``.env`` or shell written for them still sets their
variables, so a boot says which ones it is ignoring, once, as one warning,
and carries on. A startup-mode variable that still holds a cloud mode is
reported by name so the kernel can replace it with a local mode (it decides
which: the memory it measures, not this module).

Later GCP removals add their variables to :data:`RETIRED_ENV`.
"""
from __future__ import annotations

import logging
import os
from typing import Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

#: Variable -> what replaced it. Setting one changes nothing.
RETIRED_ENV: Dict[str, str] = {
    "JARVIS_CLOUD_THRESHOLD_GB": "no mode offloads to a cloud; JARVIS_CRITICAL_THRESHOLD_GB and "
                                 "JARVIS_OPTIMIZE_THRESHOLD_GB pick the local mode",
    "JARVIS_CLOUD_RECOVERY_CANDIDATE": "there is no cloud to recover to",
    "JARVIS_GCP_PROBE_TIMEOUT": "the GCP availability probe is gone",
    "JARVIS_GCP_PROBE_PRESSURE_TIMEOUT": "the GCP availability probe is gone",
    "JARVIS_GCP_PROBE_PRESSURE_CPU_THRESHOLD": "the GCP availability probe is gone",
    "JARVIS_GCP_PROBE_PRESSURE_MEMORY_THRESHOLD": "the GCP availability probe is gone",
    "JARVIS_GCP_PROBE_STRATEGY_TIMEOUT": "the GCP availability probe is gone",
    # GCP-2 (2026-12-20): invincible node, golden image, promotion, Hollow Client.
    "JARVIS_INVINCIBLE_NODE_ENABLED": "the invincible GCP node is gone; J-Prime runs where JARVIS_JPRIME_* points",
    "JARVIS_INVINCIBLE_QUICK_CHECK_TIMEOUT": "the invincible GCP node is gone; J-Prime runs where JARVIS_JPRIME_* points",
    "JARVIS_INVINCIBLE_BACKGROUND_TIMEOUT": "the invincible GCP node is gone; J-Prime runs where JARVIS_JPRIME_* points",
    "JARVIS_INVINCIBLE_HEALTH_POLL_INTERVAL": "the invincible GCP node is gone; J-Prime runs where JARVIS_JPRIME_* points",
    "JARVIS_SYNTHETIC_DEFERRAL_SECONDS": "the invincible GCP node is gone; J-Prime runs where JARVIS_JPRIME_* points",
    "JARVIS_GCP_PROMOTION_BACKOFF_INITIAL_S": "no GCP VM is promoted into the prime router any more",
    "JARVIS_GCP_PROMOTION_BACKOFF_MAX_S": "no GCP VM is promoted into the prime router any more",
    "JARVIS_GCP_PROMOTION_CONFIRM_BACKGROUND_WAIT_S": "no GCP VM is promoted into the prime router any more",
    "JARVIS_GCP_PROMOTION_CONFIRM_LATE_WAIT_S": "no GCP VM is promoted into the prime router any more",
    "JARVIS_GCP_PROMOTION_CONFIRM_QUICK_WAIT_S": "no GCP VM is promoted into the prime router any more",
    "JARVIS_GCP_PROMOTION_FAIL_LOG_SUPPRESS_S": "no GCP VM is promoted into the prime router any more",
    "JARVIS_GCP_PROMOTION_MAX_ATTEMPTS": "no GCP VM is promoted into the prime router any more",
    "JARVIS_GCP_PROMOTION_MAX_WAIT_S": "no GCP VM is promoted into the prime router any more",
    "JARVIS_GOLDEN_STALL_THRESHOLD": "the Trinity phase no longer waits for a golden-image VM",
    "JARVIS_GOLDEN_WAIT_BASE": "the Trinity phase no longer waits for a golden-image VM",
    "JARVIS_GOLDEN_WAIT_MAX": "the Trinity phase no longer waits for a golden-image VM",
    "JARVIS_GCP_PHASE0_STALL_THRESHOLD": "the Trinity phase no longer waits for a golden-image VM",
    "JARVIS_GCP_PHASE0_TIMEOUT": "the Trinity phase no longer waits for a golden-image VM",
    "JARVIS_GCP_STALL_COOLDOWN": "the Trinity phase no longer waits for a golden-image VM",
    "JARVIS_GCP_STALL_DETECT_ALWAYS": "the Trinity phase no longer waits for a golden-image VM",
    "JARVIS_GCP_STANDARD_FALLBACK_TIMEOUT": "the Trinity phase no longer waits for a golden-image VM",
    "JARVIS_GCP_TRY_STANDARD_ON_GOLDEN_FAIL": "the Trinity phase no longer waits for a golden-image VM",
    "JARVIS_HOLLOW_RAM_THRESHOLD_GB": "there is no Hollow Client; JARVIS_PRIME_ENABLED=false says local J-Prime is off",
    "HOLLOW_CLIENT_MODE": "there is no Hollow Client; JARVIS_PRIME_ENABLED=false says local J-Prime is off",
    "HOLLOW_CLIENT_GCP_BUFFER": "there is no Hollow Client; JARVIS_PRIME_ENABLED=false says local J-Prime is off",
    "USE_GCP_INFERENCE": "there is no Hollow Client; JARVIS_PRIME_ENABLED=false says local J-Prime is off",
    "JARVIS_CLOUD_ONLY": "local J-Prime pre-warm follows JARVIS_EARLY_PRIME_PREWARM and the memory preflight",
    "JARVIS_SKIP_LOCAL_PREWARM": "local J-Prime pre-warm follows JARVIS_EARLY_PRIME_PREWARM and the memory preflight",
}

#: Startup modes that planned to run work in a cloud.
RETIRED_MODES = frozenset({"cloud_first", "cloud_only"})

#: The variables that carry a startup mode.
MODE_ENV: Tuple[str, ...] = (
    "JARVIS_STARTUP_MEMORY_MODE",
    "JARVIS_STARTUP_DESIRED_MODE",
    "JARVIS_STARTUP_EFFECTIVE_MODE",
)

_said = False


def retired_in(env: Mapping[str, str]) -> Tuple[List[str], List[str]]:
    """(retired variables that are set, mode variables holding a cloud mode)."""
    settings = sorted(name for name in RETIRED_ENV if (env.get(name) or "").strip())
    modes = [name for name in MODE_ENV
             if (env.get(name) or "").strip().lower() in RETIRED_MODES]
    return settings, modes


def say_once(env: Optional[Mapping[str, str]] = None) -> List[str]:
    """Warn once per process about retired settings in *env* (the process
    environment by default). Returns the mode variables that hold a cloud
    mode, every call, so the caller can replace them. NEVER raises."""
    global _said
    try:
        source = os.environ if env is None else env
        settings, modes = retired_in(source)
        if (settings or modes) and not _said:
            _said = True
            parts = [f"{name} ({RETIRED_ENV[name]})" for name in settings]
            parts += [f"{name}={source.get(name)} (no cloud modes: a local mode is used)"
                      for name in modes]
            logger.warning("[RetiredSettings] Ignoring GCP settings that no longer do anything: %s",
                           "; ".join(parts))
        return modes
    except Exception:  # noqa: BLE001 -- a notice must never stop a boot
        return []
