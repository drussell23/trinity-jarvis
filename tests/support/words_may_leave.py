"""The scripted apps of a hands test are known apps: their windows' words may go to the brain.

``from tests.support.words_may_leave import words_may_leave`` puts it on every test of a file. The
rule itself is tested in ``tests/core/test_hands_words.py``.
"""
import pytest

from backend.core import hands_words
from backend.core.egress_verdict import CLEAN


@pytest.fixture(autouse=True)
def words_may_leave(monkeypatch):
    async def verdict(_app, _pid):
        return CLEAN
    monkeypatch.setattr(hands_words, "verdict", verdict)


__all__ = ["words_may_leave"]
