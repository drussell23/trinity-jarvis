"""governance/sense_findings.py -- each systematic finding on the spine, opened once and closed once."""
from __future__ import annotations

import ast
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from backend.core import event_spine as es, policy_file, state_dirs
from backend.core.ouroboros.governance import op_events, sense_findings as sf, sense_provenance, sense_shadow
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss

FOUND = {"enabled": True, "poll_interval_s": 1, "max_proposals": 1, "min_sessions": 2, "min_recurrence": 2}
SPINE = es.parse({**policy_file.section("event_spine"), "reserve": {"kernel": [], "ov": ["finding", "op"]}})


class StandIn(ss.Sense):
    """Finds what recurs by name, weighed by the record."""

    name, source = "body", "body_sense"

    def __init__(self, name: str = "body") -> None:
        self.name, self.records, self.standing = name, [], []

    def policy(self):
        return FOUND

    def read(self):
        return self.records

    def clusters(self, records, found):
        return self.standing + ss.clustered(records, lambda r: [((r["what"],), r.get("weight", 1.0), None)] if r.get("what") else [],
                                            min_sessions=found["min_sessions"], min_recurrence=found["min_recurrence"])

    def describe(self, cluster):
        return f"{self.name}: {cluster.key[0]} is slow, {cluster.recurrence} times"

    def proposal(self, cluster, found):
        return None


def rows(what: str, *runs: str, **more: Any) -> List[Dict[str, Any]]:
    return [{"session": r, "what": what, **more} for r in runs]


@pytest.fixture
def held(monkeypatch):
    """The policy's ``senses``, for the test to change."""
    section = {"mode": "observe", "findings": {"open_max": 2, "quiet_runs": 2, "refs_max": 3}}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: section if n == "senses" else real(n, *a, **k))
    return section


@pytest.fixture(autouse=True)
def spine(held, tmp_path, monkeypatch):
    es.reset_for_tests()
    op_events.reset_for_tests()
    sf._SAID.clear()
    sf._refs.clear()
    monkeypatch.setattr(es, "settings", lambda: SPINE)
    monkeypatch.setattr(es, "directory", lambda: tmp_path / "event_spine")
    monkeypatch.setattr(sf, "record_path", lambda: tmp_path / "state" / sf.FILENAME)
    yield es.attach("ov")
    es.reset_for_tests()
    op_events.reset_for_tests()
    sf._refs.clear()


def said(kind: str = "") -> List[Dict[str, Any]]:
    assert es.spine().flush(5)
    return [e for e in es.read().events if e["kind"].startswith(kind or "finding.")]


def note(sense: StandIn, records: List[Dict[str, Any]]) -> int:
    return sf.note(sense, sense.clusters(records, FOUND), records, FOUND)


def spoken() -> List[str]:
    return [f"{e['kind'][8:]} {e['id']} {e['say']}" for e in said()]


# -- opening ---------------------------------------------------------------------------------------------------

def test_a_finding_opens_once_under_the_senses_name_with_the_turns_that_formed_it():
    sense, records = StandIn(), rows("ear", "r1", ref="v-1") + rows("ear", "r2", turn="v-2")
    assert note(sense, records) == 1 and note(sense, records) == 1
    (event,) = said()
    assert (event["kind"], event["id"], event["who"], event["say"], event["refs"]) == (
        "finding.opened", "f-1", "body", "ear is slow, 2 times", ["v-1", "v-2"])
    assert event["data"] == {"fingerprint": sense.clusters(records, FOUND)[0].fingerprint, "recurrence": 2, "sessions": 2}


def test_only_the_newest_turns_are_named_each_once_and_oldest_first():
    records = [dict(r, turn_ref=f"v-{n}") for n, r in zip((1, 2, 3, 2, 4), rows("ear", "r1", "r1", "r2", "r2", "r2"))]
    note(StandIn(), records)
    assert said()[0]["refs"] == ["v-3", "v-2", "v-4"]


def test_a_number_that_is_not_a_turns_name_is_no_reference():
    note(StandIn(), rows("ear", "r1", turn=7) + rows("ear", "r2", turn="o-3"))
    assert said()[0].get("refs", []) == []


def test_the_heaviest_open_first_and_the_rest_wait_for_room():
    sense = StandIn()
    records = rows("a", "r1", "r2", weight=1.0) + rows("b", "r1", "r2", weight=9.0) + rows("c", "r1", "r2", weight=5.0)
    assert note(sense, records) == 2
    assert spoken() == ["opened f-1 b is slow, 2 times", "opened f-2 c is slow, 2 times"]
    sense.records = [r for r in records if r["what"] != "b"]
    assert note(sense, sense.records) == 2
    assert spoken()[2:] == ["closed f-1 no longer seen: b is slow, 2 times", "opened f-3 a is slow, 2 times"]


def test_the_room_is_each_senses_own():
    records = rows("a", "r1", "r2") + rows("b", "r1", "r2")
    assert note(StandIn("body"), records) == note(StandIn("hands"), records) == 2
    assert [e["who"] for e in said()] == ["body", "body", "hands", "hands"]


# -- closing ---------------------------------------------------------------------------------------------------

def test_a_finding_closes_after_enough_finished_runs_without_it_and_the_running_one_does_not_count():
    sense, records = StandIn(), rows("ear", "r1", "r2")
    note(sense, records)
    records += rows("", "r3", "r4")                        # r4 may still be going: one finished run without it
    assert note(sense, records) == 1 and len(said()) == 1
    records += rows("", "r5")
    assert note(sense, records) == 0
    assert spoken()[1:] == ["closed f-1 no longer seen: ear is slow, 2 times"] and said()[1]["who"] == "body"
    assert note(sense, records) == 0 and len(said()) == 2
    assert sf.ref_of("body", said()[0]["data"]["fingerprint"]) is None


def test_one_that_came_back_after_it_closed_is_a_new_finding():
    sense, records = StandIn(), rows("ear", "r1", "r2")
    note(sense, records)
    records += rows("", "r3", "r4", "r5")
    note(sense, records)
    note(sense, records + rows("ear", "r6"))
    assert spoken()[2:] == ["opened f-2 ear is slow, 3 times"]


def test_an_old_finding_never_opens():
    assert note(StandIn(), rows("ear", "r1", "r2") + rows("", "r3", "r4", "r5")) == 0 and said() == []


def test_one_now_too_rare_to_be_reported_stays_open_until_it_is_quiet():
    sense = StandIn()
    note(sense, rows("ear", "r1", "r2"))
    assert note(sense, rows("ear", "r2")) == 1 and len(said()) == 1       # r1 left the ledger's ring
    assert note(sense, []) == 0 and said()[-1]["kind"] == "finding.closed"


def test_a_standing_finding_whose_runs_the_ledger_does_not_name_closes_only_when_it_is_gone():
    sense = StandIn()
    sense.standing = [ss.SenseCluster(("mic",), sessions={"elsewhere"}, recurrence=1, weight=1.0)]
    records = rows("", "r1", "r2", "r3", "r4", "r5")
    assert note(sense, records) == note(sense, records) == 1 and len(said()) == 1
    sense.standing = []
    assert note(sense, records) == 0 and said()[-1]["kind"] == "finding.closed"


def test_one_sense_never_closes_anothers_finding():
    note(StandIn("body"), rows("ear", "r1", "r2"))
    note(StandIn("hands"), [])
    assert len(said()) == 1 and sf.ref_of("body", said()[0]["data"]["fingerprint"]) == "f-1"


# -- what is kept ----------------------------------------------------------------------------------------------

def test_a_finding_keeps_its_number_across_a_restart(tmp_path):
    sense, records = StandIn(), rows("ear", "r1", "r2")
    note(sense, records)
    fingerprint = said()[0]["data"]["fingerprint"]
    es.reset_for_tests()
    sf._refs.clear()
    assert sf.ref_of("body", fingerprint) is None
    es.attach("ov")
    assert note(sense, records) == 1 and len(said()) == 1 and sf.ref_of("body", fingerprint) == "f-1"
    assert (sf.record_path().stat().st_mode & 0o777) == 0o600


@pytest.mark.parametrize("content", ["not json", "[]", '{"schema": "other", "open": {"x": {"sense": "body", "fingerprint": "f", "id": "f-9", "say": "s"}}}',
                                     '{"schema": "sense_findings.1", "open": {"x": 3, "y": {"sense": "body"}}}'])
def test_a_file_that_is_not_ours_is_nothing_open(content):
    sf.record_path().parent.mkdir(parents=True, exist_ok=True)
    sf.record_path().write_text(content)
    assert note(StandIn(), rows("ear", "r1", "r2")) == 1 and len(said()) == 1


def test_nothing_is_announced_that_could_not_be_kept(monkeypatch, caplog):
    monkeypatch.setattr(state_dirs, "atomic_update_json", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    assert note(StandIn(), rows("ear", "r1", "r2")) == 0 and said() == [] and "OSError" in caplog.text


def test_without_a_spine_nothing_is_kept_as_said():
    es.reset_for_tests()
    assert note(StandIn(), rows("ear", "r1", "r2")) == 0 and not sf.record_path().exists()


def test_without_a_number_nothing_opens(monkeypatch):
    monkeypatch.setattr(es, "new_id", lambda family: None)
    assert note(StandIn(), rows("ear", "r1", "r2")) == 0 and said() == []
    assert json.loads(sf.record_path().read_text())["open"] == {}


@pytest.mark.parametrize("bad", [None, {}, {"open_max": 0, "quiet_runs": 2, "refs_max": 3},
                                 {"open_max": True, "quiet_runs": 2, "refs_max": 3},
                                 {"open_max": 2, "quiet_runs": 1.5, "refs_max": 3}])
def test_a_policy_that_does_not_hold_says_nothing_and_is_said_once(held, bad, caplog):
    held["findings"] = bad
    assert note(StandIn(), rows("ear", "r1", "r2")) == note(StandIn(), rows("ear", "r1", "r2")) == 0
    assert said() == [] and caplog.text.count("senses.findings does not hold") == 1


def test_the_policy_that_ships_holds(monkeypatch):
    monkeypatch.undo()
    assert sf.limits() == sf.Limits(open_max=5, quiet_runs=5, refs_max=10)
    assert sf.record_path().name == sf.FILENAME and sf.record_path().parent == sense_shadow.record_path().parent


# -- the engine and the operation ------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["observe", "propose"])
async def test_every_pass_says_its_findings_whatever_the_mode_and_off_the_loop(held, mode, monkeypatch, tmp_path):
    held["mode"], where, real = mode, [], sf.note
    monkeypatch.setattr(sf, "note", lambda *a: (where.append(threading.current_thread()), real(*a))[1])
    sense = StandIn()
    sense.records = rows("ear", "r1", "r2")
    sensor = ss.SenseSensor(sense, router=None, repo="jarvis", project_root=None)
    await sensor.scan_once()
    assert spoken() == ["opened f-1 ear is slow, 2 times"] and where[0] is not threading.main_thread()
    assert sensor.findings[0]["said"] == "body: ear is slow, 2 times"


def _ctx(op_id: str, evidence: Any) -> Any:
    return SimpleNamespace(op_id=op_id, description="fix the ear", intake_evidence=evidence)


def test_an_operation_names_the_finding_it_is_for():
    note(StandIn(), rows("ear", "r1", "r2"))
    carried = {"sense_id": "body", "cluster_fingerprint": said()[0]["data"]["fingerprint"]}
    assert op_events.started(_ctx("op-a", {sense_provenance.EVIDENCE_KEY: carried}))
    assert op_events.started(_ctx("op-b", {sense_provenance.EVIDENCE_KEY: dict(carried, cluster_fingerprint="gone")}))
    assert op_events.started(_ctx("op-c", {sense_provenance.EVIDENCE_KEY: "junk"})) and op_events.started(_ctx("op-d", None))
    assert [e.get("refs", []) for e in said("op.started")] == [["f-1"], [], [], []]


def test_an_operation_reads_no_file_to_name_its_finding(monkeypatch):
    monkeypatch.setattr(sf, "record_path", lambda: (_ for _ in ()).throw(AssertionError("a file was read")))
    assert sf.ref_of("body", "abc") is None


def test_every_senses_ledger_names_its_turn_in_a_field_that_is_read():
    """A sixth sense that stamps its turn under a new name would lose its turns silently."""
    root = Path(__file__).resolve().parents[2]
    from backend.core import promise_audit
    assert promise_audit.structure({"schema": promise_audit.SCHEMA, "ref": "v-9"})["ref"] == "v-9"
    for file in ("backend/core/hands_ledger.py", "backend/core/turn_trace.py", "backend/voice/hearing_outcomes.py"):
        keys = {k.value for n in ast.walk(ast.parse((root / file).read_text(encoding="utf-8"))) if isinstance(n, ast.Dict)
                for k in n.keys if isinstance(k, ast.Constant)}
        assert keys & set(sf._TURN_FIELDS), file
