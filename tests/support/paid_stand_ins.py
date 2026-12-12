"""Stand-in models priced for a test, and a ledger of the test's own.

The paid-call seam refuses a model that the one price table does not price
(``voice_brain_lane.paid_call``), as it must. Tests that drive the voice
lane with stand-in models (``test/fast``) therefore price them here -- for
that test only, at one hundred-millionth of a dollar per token -- and keep
their spending in their own ledger file, never the session's or the
operator's.
"""
from __future__ import annotations

from pathlib import Path

from backend.core import paid_prices as pp
from backend.core import spend_ledger as sl

PER_TOKEN = 1e-8


def price_stand_ins(monkeypatch, tmp_path: Path, provider: str, *models: str) -> None:
    table = dict(pp._load())
    rates = pp.Rates(PER_TOKEN, PER_TOKEN, PER_TOKEN)
    for model in models:
        table[(provider, model)] = pp.Price(provider, model, "test-stand-in",
                                            ((None, {pp.REALTIME: rates, pp.ASYNC: rates, pp.BATCH: rates}),),
                                            {"5m": 1.25, "1h": 2.0})
    monkeypatch.setattr(pp, "_load", lambda: table)
    ledger = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: ledger)


def no_paid_lane(monkeypatch) -> None:
    """No paid lane for this test: the voice lane's own decision says off.
    For tests that drive the voice loop with a stand-in processor, whose
    replies are never a brain's -- but whose turns may still reach a brain on
    the way (the first turn's warm-up reads DoubleWord's catalog; an unsure
    turn is read in context by the fast brain, ``contextual_arbiter``).
    Whether that reached the network before the test ended was timing
    (``tests/network_guard.py``)."""
    from backend.core import voice_brain_lane as lane
    monkeypatch.setattr(lane, "lane_decision", lambda: lane.LaneDecision(False, "test: no paid lane"))
