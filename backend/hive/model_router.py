"""
Hive Model Router

Cognitive-state-aware model selection for the Autonomous Engineering Hive.
Maps each CognitiveState to a verified Doubleword model ID, with all
identifiers configurable via environment variables (zero hardcoding).
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from backend.hive.thread_models import CognitiveState


class HiveModelRouter:
    """Routes model selection based on the current cognitive state.

    Model IDs and parameters are read from environment variables at
    construction time, allowing runtime reconfiguration without code
    changes.

    Environment variables
    ---------------------
    JARVIS_HIVE_REM_MODEL : str
        Model used during REM (light reasoning) state.
    JARVIS_HIVE_FLOW_MODEL : str
        Model used during FLOW (deep reasoning) state.
    JARVIS_HIVE_EMBEDDING_MODEL : str
        Model used for embedding generation.
    """


    # Per-state generation parameters (max_tokens, temperature).
    # BASELINE intentionally zeroed — no model invocation needed.
    # Token caps env-tunable (2026-07-21): a FLOW turn streaming the full
    # 10k default on the 397B legitimately exceeds any realtime per-turn
    # bound — deadline-driven callers (the council) tune these down.
    _STATE_PARAMS: Dict[CognitiveState, Dict[str, Any]] = {
        CognitiveState.BASELINE: {"max_tokens": 0, "temperature": 0},
        CognitiveState.REM: {
            "max_tokens": int(os.environ.get(
                "JARVIS_HIVE_REM_MAX_TOKENS", "4000") or 4000),
            "temperature": 0.3},
        CognitiveState.FLOW: {
            "max_tokens": int(os.environ.get(
                "JARVIS_HIVE_FLOW_MAX_TOKENS", "10000") or 10000),
            "temperature": 0.2},
    }

    def __init__(self) -> None:
        # Each from its env override, else the policy's
        # doubleword_topology.callers (never a model named in code).
        from backend.core.ouroboros.governance.provider_topology import dw_model_for
        self._rem_model: str = dw_model_for("hive_rem", "JARVIS_HIVE_REM_MODEL")
        self._flow_model: str = dw_model_for("hive_flow", "JARVIS_HIVE_FLOW_MODEL")
        self._embedding_model: str = dw_model_for("hive_embedding", "JARVIS_HIVE_EMBEDDING_MODEL")

        # Runtime lookup — avoids if/elif chains per the symbiotic manifesto.
        self._model_map: Dict[CognitiveState, Optional[str]] = {
            CognitiveState.BASELINE: None,
            CognitiveState.REM: self._rem_model,
            CognitiveState.FLOW: self._flow_model,
        }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def embedding_model(self) -> str:
        """Return the configured embedding model ID."""
        return self._embedding_model

    def get_model(self, state: CognitiveState) -> Optional[str]:
        """Return the model ID for *state*, or ``None`` for BASELINE."""
        return self._model_map.get(state)

    def get_config(self, state: CognitiveState) -> Dict[str, Any]:
        """Return a full configuration dict for *state*.

        Keys: ``model``, ``max_tokens``, ``temperature``.
        """
        params = self._STATE_PARAMS.get(state, {})
        return {
            "model": self.get_model(state),
            "max_tokens": params.get("max_tokens", 0),
            "temperature": params.get("temperature", 0),
        }
