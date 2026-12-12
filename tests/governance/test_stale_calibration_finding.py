"""The hearing sense reports a bias weight in force on a list it was never measured with -- once, until it is measured."""
from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest

from backend.core.ouroboros.governance.intake.sensors import mishearing_sensor as ms
from backend.voice import asr_bias_calibration as cal

P = "UID-SECRET-1|bluetooth|24000"


@pytest.fixture
def ledgers(tmp_path, monkeypatch):
    monkeypatch.setattr(cal, "ledger_path", lambda: tmp_path / cal.LEDGER)
    monkeypatch.setattr(cal, "drift_path", lambda: tmp_path / cal.DRIFT_LEDGER)
    return tmp_path


def drift(folder, *, profile: str = P, state: str = "active_command_apps", at: str = "2026-12-01T10:00:00Z",
          session: str = "s1", **more: Any) -> None:
    record = {"schema": cal.DRIFT_SCHEMA, "at": at, "session": session, "profile": profile, "state": state,
              "weight": 0.5, "live_size": 256, "calibrated_size": 7, **more}
    with open(folder / cal.DRIFT_LEDGER, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def calibrated(folder, *, at: str, states: List[str], profile: str = P) -> None:
    cal.append({"profile": profile, "at": at, "weight_per_token": 1.0,
                "lists": {s: {"phrases": ["jarvis"], "weight_per_token": 1.0} for s in states}}, folder / cal.LEDGER)


def test_one_finding_per_microphone_and_state_however_often_it_was_noted(ledgers):
    drift(ledgers, session="s1")
    drift(ledgers, session="s2", at="2026-12-01T11:00:00Z")
    drift(ledgers, state="wake_only_idle")
    drift(ledgers, profile="OTHER|built_in|48000")
    found = ms.stale_calibrations()
    assert len(found) == 3
    active = next(c for c in found if c.key[2] == "active_command_apps" and "bluetooth" in c.key[1])
    assert active.key[0] == ms.STALE_CALIBRATION and active.recurrence == 2 and active.sessions == {"s1", "s2"}
    assert active.rank > 0 and len(active.fingerprint) == 12


def test_the_finding_says_what_to_do_and_never_names_the_microphone(ledgers):
    drift(ledgers)
    [cluster] = ms.stale_calibrations()
    said = ms.HearingSense().describe(cluster)
    assert "256 phrases" in said and "measured 7" in said and "safe weight 0.5" in said
    assert "wake_calibration bench --record" in said and "active_command_apps" in said
    assert "UID-SECRET-1" not in said and "UID-SECRET-1" not in json.dumps(list(cluster.key))
    assert "bluetooth:" in said                                        # its transport and a hash, as every finding


def test_it_is_gone_once_that_state_is_measured_for_that_microphone_since(ledgers):
    drift(ledgers, at="2026-12-01T10:00:00Z")
    calibrated(ledgers, at="2026-12-01T09:00:00Z", states=["active_command_apps"])       # measured BEFORE: still stale
    assert len(ms.stale_calibrations()) == 1
    calibrated(ledgers, at="2026-12-01T12:00:00Z", states=["wake_only_idle"])            # another state
    assert len(ms.stale_calibrations()) == 1
    calibrated(ledgers, at="2026-12-01T12:00:00Z", states=["active_command_apps"], profile="OTHER|x|1")
    assert len(ms.stale_calibrations()) == 1
    calibrated(ledgers, at="2026-12-01T12:00:00Z", states=["active_command_apps"])
    assert ms.stale_calibrations() == []
    drift(ledgers, at="2026-12-01T13:00:00Z")                                            # drifted again since
    assert len(ms.stale_calibrations()) == 1


def test_the_sense_carries_it_beside_the_mishearings_and_proposes_no_code_for_it(ledgers, monkeypatch):
    drift(ledgers)
    sense = ms.HearingSense()
    monkeypatch.setattr(ms, "clusters", lambda records, found: ["a mishearing"])
    both = sense.clusters([], {})
    assert both[0] == "a mishearing" and both[1].key[0] == ms.STALE_CALIBRATION
    assert sense.proposal(both[1], {}) is None
    assert cal.drift_path() in sense.watch() and len(sense.watch()) == 2


def test_a_ledger_that_cannot_be_read_reports_nothing(ledgers, monkeypatch):
    def boom():
        raise OSError("gone")
    monkeypatch.setattr(cal, "drift_records", boom)
    assert ms.stale_calibrations() == []


def test_a_mishearing_is_still_described_as_before():
    cluster = ms.Cluster(("substitution", "heard", False, "built_in:abc", "20-30"))
    cluster.recurrence, cluster.sessions = 3, {"a", "b"}
    assert ms.HearingSense().describe(cluster).startswith("hearing: a substitution mishearing")
