"""One owner for the O+V lifecycle, and both claimants agree who it is.

The bug: `ov` and `unified_supervisor` both booted GovernedLoopService. On
2026-08-15 the supervisor's copy hydrated the operator's dial, exceeded a
fixed 30s budget by 1.8s, and was abandoned by `wait_for` while
`asyncio.shield` kept it running — leaving an orphaned governed loop inside
a process holding `_governed_loop = None`, reporting `GLS failed:` with an
empty reason because `TimeoutError` stringifies to "".

Neither owner was wrong; having two was.
"""
from __future__ import annotations

import logging

from backend.core.ouroboros.governance import lifecycle_ownership as lo


class TestTheDeclaredOwner:
    def test_ov_owns_it_by_default(self, monkeypatch):
        """The process an operator starts when they want O+V is the one
        whose whole reason to exist is this loop."""
        monkeypatch.delenv(lo.ENV_VAR, raising=False)
        assert lo.governance_owner() == lo.OWNER_OV
        assert lo.ov_owns_governance() is True
        assert lo.supervisor_owns_governance() is False

    def test_the_supervisor_can_be_given_it_back(self, monkeypatch):
        """An inversion an operator can perform without editing code — the
        fallback still exists, it just no longer runs unasked."""
        monkeypatch.setenv(lo.ENV_VAR, lo.OWNER_SUPERVISOR)
        assert lo.supervisor_owns_governance() is True
        assert lo.ov_owns_governance() is False

    def test_exactly_one_owner_can_hold_it(self, monkeypatch):
        """The property the whole module exists for. Not two, ever."""
        for owner in lo.VALID_OWNERS:
            monkeypatch.setenv(lo.ENV_VAR, owner)
            holders = [c for c in lo.VALID_OWNERS if lo.owns_governance(c)]
            assert holders == [owner], holders

    def test_an_unknown_owner_resolves_to_the_default(self, monkeypatch):
        """Read on a startup path: a typo in one env var must not be able to
        take the organism down."""
        monkeypatch.setenv(lo.ENV_VAR, "hud")
        assert lo.governance_owner() == lo.DEFAULT_OWNER

    def test_whitespace_and_case_are_not_a_different_owner(self, monkeypatch):
        monkeypatch.setenv(lo.ENV_VAR, "  SUPERVISOR  ")
        assert lo.supervisor_owns_governance() is True

    def test_an_empty_value_is_not_an_owner(self, monkeypatch):
        monkeypatch.setenv(lo.ENV_VAR, "   ")
        assert lo.governance_owner() == lo.DEFAULT_OWNER

    def test_it_never_raises_when_the_environment_is_unreadable(
            self, monkeypatch):
        class _Hostile(dict):
            def get(self, *_a, **_k):
                raise RuntimeError("environ exploded")

        monkeypatch.setattr(lo.os, "environ", _Hostile())
        assert lo.governance_owner() == lo.DEFAULT_OWNER

    def test_the_bypass_note_names_the_owner_and_the_way_back(
            self, monkeypatch):
        """A supervisor log that never mentions governance again must say
        where it went, not leave the operator to conclude it broke."""
        monkeypatch.delenv(lo.ENV_VAR, raising=False)
        note = lo.bypass_note(lo.OWNER_SUPERVISOR)
        assert lo.OWNER_OV in note
        assert lo.ENV_VAR in note and lo.OWNER_SUPERVISOR in note


class TestWhereTheEngineIsSaid:
    """The kernel carries no engine since 2026-12-29
    (tests/core/test_no_engine_outside_ov.py); its boot says where it is."""

    @staticmethod
    def _said(monkeypatch, caplog, owner):
        monkeypatch.setenv(lo.ENV_VAR, owner)
        with caplog.at_level(logging.INFO, logger="t"):
            lo.report_engine_home(logging.getLogger("t"))
        (record,) = caplog.records
        return record

    def test_ov_owning_it_is_no_warning(self, monkeypatch, caplog):
        record = self._said(monkeypatch, caplog, lo.OWNER_OV)
        assert record.levelno == logging.INFO
        assert lo.OWNER_OV in record.getMessage()

    def test_giving_it_to_the_supervisor_is_a_warning(self, monkeypatch, caplog):
        record = self._said(monkeypatch, caplog, lo.OWNER_SUPERVISOR)
        assert record.levelno == logging.WARNING
        assert "start `ov`" in record.getMessage()
