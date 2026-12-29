"""Tests for 'roadmap' source support in the governance pipeline.

Covers:
- intent_envelope._VALID_SOURCES includes "roadmap"
- unified_intake_router._PRIORITY_MAP includes "roadmap" at priority 4
"""
from __future__ import annotations

from backend.core.ouroboros.governance.intake.intent_envelope import _VALID_SOURCES
from backend.core.ouroboros.governance.intake.unified_intake_router import _PRIORITY_MAP


# ---------------------------------------------------------------------------
# test_roadmap_is_valid_source
# ---------------------------------------------------------------------------


def test_roadmap_is_valid_source() -> None:
    """'roadmap' must be present in the canonical valid-sources frozenset."""
    assert "roadmap" in _VALID_SOURCES, (
        f"'roadmap' not found in _VALID_SOURCES; current set: {sorted(_VALID_SOURCES)}"
    )


# ---------------------------------------------------------------------------
# test_roadmap_priority_in_map
# ---------------------------------------------------------------------------


def test_roadmap_priority_in_map() -> None:
    """'roadmap' must appear in _PRIORITY_MAP at priority 4 (same as exploration)."""
    assert "roadmap" in _PRIORITY_MAP, (
        f"'roadmap' not found in _PRIORITY_MAP; current map: {_PRIORITY_MAP}"
    )
    assert _PRIORITY_MAP["roadmap"] == 4, (
        f"'roadmap' priority should be 4 (same as exploration), "
        f"got {_PRIORITY_MAP['roadmap']}"
    )
    assert _PRIORITY_MAP["exploration"] == _PRIORITY_MAP["roadmap"], (
        "roadmap and exploration must share the same priority tier for tie-breaking by submitted_at"
    )
