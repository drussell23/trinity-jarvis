"""Which brain answers the assistant's looks, for a test (``backend.vision.vision_brain``).

The shipped policy names one (``vision_brain.serves_from``); a test of one path says which it
tests, so it does not change meaning when the operator's choice does. ``vision_on_the_mind``:
J-Prime answers. ``vision_on_the_apis``: the APIs, with the shipped roles.
"""
from __future__ import annotations

import pytest


def _pinned(monkeypatch, word: str) -> None:
    from backend.core import policy_file
    from backend.vision import vision_brain

    real = policy_file.section
    shipped = dict(real(vision_brain.SECTION) or {})
    monkeypatch.setattr(vision_brain, "_section", lambda: {**shipped, "serves_from": word})
    vision_brain.reset_for_tests()


@pytest.fixture
def vision_on_the_mind(monkeypatch):
    _pinned(monkeypatch, "mind")
    yield


@pytest.fixture
def vision_on_the_apis(monkeypatch):
    _pinned(monkeypatch, "apis")
    yield
