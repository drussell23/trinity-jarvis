"""The body sense proposes against the code the turn trace names (North Star Wave 3).

The trace records where each stage was opened (``turn_trace.opened_in``); a
recurring finding is proposed against that file, acknowledged by a person,
and only when the file is this repository's, is there, and is not in a
protected zone. The first tests run a real turn through the real trace.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import policy_file
from backend.core import turn_trace as tt
from backend.core.ouroboros.governance.intake.sensors import body_sense as bs
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss

HERE = "tests/governance/test_body_sense_proposals.py"
ROOT = Path(__file__).resolve().parents[2]
BODY = {"enabled": True, "poll_interval_s": 60, "min_sessions": 2, "min_recurrence": 2, "max_proposals": 2,
        "slow_factor": 3.0, "slow_excess_s": 1.0, "baseline_min_samples": 4}


@pytest.fixture(autouse=True)
def _policy(monkeypatch, tmp_path):
    held = {"body_sense": dict(BODY), "senses": {"mode": "propose"}}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(held[n]))
                        if n in held else real(n, *a, **k))
    for name in [n for n in os.environ if n.startswith(("JARVIS_TURN_TRACE", "JARVIS_TURN_WATCHDOG"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.5")
    tt.reset_for_tests()
    yield held
    tt.reset_for_tests()


async def written(path: Path, count: int = 1, limit: float = 5.0) -> List[Dict[str, Any]]:
    end = time.monotonic() + limit
    while not path.exists() or len(path.read_text().splitlines()) < count:
        assert time.monotonic() < end, "trace not written"
        await asyncio.sleep(0.02)
    return [json.loads(line) for line in path.read_text().splitlines()]


# -- the trace says where each stage was opened -------------------------------------------------------

async def opens_a_stage_through_a_helper(name: str) -> None:
    async with tt.span(name):
        await asyncio.sleep(0.01)


def opens_a_started_stage() -> Any:
    return tt.start("started.stage")


async def test_each_stage_records_the_code_that_opened_it_whatever_its_name(tmp_path):
    prelude = tt.Prelude()
    with prelude.stage("second_hearing"):
        pass
    kind = "fast"
    async with tt.turn("cmd-1", text="the words", prelude=prelude):
        await opens_a_stage_through_a_helper(f"brain.{kind}")             # a name built at run time
        stage = opens_a_started_stage()
        tt.finish(stage)
        with tt.span("literal"):
            pass
    record, = await written(tmp_path / "turn-traces.jsonl")
    where = {s["name"]: s.get("opened_in") for s in record["spans"]}
    assert where == {
        "second_hearing": f"{HERE} in test_each_stage_records_the_code_that_opened_it_whatever_its_name",
        "brain.fast": f"{HERE} in opens_a_stage_through_a_helper",
        "started.stage": f"{HERE} in opens_a_started_stage",
        "literal": f"{HERE} in test_each_stage_records_the_code_that_opened_it_whatever_its_name"}
    read = tt.structure(record)
    assert {s["name"]: s.get("opened_in") for s in read["spans"]} == where      # the sense's reader keeps it
    assert all("attrs" not in s for s in read["spans"])


def test_a_place_is_named_relative_to_the_repository_this_code_runs_from():
    assert tt._short(str(ROOT / "backend" / "core" / "x.py")) == os.path.join("backend", "core", "x.py")
    assert tt._short("/elsewhere/jarvis/backend/y.py") == "backend/y.py"
    assert tt._short("/somewhere/else/z.py") == "z.py"
    assert tt.opened_in() == f"{HERE} in test_a_place_is_named_relative_to_the_repository_this_code_runs_from"


def test_a_record_without_places_reads_as_it_did():
    read = tt.structure({"spans": [{"name": "a", "start_ms": 0, "ms": 1, "status": "ok", "id": "a", "parent": ""}]})
    assert read["spans"] == [{"name": "a", "start_ms": 0, "ms": 1, "status": "ok", "id": "a", "parent": ""}]


# -- a finding keeps the places its records name ----------------------------------------------------------

def span(name: str, ms: float, *, where: str = "", status: str = "ok") -> Dict[str, Any]:
    return {"name": name, "start_ms": 0.0, "ms": ms, "status": status, "id": name, "parent": "",
            **({"opened_in": where} if where else {})}


def turn(session: str, spans: List[Dict[str, Any]], *, gaps=(), late=()) -> Dict[str, Any]:
    return {"session": session, "spans": spans, "unattributed": list(gaps), "late": list(late)}


APP = "backend/core/app_hands.py in operate"
POWER = "backend/core/power_leases.py in hold"


def test_a_failure_keeps_the_place_named_most_and_a_tie_is_broken_by_name():
    rows = [turn("s1", [span("hands.op", 10, where=APP, status="error")]),
            turn("s2", [span("hands.op", 10, where=APP, status="error")]),
            turn("s3", [span("hands.op", 10, where=POWER, status="error")])]
    cluster, = bs.clusters(rows, BODY)
    assert cluster.places == Counter({APP: 2, POWER: 1}) and cluster.place == APP
    tie = bs.BodyCluster(("x",))
    tie.carry("b.py in f")
    tie.carry("a.py in f")
    tie.carry(None)
    assert tie.place == "a.py in f" and bs.BodyCluster(("x",)).place == ""


def test_slow_unnamed_and_late_each_name_their_owner():
    slow_rows = [turn(f"s{i % 2}", [span("app.focus", 100, where=APP)]) for i in range(6)]
    slow_rows += [turn("s0", [span("app.focus", 2000, where=APP)]), turn("s1", [span("app.focus", 2500, where=APP)])]
    slow = [c for c in bs.clusters(slow_rows, BODY) if c.key[0] == bs.SLOW]
    assert slow and slow[0].place == APP
    gap = {"in": "hands.op", "ms": 1500.0, "after": "app.focus", "before": "hands.first_capture"}
    gaps = [turn(f"s{i}", [span("hands.op", 3000, where=APP)], gaps=[gap]) for i in range(2)]
    unnamed, = [c for c in bs.clusters(gaps, BODY) if c.key[0] == bs.UNNAMED]
    assert unnamed.place == APP
    late = {"late": ["first_sound"], "parked_at": "backend/core/app_hands.py:812 in _operate_alone"}
    lates = [turn(f"s{i}", [], late=[late]) for i in range(2)]
    parked, = bs.clusters(lates, BODY)
    assert parked.key == (bs.LATE, "first_sound", "backend/core/app_hands.py in _operate_alone")
    assert parked.place == "backend/core/app_hands.py in _operate_alone"
    turn_gap = {"in": "turn", "ms": 1500.0, "after": "a", "before": "b"}
    nobody, = bs.clusters([turn(f"s{i}", [], gaps=[turn_gap]) for i in range(2)], BODY)
    assert nobody.place == ""                                           # the turn itself has no one owner
    parked_nowhere = {"late": ["first_sound"], "parked_at": "-"}
    nowhere, = bs.clusters([turn(f"s{i}", [], late=[parked_nowhere]) for i in range(2)], BODY)
    assert nowhere.place == ""


# -- what may be targeted ------------------------------------------------------------------------------------

def cluster_at(place: str, key=(bs.FAILED, "hands.op", "error")) -> bs.BodyCluster:
    found = bs.BodyCluster(key)
    found.sessions, found.recurrence, found.weight = {"s1", "s2"}, 3, 3.0
    found.carry(place)
    return found


@pytest.mark.parametrize("place, path, why", [
    (APP, "backend/core/app_hands.py", ""),
    ("", "", "no record names the code (kept before stages named their opener)"),
    ("/etc/passwd.py in x", "", "/etc/passwd.py in x is not a file of this repository"),
    ("../outside.py in x", "", "../outside.py in x is not a file of this repository"),
    ("backend/core/app_hands.pyc in x", "", "backend/core/app_hands.pyc in x is not a file of this repository"),
    ("backend/core/nothing_here.py in f", "", "backend/core/nothing_here.py is not there"),
    ("z.py in f", "", "z.py is not there"),
])
def test_only_a_file_of_this_repository_that_is_there_may_be_targeted(place, path, why):
    assert bs.target(cluster_at(place), repo=ROOT) == (path, why)


def test_a_file_in_a_protected_zone_is_never_targeted():
    from backend.core.ouroboros.governance import protected_zones
    zone = protected_zones.manifest().zones[0]
    candidates = [p for p in (ROOT / "backend").rglob("*.py")
                  if protected_zones.zone_of(str(p.relative_to(ROOT)), ROOT) is not None]
    assert candidates, f"no protected file found for zone {zone.name}"
    protected = str(candidates[0].relative_to(ROOT))
    path, why = bs.target(cluster_at(f"{protected} in f"), repo=ROOT)
    assert path == "" and why.startswith(f"{protected} is in the protected zone ")


def test_a_symbolic_link_out_of_the_repository_is_not_a_file_of_it(tmp_path):
    repo = tmp_path / "repo"
    (repo / "backend").mkdir(parents=True)
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n")
    (repo / "backend" / "linked.py").symlink_to(outside)
    assert bs.target(cluster_at("backend/linked.py in f"), repo=repo) == (
        "", "backend/linked.py in f is not a file of this repository")


# -- the proposal ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key, words", [
    ((bs.SLOW, "app.focus"), "Turn stage app.focus is slow against its OWN median"),
    ((bs.FAILED, "hands.op", "timeout"), "Turn stage hands.op keeps ending in timeout"),
    ((bs.LATE, "first_sound", "backend/core/app_hands.py in operate"), "Turn milestone first_sound keeps arriving late"),
    ((bs.UNNAMED, "hands.op", "app.focus", "hands.first_capture"),
     "Time inside turn stage hands.op goes to code no stage names (after app.focus, before hands.first_capture)"),
])
def test_each_kind_asks_for_its_own_fix_in_the_file_and_function_the_trace_named(key, words):
    found = cluster_at(APP, key)
    proposal = bs.BodySense().proposal(found, BODY)
    assert proposal.producer == bs.PRODUCER == "body_sense" and proposal.target_file == "backend/core/app_hands.py"
    assert proposal.description.startswith(words)
    assert "in operate (backend/core/app_hands.py)" in proposal.description
    assert "regression test" in proposal.description or "test that pins" in proposal.description
    assert proposal.evidence == {"fingerprint": found.fingerprint, "source": "body_sense", "kind": key[0],
                                 "key": [str(k) for k in key], "place": APP, "places": {APP: 1},
                                 "recurrence": 3, "sessions": 2, "weight": 3.0}
    assert proposal.score == pytest.approx(3.0 / (3.0 + 2.0))
    assert "open my" not in json.dumps(proposal.evidence)               # structure only


def test_the_envelope_targets_the_file_and_asks_a_person():
    proposal = bs.BodySense().proposal(cluster_at(APP), BODY)
    envelope = bs.BodySense().envelope(proposal, "jarvis")
    assert envelope.source == "body_sense" and tuple(envelope.target_files) == ("backend/core/app_hands.py",)
    assert envelope.requires_human_ack is True and envelope.urgency == "low"
    assert envelope.evidence["fingerprint"] == proposal.evidence["fingerprint"]


def test_a_finding_that_may_not_be_targeted_is_reported_not_proposed(caplog):
    with caplog.at_level("INFO", logger=bs.logger.name):
        assert bs.BodySense().proposal(cluster_at("backend/core/nothing_here.py in f"), BODY) is None
    assert "reported, not proposed (backend/core/nothing_here.py is not there)" in caplog.text


def test_the_finding_says_where_the_code_is():
    assert bs.BodySense().describe(cluster_at(APP)).endswith(f"(in {APP})")
    assert not bs.BodySense().describe(cluster_at("")).endswith(")") or "(in " not in bs.BodySense().describe(cluster_at(""))


def test_in_propose_mode_a_recurring_failure_is_routed_against_its_file(monkeypatch):
    rows = [tt.structure(turn(f"s{i}", [span("hands.op", 10, where=APP, status="error")])) for i in range(3)]
    monkeypatch.setattr(tt, "records", lambda path=None, **_: rows)
    routed: List[Dict[str, Any]] = []

    async def route(**kw):
        routed.append(kw)
        return "inboxed"
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    sensor = ss.SenseSensor(bs.BodySense(), router=None, repo="jarvis", project_root=ROOT)
    assert asyncio.run(sensor.scan_once()) == ["inboxed"]
    proposal = routed[0]["proposal"]
    assert proposal.target_file == "backend/core/app_hands.py"
    assert tuple(routed[0]["envelope_factory"]().target_files) == ("backend/core/app_hands.py",)
    assert sensor.findings[0]["said"].endswith(f"(in {APP})")


def test_in_observe_mode_nothing_is_routed(monkeypatch, _policy):
    _policy["senses"] = {"mode": "observe"}
    rows = [tt.structure(turn(f"s{i}", [span("hands.op", 10, where=APP, status="error")])) for i in range(3)]
    monkeypatch.setattr(tt, "records", lambda path=None, **_: rows)
    routed: List[Any] = []

    async def route(**kw):
        routed.append(kw)
        return "inboxed"
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    sensor = ss.SenseSensor(bs.BodySense(), router=None, repo="jarvis", project_root=ROOT)
    assert asyncio.run(sensor.scan_once()) == [] and routed == [] and sensor.findings


# -- the source is registered wherever a sense's source must be ------------------------------------------------

def test_the_source_is_registered_beside_the_hearing_sense_s():
    from backend.core.ouroboros.governance.intake import intent_envelope
    from backend.core.ouroboros.governance import session_budget_authority, urgency_router
    from backend.core.ouroboros.governance.intent.signals import SignalSource
    assert "body_sense" in intent_envelope._VALID_SOURCES
    assert "body_sense" in urgency_router._BACKGROUND_SOURCES
    assert SignalSource.BODY_SENSE.value == "body_sense"
    phrases = json.loads((ROOT / "backend/core/ouroboros/ui/voice_phrasebook.json").read_text())
    assert "body_sense" in json.dumps(phrases)
    source = (ROOT / "backend/core/ouroboros/governance/session_budget_authority.py").read_text()
    assert '"body_sense",' in source
    assert session_budget_authority is not None
