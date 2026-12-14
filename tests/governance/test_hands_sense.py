"""The hands' sense: what recurs in the hands' ledger, across runs, as structure only.

Senses -> O+V, the hands (``intake/sensors/hands_sense.py``). The records
are the ledger's own (``backend.core.hands_ledger.entry_of``), written to a
ledger in the test's own state folder; no app is touched.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import hands_ledger as hl
from backend.core import policy_file
from backend.core.ouroboros.governance import sense_baseline as sb
from backend.core.ouroboros.governance import sense_registry as reg
from backend.core.ouroboros.governance.intake.sensors import hands_sense as hs
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss
from backend.ghost_hands import running_apps

ROOT = Path(__file__).resolve().parents[2]
HERE = "backend/core/app_hands.py in _carry_out"
HANDS = {"enabled": True, "poll_interval_s": 60, "min_sessions": 2, "min_recurrence": 3, "max_proposals": 2,
         "slow_factor": 3.0, "slow_excess_s": 1.0, "baseline_min_samples": 4,
         "weights": {"failed": 1.0, "unverified": 1.0, "undone": 0.5, "menu_trapped": 2.0}}


@pytest.fixture(autouse=True)
def _policy(monkeypatch):
    held = {"hands_sense": json.loads(json.dumps(HANDS)), "senses": {"mode": "propose"}}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(held[n]))
                        if n in held else real(n, *a, **k))
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: "com.apple.notes")
    hl.reset_for_tests()
    yield held
    hl.reset_for_tests()


def op(session: str = "aa", **over: Any) -> Dict[str, Any]:
    """One record as the ledger writes it, in the run *session*."""
    step = {"action": "press", "outcome": "failed", "role": "AXButton", "pid": 501, "ghost": False,
            "settle_ms": 40.0, "judged_in": HERE, "at": time.time(), **over}
    return {**hl.entry_of(**step), "session": session}


def across(n: int, sessions=("aa", "bb"), **over: Any) -> List[Dict[str, Any]]:
    return [op(sessions[i % len(sessions)], **over) for i in range(n)]


# ------------------------------------------------------------------ the policy
def test_the_shipped_policy_holds_and_weighs_only_real_defects():
    found = hs.policy()
    assert found is not None and found["enabled"] is True and set(found["weights"]) <= set(hs.defects())
    assert "done" not in hs.defects() and hs.MENU_TRAPPED in hs.defects() and "refused" in hs.defects()


def test_the_shipped_policy_file_declares_the_sense_its_ledger_and_its_goal_kind(_policy):
    _policy.clear()                                              # the policy file itself
    shipped = hs.policy()
    assert shipped is not None and shipped["weights"].get("refused", 0.0) == 0.0       # the hands' own rule working
    assert hl.bounds() is not None
    entry = reg.entry("hands")
    assert entry.source == hs.SOURCE == "hands_sense" and entry.section == hs.SECTION and reg.problems() == []
    assert reg.intake_refuses().get("hands") is None
    from backend.core.ouroboros.governance import protected_zones as pz
    assert pz.goal_rules("hands_sense") == {"kind": "runtime_defect", "requires_production_change": True}


@pytest.mark.parametrize("change", [{"enabled": "yes"}, {"poll_interval_s": 0}, {"min_sessions": 0},
                                    {"min_recurrence": 0}, {"max_proposals": 0}, {"slow_factor": 1.0},
                                    {"slow_excess_s": -1}, {"baseline_min_samples": 1}, {"weights": {}},
                                    {"weights": ["failed"]}, {"weights": {"done": 1.0}},
                                    {"weights": {"spoke": 1.0}}, {"weights": {"failed": -1}},
                                    {"weights": {"failed": True}}, {"weights": {"failed": "1"}},
                                    {"weights": {"failed": float("inf")}}])
def test_a_policy_that_does_not_hold_finds_nothing_and_says_so(_policy, caplog, change):
    _policy["hands_sense"].update(change)
    assert hs.policy() is None
    assert any("does not hold" in r.getMessage() for r in caplog.records)


def test_a_missing_key_or_an_unreadable_policy_finds_nothing(_policy, monkeypatch):
    for name in HANDS:
        _policy["hands_sense"] = {k: v for k, v in HANDS.items() if k != name}
        assert hs.policy() is None, name

    def unreadable(n, *a, **k):
        raise OSError("gone")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert hs.policy() is None


def test_a_weight_of_zero_is_allowed_and_weighs_nothing(_policy):
    _policy["hands_sense"]["weights"] = {"failed": 0, "menu_trapped": 1}
    found = hs.policy()
    assert found["weights"] == {"failed": 0.0, "menu_trapped": 1.0}
    assert hs.clusters(across(6), found) == []


# ------------------------------------------------------------------ what counts
def test_only_the_ledgers_own_records_in_a_named_run_count():
    good = op()
    assert hs.counted([good, {**good, "said": "typed the password"}, {**good, "session": ""},
                       {**good, "action_kind": "type hunter2"}, "a line", None]) == [good]


def test_a_defect_counts_past_the_runs_and_the_recurrence_the_policy_asks():
    found = hs.policy()
    assert hs.clusters(across(2), found) == []                                   # too few
    assert hs.clusters(across(5, sessions=("aa",)), found) == []                 # one run only
    (cluster,) = hs.clusters(across(3), found)
    assert cluster.key == ("failed", "com.apple.notes", "press", "AXButton", "user")
    assert cluster.recurrence == 3 and cluster.sessions == {"aa", "bb"} and cluster.weight == 3.0
    assert cluster.place == HERE


def test_what_differs_in_app_operation_role_or_display_is_a_different_finding(monkeypatch):
    found = hs.policy()
    records = across(3) + across(3, action="type", role="AXTextArea") + across(3, ghost=True) + across(3, role=None)
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: "com.apple.textedit")
    records += across(3)
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: "")
    records += across(3)
    keys = {c.key for c in hs.clusters(records, found)}
    assert keys == {("failed", "com.apple.notes", "press", "AXButton", "user"),
                    ("failed", "com.apple.notes", "type", "AXTextArea", "user"),
                    ("failed", "com.apple.notes", "press", "AXButton", "ghost"),
                    ("failed", "com.apple.notes", "press", hs.UNKNOWN, "user"),
                    ("failed", "com.apple.textedit", "press", "AXButton", "user"),
                    ("failed", hs.UNKNOWN, "press", "AXButton", "user")}


def test_each_defect_is_weighed_by_the_policy_and_a_refusal_weighs_nothing():
    found = hs.policy()
    records = (across(3, outcome="done", verified=False) + across(4, outcome="undone", action="type")
               + across(3, outcome="refused", action="menu") + across(3, menu_trapped=True, action="select"))
    by_defect = {c.key[0]: c for c in hs.clusters(records, found)}
    assert set(by_defect) == {"unverified", "undone", hs.MENU_TRAPPED}            # refused: not named, no weight
    assert by_defect["unverified"].weight == 3.0 and by_defect["undone"].weight == 2.0
    assert by_defect[hs.MENU_TRAPPED].weight == 6.0
    assert [c.key[0] for c in hs.clusters(records, found)][0] == hs.MENU_TRAPPED  # heaviest first


def test_an_operation_trapped_in_a_menu_is_that_and_not_also_a_failure():
    found = hs.policy()
    assert [c.key[0] for c in hs.clusters(across(3, menu_trapped=True), found)] == [hs.MENU_TRAPPED]


def test_an_operation_done_and_seen_in_its_usual_time_is_no_finding():
    assert hs.clusters(across(20, outcome="done", verified=True), hs.policy()) == []


# ------------------------------------------------------------------ slow against the hands' own median
def test_slow_is_against_the_hands_own_median_for_that_operation_app_and_display():
    found = hs.policy()
    usual = across(8, outcome="done", verified=True, settle_ms=100.0)
    slow = across(3, outcome="done", verified=True, settle_ms=2100.0)
    (cluster,) = hs.clusters(usual + slow, found)
    assert cluster.key == (hs.SLOW, "com.apple.notes", "press", "AXButton", "user")
    assert cluster.recurrence == 3 and cluster.weight == pytest.approx(6.0)       # 2.0 s over the median, each
    assert sb.medians(hs.baselines(hs.counted(usual + slow), 4)) == {("com.apple.notes", "press", "user"): 100.0}


def test_no_median_no_slow_and_a_little_over_is_not_slow():
    found = hs.policy()
    few = across(3, outcome="done", verified=True, settle_ms=100.0) + across(3, outcome="done", verified=True,
                                                                             settle_ms=9000.0)
    assert sb.medians(hs.baselines(hs.counted(few[:3]), 4)) == {} and hs.clusters(few[:3] + few[3:4], found) == []
    usual = across(8, outcome="done", verified=True, settle_ms=100.0)
    assert hs.clusters(usual + across(3, outcome="done", verified=True, settle_ms=299.0), found) == []   # under 3x
    assert hs.clusters(usual + across(3, outcome="done", verified=True, settle_ms=900.0), found) == []   # under 1 s over
    other_app_usual = across(8, outcome="done", verified=True, settle_ms=100.0, ghost=True)
    assert hs.clusters(other_app_usual + across(3, outcome="done", verified=True, settle_ms=5000.0), found) == []


def test_past_the_excess_but_under_the_factor_is_not_slow():
    found = hs.policy()
    usual = across(8, outcome="done", verified=True, settle_ms=1000.0)
    assert hs.clusters(usual + across(3, outcome="done", verified=True, settle_ms=2500.0), found) == []   # 1.5 s over, 2.5x
    (slow,) = hs.clusters(usual + across(3, outcome="done", verified=True, settle_ms=3100.0), found)
    assert slow.key[0] == hs.SLOW


def test_a_defect_that_took_long_is_that_defect_and_never_also_slow():
    found = hs.policy()
    usual = across(8, outcome="done", verified=True, settle_ms=100.0)
    late_failures = across(3, settle_ms=9000.0) + across(3, outcome="refused", action="press", settle_ms=9000.0)
    assert [c.key[0] for c in hs.clusters(usual + late_failures, found)] == ["failed"]


def test_a_failed_operation_and_one_with_no_time_are_not_in_the_median():
    records = (across(4, outcome="done", verified=True, settle_ms=100.0) + across(4, settle_ms=9000.0)
               + across(4, outcome="done", verified=True, settle_ms=None))
    assert sb.medians(hs.baselines(hs.counted(records), 4)) == {("com.apple.notes", "press", "user"): 100.0}


# ------------------------------------------------------------------ what is said: the key, and nothing else
def test_a_finding_is_said_from_its_structure():
    found = hs.policy()
    (failed,) = hs.clusters(across(3), found)
    assert hs.describe(failed) == "hands: press on AXButton in com.apple.notes on the screen failed: 3 times in 2 runs"
    assert hs.described(failed) == hs.describe(failed) + f" (in {HERE})"
    (trapped,) = hs.clusters(across(3, menu_trapped=True, ghost=True, role=None), found)
    assert hs.describe(trapped) == ("hands: press in com.apple.notes on my own display opened a menu instead: "
                                    "3 times in 2 runs")
    (unseen,) = hs.clusters(across(3, outcome="done", verified=False), found)
    assert "showed no effect in the window" in hs.describe(unseen)
    (undone,) = hs.clusters(across(3, outcome="undone"), found)
    assert "was undone by the hands" in hs.describe(undone)
    (slow,) = hs.clusters(across(8, outcome="done", verified=True, settle_ms=100.0)
                          + across(3, outcome="done", verified=True, settle_ms=2100.0), found)
    assert hs.describe(slow) == ("hands: press on AXButton in com.apple.notes on the screen slow against its own "
                                 "median, 6.0 s over it in all: 3 times in 2 runs")


def test_an_app_that_could_not_be_named_is_said_so(monkeypatch):
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: "")
    (cluster,) = hs.clusters(across(3), hs.policy())
    assert "in an app it could not name on the screen" in hs.describe(cluster)


def test_every_defect_has_words_and_a_goal():
    assert set(hs._SAID) == set(hs.defects()) and set(hs._GOALS) == set(hs.defects()) | {hs.SLOW}


# ------------------------------------------------------------------ the proposal: against the code the ledger names
def test_a_finding_is_proposed_against_the_file_that_carried_the_operation_out():
    found = hs.policy()
    (cluster,) = hs.clusters(across(4), found)
    proposal = hs.HandsSense().proposal(cluster, found)
    assert proposal.target_file == "backend/core/app_hands.py" and proposal.producer == hs.PRODUCER
    assert hs.describe(cluster) in proposal.description and "_carry_out (backend/core/app_hands.py)" in proposal.description
    assert proposal.rationale == "4 operations in 2 separate runs"
    assert proposal.score == pytest.approx(4.0 / (4.0 + 3.0))                     # half at the least evidence
    assert proposal.evidence == {"fingerprint": cluster.fingerprint, "source": "hands_sense", "kind": "failed",
                                 "key": ["failed", "com.apple.notes", "press", "AXButton", "user"], "place": HERE,
                                 "places": {HERE: 4}, "recurrence": 4, "sessions": 2, "weight": 4.0}
    envelope = hs.HandsSense().envelope(proposal, "jarvis")
    assert envelope.source == "hands_sense" and envelope.target_files == ("backend/core/app_hands.py",)
    assert envelope.requires_human_ack is True and envelope.urgency == "low"


@pytest.mark.parametrize("place,why", [(None, "no record names the code"),
                                       ("backend/core/nothing_here.py in f", "is not there"),
                                       ("/etc/passwd.py in f", "is not a file of this repository"),
                                       ("PROTECTED", "protected zone")])
def test_a_finding_with_no_file_it_may_change_is_reported_and_not_proposed(caplog, place, why):
    import logging
    if place == "PROTECTED":
        from backend.core.ouroboros.governance import protected_zones
        place = next(f"{p.relative_to(ROOT)} in f" for p in sorted((ROOT / "backend").rglob("*.py"))
                     if protected_zones.zone_of(str(p.relative_to(ROOT)), ROOT) is not None)
    caplog.set_level(logging.INFO, logger=hs.logger.name)
    found = hs.policy()
    (cluster,) = hs.clusters(across(3, judged_in=place), found)
    assert hs.HandsSense().proposal(cluster, found) is None
    assert any("reported, not proposed" in r.getMessage() and why in r.getMessage() for r in caplog.records)


def test_each_goal_is_made_of_the_findings_structure_only():
    found = hs.policy()
    for over in ({}, {"outcome": "done", "verified": False}, {"outcome": "undone"}, {"menu_trapped": True}):
        (cluster,) = hs.clusters(across(3, **over), found)
        said = hs.goal(cluster, "backend/core/app_hands.py")
        assert hs.describe(cluster) in said and "regression test" in said and "{" not in said
    _policy_weighs_refused = {**found, "weights": {**found["weights"], "refused": 1.0}}
    (refused,) = hs.clusters(across(3, outcome="refused"), _policy_weighs_refused)
    assert "without weakening the rule" in hs.goal(refused, "backend/core/app_hands.py")
    (slow,) = hs.clusters(across(8, outcome="done", verified=True, settle_ms=100.0)
                          + across(3, outcome="done", verified=True, settle_ms=2100.0), found)
    assert "OWN median" in hs.goal(slow, "backend/core/app_hands.py")


# ------------------------------------------------------------------ the engine: the ledger file, the mode
class Router:
    def __init__(self) -> None:
        self.envelopes: List[Any] = []

    async def ingest(self, envelope: Any) -> str:
        self.envelopes.append(envelope)
        return "enqueued"


def keep_all(records: List[Dict[str, Any]]) -> None:
    """Write *records* as the kernel's ledger holds them (each in its own run)."""
    for record in records:
        assert hl._LEDGER.keep(record)
    hl.reset_for_tests()                                         # the sense reads the file, as another process


def test_the_sense_reads_the_kernels_ledger_file_and_is_woken_by_it():
    sense = hs.HandsSense()
    assert sense.name == "hands" and sense.source == "hands_sense"
    assert list(sense.watch()) == [hl.ledger_path()]
    keep_all(across(3))
    assert [r["action_kind"] for r in sense.read()] == ["press"] * 3


def test_in_observe_a_finding_is_reported_and_nothing_is_routed(_policy, tmp_path):
    _policy["senses"]["mode"] = "observe"
    keep_all(across(3))
    router = Router()
    sensor = ss.SenseSensor(hs.HandsSense(), router=router, repo="jarvis", project_root=tmp_path)
    assert asyncio.run(sensor.scan_once()) == [] and router.envelopes == []
    (finding,) = sensor.findings
    assert finding["sense"] == "hands" and finding["said"].startswith("hands: press on AXButton in com.apple.notes")
    assert sensor.status()["declared"] is True and sensor.status()["enabled"] is True


def test_in_propose_a_finding_is_routed_once_through_the_one_route(_policy, tmp_path, monkeypatch):
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    routed: List[Any] = []

    async def route(*, router, repo_root, proposal, envelope_factory):
        routed.append((proposal, envelope_factory()))
        return "inboxed"
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    keep_all(across(4))
    sensor = ss.SenseSensor(hs.HandsSense(), router=Router(), repo="jarvis", project_root=tmp_path)
    assert asyncio.run(sensor.scan_once()) == ["inboxed"]
    ((proposal, envelope),) = routed
    assert proposal.target_file == "backend/core/app_hands.py" and envelope.source == "hands_sense"
    assert envelope.requires_human_ack is True


def test_a_disabled_sense_reads_nothing(_policy, tmp_path, monkeypatch):
    _policy["hands_sense"]["enabled"] = False
    monkeypatch.setattr(hl, "records", lambda *a, **k: pytest.fail("read while disabled"))
    sensor = ss.SenseSensor(hs.HandsSense(), router=Router(), repo="jarvis", project_root=tmp_path)
    assert asyncio.run(sensor.scan_once()) == []


def test_a_record_with_words_in_it_is_never_carried_into_a_finding(_policy, tmp_path):
    """A row the ledger could not have written (another writer, an older
    file) is no evidence: nothing of it is counted, described or proposed."""
    _policy["senses"]["mode"] = "observe"
    worded = [{**r, "ax_role": "the password field", "app_bundle_id": "Notes of the operator"} for r in across(6)]
    keep_all(worded)
    sensor = ss.SenseSensor(hs.HandsSense(), router=Router(), repo="jarvis", project_root=tmp_path)
    assert asyncio.run(sensor.scan_once()) == [] and sensor.findings == []


def test_the_hands_source_is_an_intake_source_everywhere_a_source_is_listed():
    from backend.core.ouroboros.governance import session_budget_authority, urgency_router
    from backend.core.ouroboros.governance.intake.intent_envelope import _VALID_SOURCES
    from backend.core.ouroboros.governance.intent.signals import SignalSource
    assert "hands_sense" in _VALID_SOURCES and SignalSource.HANDS_SENSE.value == "hands_sense"
    assert "hands_sense" in urgency_router._BACKGROUND_SOURCES
    phrases = json.loads((ROOT / "backend/core/ouroboros/ui/voice_phrasebook.json").read_text(encoding="utf-8"))
    assert any(isinstance(v, dict) and "hands_sense" in v for v in phrases.values())
    assert "hands_sense" in (ROOT / "backend/core/ouroboros/governance/session_budget_authority.py").read_text()
    assert session_budget_authority is not None


def test_the_engine_shares_the_placed_cluster_and_the_fix_target_with_the_body_sense():
    from backend.core.ouroboros.governance.intake.sensors import body_sense as bs
    assert bs.BodyCluster is ss.PlacedCluster and bs.split_place is ss.split_place
    cluster = ss.PlacedCluster(("x",))
    cluster.carry(HERE)
    assert bs.target(cluster, repo=ROOT) == ss.fix_target(cluster, ROOT) == ("backend/core/app_hands.py", "")
