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
    """The roadmap is the operator's signed intent: nothing O+V thinks of by itself goes before it."""
    assert _PRIORITY_MAP["roadmap"] == _PRIORITY_MAP["voice_human"] == 0
    asked_by_a_person = {"roadmap", "voice_human"}
    assert all(rank > 0 for source, rank in _PRIORITY_MAP.items() if source not in asked_by_a_person)
