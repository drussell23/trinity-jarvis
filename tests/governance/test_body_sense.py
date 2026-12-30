"""intake/sensors/body_sense.py + turn_trace.records/structure -- the body's sense (Senses -> O+V, step 4).

The turn trace already says where each turn's time went. The sense reads it
through the trace's own reader -- structure only, never the words -- and
finds what recurs across runs: unnamed time, failed stages, late milestones,
stages slow against their own median.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import policy_file, turn_trace as tt
from backend.core.ouroboros.governance import sense_baseline as sb
from backend.core.ouroboros.governance.intake.sensors import body_sense as bs
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss

BODY = {"enabled": True, "poll_interval_s": 60, "min_sessions": 2, "min_recurrence": 2, "max_proposals": 2,
        "slow_factor": 3.0, "slow_excess_s": 1.0, "baseline_min_samples": 4}


@pytest.fixture(autouse=True)
def _policy(monkeypatch):
    held = {"body_sense": dict(BODY), "senses": {"mode": "propose"}}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(held[n]))
                        if n in held else real(n, *a, **k))
    return held


def span(name: str, ms: float, status: str = "ok", start: float = 0.0, **attrs: Any) -> Dict[str, Any]:
    return {"name": name, "start_ms": start, "ms": ms, "status": status, "id": name, "parent": "",
            **({"attrs": attrs} if attrs else {})}


def turn(session: str, spans: List[Dict[str, Any]], *, gaps=(), stalls=(), text="open my private note",
         outcome="answered") -> Dict[str, Any]:
    return {"schema": "turn_trace.1", "turn_id": "audiod-x", "session": session, "text": text, "at": "2026-11-28T12:00:00",
            "outcome": outcome, "speech": {"snr_db": 40.0, "asr_words": 4}, "milestones": {"first_sound": 900.0},
            "spans": spans, "unattributed": list(gaps), "lines": {}, "playback": {}, "stalls": list(stalls)}


def structured(rows):
    return [tt.structure(r) for r in rows]


# -- the trace's own reader ---------------------------------------------------------------------------

def test_a_sense_reads_the_shape_of_a_turn_and_never_its_words():
    raw = turn("s1", [span("brain.fast", 1200.0, model="some-model", app="Notes")],
               gaps=[{"in": "turn", "from_ms": 0.0, "ms": 1500.0, "after": "its start", "before": "brain.fast"}],
               stalls=[{"at_ms": 6000.0, "late": ["first_sound"], "open": ["brain.deep (6.0s)"],
                        "waiting_on": ["[task] x", "backend/core/voice_deep_brain.py:1270 in _stream"]}])
    shape = tt.structure(raw)
    assert set(shape) == {"schema", "turn_id", "at", "session", "outcome", "milestones", "spans", "unattributed", "late",
                          "utterance", "looks", "acts", "ref"}
    assert shape["utterance"] == "" and shape["looks"] == [] and shape["acts"] == []   # an old record has none
    assert shape["ref"] is None                                                         # nor a spine identifier
    assert "private" not in json.dumps(shape) and "some-model" not in json.dumps(shape) and "snr_db" not in json.dumps(shape)
    assert shape["spans"] == [{"name": "brain.fast", "start_ms": 0.0, "ms": 1200.0, "status": "ok",
                               "id": "brain.fast", "parent": ""}]
    assert shape["late"] == [{"at_ms": 6000.0, "late": ["first_sound"],
                              "parked_at": "backend/core/voice_deep_brain.py:1270 in _stream"}]
    assert shape["session"] == "s1" and shape["unattributed"][0]["ms"] == 1500.0
    assert tt.structure({})["session"] == "" and tt.structure({"spans": ["junk"], "stalls": ["junk"]})["spans"] == []


def test_records_reads_both_files_of_the_ring_oldest_first_and_skips_what_it_cannot_read(tmp_path):
    live = tmp_path / "turn-traces.jsonl"
    (tmp_path / "turn-traces.jsonl.1").write_text(json.dumps(turn("old", [])) + "\n")
    live.write_text("not json\n" + json.dumps(["a list"]) + "\n" + json.dumps(turn("new", [])) + "\n")
    assert [r["session"] for r in tt.records(live)] == ["old", "new"]
    assert tt.records(tmp_path / "missing.jsonl") == []


def test_a_written_turn_carries_this_runs_id_shared_with_the_hearing_ledger(tmp_path, monkeypatch):
    from backend.core import run_id
    from backend.voice import hearing_outcomes
    assert hearing_outcomes.SESSION == run_id.RUN and len(run_id.RUN) == 16
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "t.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.05")
    tt.reset_for_tests()

    async def go():
        async with tt.turn("audiod-run-1", text="what time is it"):
            async with tt.span("brain.fast"):
                await asyncio.sleep(0.01)
        for _ in range(300):
            if (tmp_path / "t.jsonl").exists() and (tmp_path / "t.jsonl").read_text().strip():
                return
            await asyncio.sleep(0.02)
    asyncio.run(go())
    [kept] = tt.records(tmp_path / "t.jsonl")
    assert kept["session"] == run_id.RUN and [s["name"] for s in kept["spans"]] == ["brain.fast"]
    tt.reset_for_tests()


# -- what recurs ----------------------------------------------------------------------------------------

def test_unnamed_time_recurring_across_runs_is_a_finding_weighed_in_seconds():
    gap = {"in": "step.quit_for_user", "from_ms": 0.0, "ms": 4300.0, "after": "voice_gate", "before": "its end"}
    rows = structured([turn("s1", [], gaps=[gap]), turn("s2", [], gaps=[gap]), turn("s2", [], gaps=[{**gap, "before": "x"}])])
    [c] = bs.clusters(rows, bs.policy())
    assert c.key == (bs.UNNAMED, "step.quit_for_user", "voice_gate", "its end") and c.weight == pytest.approx(8.6)
    assert bs.describe(c) == ("body: 8.6 s of step.quit_for_user with no name, after voice_gate, before its end: "
                              "2 times in 2 runs")


def test_a_stage_that_fails_or_times_out_is_keyed_by_how_it_ended():
    rows = structured([turn("s1", [span("lane_check", 5.0, "error")]), turn("s2", [span("lane_check", 5.0, "error")]),
                       turn("s1", [span("lane_check", 5.0, "timeout")]), turn("s2", [span("ok_stage", 5.0, "unset")])])
    [c] = bs.clusters(rows, bs.policy())
    assert c.key == (bs.FAILED, "lane_check", "error") and c.weight == 2.0
    assert bs.describe(c) == "body: stage lane_check ended in error: 2 times in 2 runs"


def test_a_late_milestone_is_keyed_by_where_the_turn_was_parked_whatever_the_line():
    def late(line: int):
        return [{"at_ms": 6000.0, "late": ["deep_first_token"],
                 "waiting_on": [f"backend/core/voice_deep_brain.py:{line} in _stream"]}]
    rows = structured([turn("s1", [], stalls=late(1270)), turn("s2", [], stalls=late(1301))])
    [c] = bs.clusters(rows, bs.policy())
    assert c.key == (bs.LATE, "deep_first_token", "backend/core/voice_deep_brain.py in _stream")
    assert "parked at backend/core/voice_deep_brain.py in _stream: 2 times in 2 runs" in bs.describe(c)
    assert bs.where_parked(None) == "-" and bs.where_parked("x.py:12 in f") == "x.py in f"


def test_a_stage_is_slow_only_against_its_own_median_and_only_with_a_baseline():
    usual = [turn(f"s{i % 2}", [span("app.wait_ready", 500.0)]) for i in range(6)]
    slow = [turn("s1", [span("app.wait_ready", 9400.0)]), turn("s2", [span("app.wait_ready", 8700.0)])]
    rows = structured(usual + slow)
    assert sb.medians(bs.baselines(rows, 4)) == {"app.wait_ready": 500.0}
    [c] = bs.clusters(rows, bs.policy())
    assert c.key == (bs.SLOW, "app.wait_ready") and c.weight == pytest.approx(8.9 + 8.2)
    assert "stage app.wait_ready slow against its own median, 17.1 s over it in all" in bs.describe(c)
    assert bs.clusters(structured(slow), bs.policy()) == []                 # two samples: no baseline, nothing is slow
    assert sb.medians(bs.baselines(["junk", {"spans": [{"name": "x"}]}], 1)) == {}


def test_slow_needs_both_the_factor_and_the_excess(_policy):
    rows = structured([turn(f"s{i % 2}", [span("fast", 10.0)]) for i in range(6)]
                      + [turn("s1", [span("fast", 400.0)]), turn("s2", [span("fast", 400.0)])])
    assert bs.clusters(rows, bs.policy()) == []                             # 40x its median, 0.39 s over: not a second
    _policy["body_sense"]["slow_excess_s"] = 0.3
    assert len(bs.clusters(rows, bs.policy())) == 1
    exactly = structured([turn(f"s{i % 2}", [span("even", 1000.0)]) for i in range(6)]
                         + [turn("s1", [span("even", 3000.0)]), turn("s2", [span("even", 3000.0)])])
    assert bs.clusters(exactly, bs.policy()) == []                          # exactly the factor is not past it


def test_one_run_or_too_few_times_is_no_finding_and_broken_records_count_for_nothing():
    gap = {"in": "turn", "ms": 2000.0, "after": "a", "before": "b"}
    assert bs.clusters(structured([turn("s1", [], gaps=[gap]), turn("s1", [], gaps=[gap])]), bs.policy()) == []
    broken = [{"unattributed": [{"in": "turn"}], "spans": [{"name": "x"}, {"ms": "?"}], "late": ["junk", {"late": None}]}]
    assert bs.clusters(broken + broken, bs.policy()) == []


# -- the policy -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("change", [{"poll_interval_s": 0}, {"min_sessions": 0}, {"min_recurrence": 0},
                                    {"max_proposals": 0}, {"slow_factor": 1.0}, {"slow_excess_s": -1},
                                    {"baseline_min_samples": 1}, {"enabled": None, "slow_factor": "x"}])
def test_a_policy_that_does_not_hold_finds_nothing_and_says_so(_policy, caplog, change):
    _policy["body_sense"].update(change)
    with caplog.at_level("WARNING", logger=bs.logger.name):
        assert bs.policy() is None
    assert "nothing is found" in caplog.text


def test_the_shipped_policy_holds(_policy):
    import yaml
    path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    _policy["body_sense"] = yaml.safe_load(path.read_text())["body_sense"]
    found = bs.policy()
    assert found is not None and found["enabled"] is True


def test_a_missing_key_is_a_policy_that_does_not_hold(_policy):
    del _policy["body_sense"]["slow_factor"]
    assert bs.policy() is None

def test_a_pass_reads_only_the_turns_appended_since_the_last_and_finds_what_a_whole_read_finds(tmp_path, monkeypatch):
    from backend.core import stall_ledger
    live = tmp_path / "t.jsonl"
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(live))
    monkeypatch.setattr(stall_ledger, "records", lambda: [])
    sense = bs.BodySense()
    assert sense._turns is None and sense.read() == []                      # nothing held before a read; no trace yet
    failed = [span("brain.fast", 10.0, status="error")]
    for session in ("s1", "s2"):
        tt.append_ring(live, json.dumps(turn(session, failed)), most_bytes=100_000)
    first = sense.read()
    assert first == tt.records() and len(first) == 2 and "private" not in json.dumps(first)
    size = live.stat().st_size
    tt.append_ring(live, json.dumps(turn("s3", failed)), most_bytes=100_000)
    again = sense.read()
    assert again == tt.records() and sense._turns.bytes_read == live.stat().st_size - size
    assert again[0] is first[0]                                             # held since the first pass, not read again
    found, whole = bs.clusters(again, BODY), bs.clusters(tt.records(), BODY)
    assert [(c.key, c.recurrence, len(c.sessions), c.weight) for c in found] == [
        (c.key, c.recurrence, len(c.sessions), c.weight) for c in whole]
    assert [c.key for c in found] == [(bs.FAILED, "brain.fast", "error")]
    other = bs.BodySense()
    assert other.read() == again and other._turns is not sense._turns       # each sense keeps its own


# -- on the engine --------------------------------------------------------------------------------------

def test_a_finding_no_code_owns_is_reported_and_never_proposed_whatever_the_mode(monkeypatch):
    gap = {"in": "turn", "ms": 2000.0, "after": "a", "before": "b"}
    rows = structured([turn("s1", [], gaps=[gap]), turn("s2", [], gaps=[gap])])
    monkeypatch.setattr(tt, "records", lambda path=None, **_: rows)
    routed = []

    async def route(**kw):
        routed.append(kw)
        return "inboxed"
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    sensor = ss.SenseSensor(bs.BodySense(), router=None, repo="jarvis", project_root=None)
    assert asyncio.run(sensor.scan_once()) == [] and routed == []           # mode propose, and still nothing routed
    assert [f["said"] for f in sensor.findings] == ["body: 4.0 s of turn with no name, after a, before b: 2 times in 2 runs"]
    assert (bs.BodySense.name, bs.BodySense.source) == ("body", "body_sense")
    assert bs.BodySense().proposal(ss.SenseCluster(("x",)), BODY) is None


def test_the_intake_layer_builds_the_body_sense_on_the_engine():
    layer = (Path(__file__).resolve().parents[2]
             / "backend/core/ouroboros/governance/intake/intake_layer_service.py").read_text(encoding="utf-8")
    assert "sense_registry.entries()" in layer                              # the layer starts every declared sense


def test_a_stage_that_holds_others_is_a_heading_and_never_slow():
    def long_task(session: str, ms: float):
        heading = {"name": "two_brain_turn", "start_ms": 0.0, "ms": ms, "status": "ok", "id": "h", "parent": ""}
        inner = {"name": "brain.fast", "start_ms": 10.0, "ms": 800.0, "status": "ok", "id": "l", "parent": "h"}
        return turn(session, [heading, inner])
    rows = structured([long_task(f"s{i % 2}", 2000.0) for i in range(6)] + [long_task("s1", 80000.0), long_task("s2", 90000.0)])
    assert sb.medians(bs.baselines(rows, 4)) == {"brain.fast": 800.0}                   # the heading has no baseline at all
    assert bs.clusters(rows, bs.policy()) == []
    assert [s["name"] for s in bs.leaves(rows[0])] == ["brain.fast"] and bs.leaves({"spans": ["junk"]}) == []


def test_a_record_kept_before_runs_were_named_counts_for_nothing():
    gap = {"in": "turn", "ms": 2000.0, "after": "a", "before": "b"}
    unnamed_runs = structured([turn("", [], gaps=[gap]), turn("", [], gaps=[gap]), turn("s1", [], gaps=[gap])])
    assert bs.clusters(unnamed_runs, bs.policy()) == []                     # one named run: not two
    assert len(bs.clusters(unnamed_runs + structured([turn("s2", [], gaps=[gap])]), bs.policy())) == 1


def test_a_stage_kept_without_its_id_is_not_taken_for_a_leaf():
    old = {"name": "two_brain_turn", "start_ms": 0.0, "ms": 90000.0, "status": "ok"}
    rows = structured([turn(f"s{i % 2}", [dict(old, ms=2000.0)]) for i in range(6)] + [turn("s1", [old]), turn("s2", [old])])
    assert bs.leaves(rows[0]) == [] and sb.medians(bs.baselines(rows, 4)) == {} and bs.clusters(rows, bs.policy()) == []


def test_the_least_values_the_policy_allows_hold(_policy):
    _policy["body_sense"].update({"min_sessions": 1, "min_recurrence": 1, "max_proposals": 1, "slow_excess_s": 0,
                                  "baseline_min_samples": 2, "slow_factor": 1.01})
    found = bs.policy()
    assert found is not None and (found["min_sessions"], found["baseline_min_samples"], found["slow_excess_s"]) == (1, 2, 0.0)


def test_a_baseline_needs_exactly_its_minimum_and_an_excess_exactly_the_floor_counts():
    rows = structured([turn("s1", [span("x", 100.0)]) for _ in range(4)])
    assert sb.medians(bs.baselines(rows, 4)) == {"x": 100.0} and sb.medians(bs.baselines(rows, 5)) == {}
    # median 1000 ms over six; two at 4000 ms: 4x the median (past 3x), exactly 3.0 s over it.
    edge = structured([turn(f"s{i % 2}", [span("y", 1000.0)]) for i in range(6)]
                      + [turn("s1", [span("y", 4000.0)]), turn("s2", [span("y", 4000.0)])])
    found = dict(BODY, slow_excess_s=3.0)
    assert len(bs.clusters(edge, found)) == 1 and bs.clusters(edge, dict(BODY, slow_excess_s=3.001)) == []
