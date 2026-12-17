"""Look outcomes: the looks a turn asked for, kept by the turn trace's own writer and read by the sight sense.

Senses -> O+V item 4 (look outcomes). "What's on my screen" runs as the
Mind's look (caller ``mind``): ``local_vision_client.chat`` asks the one
screen gate, then the model. Each look is kept on its turn's record by
``turn_trace.looked`` -- the gate's caller, profile and reason, what the look
was for, how long it took and how it ended (a closed failure) -- and exposed
by ``turn_trace.structure`` (no second writer, no second reader). The sight
sense (``vision_sense``) reads those looks and calls one CORRECTED or USED
only where a signal says so: the hearing ledger holding an outcome for the
words the turn answered (joined by the words' id, ``turn(utterance=)``), or a
``hands.op`` of the same turn after the look. Otherwise nothing is claimed.

Traces and ledgers go to tmp_path; no model is asked, nothing is captured.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, Dict, List

import pytest

from tests.support.vision_brain_policy import vision_on_the_mind  # noqa: F401 -- the fixture

#: These test J-Prime's path: the brain the policy names for looks is pinned to it.
pytestmark = pytest.mark.usefixtures("vision_on_the_mind")

from backend.core import policy_file
from backend.core import turn_trace as tt
from backend.core.ouroboros.governance.intake.sensors import vision_sense as vs


@pytest.fixture(autouse=True)
def trace(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith(("JARVIS_TURN_TRACE", "JARVIS_TURN_WATCHDOG"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.2")
    tt.reset_for_tests()
    vs.reset_for_tests()
    yield tmp_path / "turn-traces.jsonl"
    tt.reset_for_tests()
    vs.reset_for_tests()


def _lines(path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


async def _written(path, count: int = 1, limit: float = 5.0) -> List[Dict[str, Any]]:
    end = time.monotonic() + limit
    while len(_lines(path)) < count:
        assert time.monotonic() < end, "trace not written"
        await asyncio.sleep(0.02)
    return _lines(path)


# ------------------------------------------------------------------ the recorder
async def test_a_look_is_kept_on_its_turn_as_structure_and_read_back_by_the_traces_own_reader(trace):
    async with tt.turn("cmd-look", text="what's on my screen", utterance="utt-1"):
        tt.looked(caller="mind", profile="tainted_fields", reason="allowed", role="look", ms=812.34, ok=True)
        tt.looked(caller="mind", profile="tainted_fields", reason="allowed", role="look", ms=30, ok=False,
                  failure="timeout")
    (record,) = await _written(trace)
    assert record["utterance"] == "utt-1"
    first, second = record["looks"]
    assert first["caller"] == "mind" and first["profile"] == "tainted_fields" and first["reason"] == "allowed"
    assert first["ok"] is True and first["ms"] == 812.3 and "failure" not in first and first["at_ms"] >= 0
    assert second["ok"] is False and second["failure"] == "timeout"
    (read,) = tt.records(trace)
    assert read["utterance"] == "utt-1"
    assert [set(g) for g in read["looks"]] == [set(first), set(second)]
    assert set(read["looks"][0]) <= set(tt._LOOK_STRUCTURE)


async def test_a_failure_outside_the_closed_list_is_kept_as_error_never_as_its_text(trace):
    async with tt.turn("cmd-odd", text="look"):
        tt.looked(caller="mind", profile="p", reason="allowed", ok=False, failure="ConnectionResetError: secret")
    (record,) = await _written(trace)
    assert record["looks"][0]["failure"] == "error"
    assert "secret" not in json.dumps(record["looks"])


async def test_a_field_a_writer_adds_to_a_look_is_not_read_by_a_sense(trace):
    trace.write_text(json.dumps({"schema": "turn_trace.1", "turn_id": "t", "session": "r", "spans": [],
                                 "looks": [{"caller": "mind", "reason": "allowed", "ok": True,
                                            "words": "the screen said this"}]}) + "\n")
    (read,) = tt.records(trace)
    assert read["looks"] == [{"caller": "mind", "reason": "allowed", "ok": True}]


def test_a_look_outside_any_turn_is_not_kept_and_never_raises(trace):
    tt.looked(caller="mind", profile="p", reason="allowed", ok=True)
    assert _lines(trace) == []


def test_an_old_record_without_looks_or_utterance_still_reads(trace):
    trace.write_text(json.dumps({"schema": "turn_trace.1", "turn_id": "old", "session": "r",
                                 "spans": [{"name": "s", "start_ms": 0, "ms": 1, "status": "ok", "id": "1",
                                            "parent": ""}]}) + "\n")
    (read,) = tt.records(trace)
    assert read["looks"] == [] and read["utterance"] == "" and read["spans"][0]["name"] == "s"


async def test_a_turn_with_no_look_and_no_utterance_writes_neither_key(trace):
    async with tt.turn("cmd-plain", text="what time is it"):
        pass
    (record,) = await _written(trace)
    assert "looks" not in record and "utterance" not in record


# ------------------------------------------------------------------ the Mind's look point
def _mind(monkeypatch, *, status=200, body=None, raises=None, delay=0.0):
    from backend.vision import local_vision_client as lvc
    import aiohttp

    class Response:
        def __init__(self):
            self.status = status

        async def json(self):
            return body if body is not None else {"choices": [{"message": {"content": "A terminal."}}],
                                                  "model": "look-model"}

        async def text(self):
            return "server said no"

        async def __aenter__(self):
            if raises is not None:
                raise raises
            await asyncio.sleep(delay)
            return self

        async def __aexit__(self, *a):
            return False

    class Session:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def post(self, *a, **k):
            return Response()
    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    monkeypatch.setenv("JARVIS_LOCAL_VISION_ENABLED", "true")
    return lvc.LocalVisionClient(base_url="http://127.0.0.1:9", model="look-model", timeout_s=5.0)


async def _look(client):
    return await client.chat([{"role": "user", "content": "what's here"}], role="look", priority="foreground")


async def test_an_answered_look_is_kept_with_the_gates_answer_for_the_mind(trace, monkeypatch):
    monkeypatch.setattr("backend.core.secret_vault.frames_leave_unmasked", lambda images: "")
    client = _mind(monkeypatch, delay=0.03)
    async with tt.turn("cmd-a", text="what's on my screen"):
        answer = await _look(client)
    (record,) = await _written(trace)
    (look,) = record["looks"]
    assert answer.ok and look["ok"] is True and look["caller"] == "mind" and look["reason"] == "allowed"
    assert look["role"] == "look" and look["ms"] >= 20
    from backend.core import frame_gate
    assert look["profile"] == frame_gate.evaluate_frame_egress("mind", frame_gate.FrameFacts()).profile
    assert "A terminal" not in json.dumps(record["looks"])


async def test_a_withheld_look_is_kept_with_the_gates_reason_and_the_model_is_not_asked(trace, monkeypatch):
    monkeypatch.setattr("backend.core.secret_vault.frames_leave_unmasked", lambda images: "password field")
    client = _mind(monkeypatch, raises=AssertionError("the model was asked"))
    async with tt.turn("cmd-w", text="what's on my screen"):
        answer = await _look(client)
    (record,) = await _written(trace)
    (look,) = record["looks"]
    assert not answer.ok and answer.error.startswith("withheld")
    assert look["ok"] is False and look["failure"] == "withheld" and look["reason"] == "tainted_field_visible"
    assert "password" not in json.dumps(record["looks"])


@pytest.mark.parametrize("kind, failure", [
    ({"status": 503}, "http"),
    ({"raises": asyncio.TimeoutError()}, "timeout"),
    ({"raises": OSError("connection refused")}, "unreachable"),
    ({"raises": ValueError("bad json")}, "error"),
    ({"body": {"choices": [{"message": {"content": ""}}]}}, "empty_answer"),
    ({"body": {"choices": [{"message": {"content": "", "reasoning": "hmm"}}]}}, "reasoning_only"),
])
async def test_a_look_let_through_and_not_answered_is_kept_with_its_closed_failure(trace, monkeypatch, kind,
                                                                                 failure):
    monkeypatch.setattr("backend.core.secret_vault.frames_leave_unmasked", lambda images: "")
    client = _mind(monkeypatch, **kind)
    async with tt.turn("cmd-f", text="what's on my screen"):
        answer = await _look(client)
    (record,) = await _written(trace)
    (look,) = record["looks"]
    assert not answer.ok and look["ok"] is False and look["failure"] == failure and look["reason"] == "allowed"


async def test_a_look_outside_a_turn_still_answers(trace, monkeypatch):
    monkeypatch.setattr("backend.core.secret_vault.frames_leave_unmasked", lambda images: "")
    answer = await _look(_mind(monkeypatch))
    assert answer.ok and _lines(trace) == []


# ------------------------------------------------------------------ used or corrected, only where a signal exists
def _turn(*, looks, session="run-a", utterance="utt-1", spans=(), turn_id="cmd-1"):
    return {"turn_id": turn_id, "session": session, "utterance": utterance, "looks": list(looks),
            "spans": list(spans)}


def _lk(**kw):
    look = {"at_ms": 100.0, "caller": "mind", "profile": "tainted_fields", "reason": "allowed", "role": "look",
            "ms": 500.0, "ok": True}
    look.update(kw)
    return look


def test_a_look_with_no_signal_claims_nothing():
    (rec,) = vs.look_records([_turn(looks=[_lk()])], [])
    assert rec[vs.LOOK] == _lk() and rec["session"] == "run-a" and rec["turn_id"] == "cmd-1"
    assert "corrected" not in rec and "hands" not in rec


def test_a_look_on_words_the_hearing_ledger_holds_an_outcome_for_is_joined_by_the_words_id():
    outcomes = [{"turn": "utt-1", "outcome": "implicit_correction"}, {"turn": "utt-9", "outcome": "rejected_no"},
                {"outcome": "confirmed_yes"}]
    (rec,) = vs.look_records([_turn(looks=[_lk()])], outcomes)
    assert rec["corrected"] == ("implicit_correction",)
    (other,) = vs.look_records([_turn(looks=[_lk()], utterance="")], outcomes)
    assert "corrected" not in other                    # a turn with no words' id joins nothing


def test_only_a_hands_operation_after_the_look_says_how_it_was_used():
    before = {"name": "hands.op", "start_ms": 50.0, "status": "error"}
    after_ok = {"name": "hands.op", "start_ms": 200.0, "status": "ok"}
    after_bad = {"name": "hands.op", "start_ms": 300.0, "status": "error"}
    other = {"name": "vision.chat", "start_ms": 400.0, "status": "error"}
    (rec,) = vs.look_records([_turn(looks=[_lk()], spans=[before, other])], [])
    assert "hands" not in rec
    (rec,) = vs.look_records([_turn(looks=[_lk()], spans=[before, after_ok])], [])
    assert rec["hands"] == "ok"
    (rec,) = vs.look_records([_turn(looks=[_lk()], spans=[after_ok, after_bad])], [])
    assert rec["hands"] == "error"


def test_unreadable_turns_and_looks_are_skipped():
    assert vs.look_records([None, "x", {"looks": [None, "y"]}, {"looks": [_lk(at_ms="n/a")], "spans": [
        {"name": "hands.op", "start_ms": 0.0, "status": "error"}]}], [None, {"turn": ""}])[0]["hands"] == "error"


# ------------------------------------------------------------------ findings
SIGHT = {"enabled": True, "poll_interval_s": 60.0, "min_sessions": 2, "min_recurrence": 3, "max_proposals": 2,
         "refused": {"ax_unavailable": 1.0}, "shown": {"traceback": 3.0},
         "looks": {"withheld": {"ax_unavailable": 1.0, "policy_unreadable": 2.0},
                   "failed": {"timeout": 1.0, "empty_answer": 1.0},
                   "corrected": {"implicit_correction": 2.0}, "hands_failed": 1.0}}


def _over_runs(rec_of, n=3):
    return [dict(rec_of(), session=run) for run in ("run-a", "run-b") for _ in range(n)]


def _found(records):
    return {c.key: c for c in vs.clusters(records, SIGHT)}


def _rec(look, **kw):
    out = {vs.LOOK: look, "session": "run-a", "turn_id": "t"}
    out.update(kw)
    return out


def test_a_defect_withholding_recurring_across_runs_is_a_finding_by_its_reason_and_caller():
    found = _found(_over_runs(lambda: _rec(_lk(reason="policy_unreadable", ok=False, failure="withheld"))))
    (cluster,) = found.values()
    assert cluster.key == (vs.LOOK_WITHHELD, "policy_unreadable", "mind") and cluster.recurrence == 6
    assert "withheld (policy_unreadable)" in vs.describe(cluster) and "as mind" in vs.describe(cluster)


def test_a_right_withholding_weighs_nothing():
    assert _found(_over_runs(lambda: _rec(_lk(reason="tainted_field_visible", ok=False,
                                              failure="withheld")))) == {}


def test_a_look_let_through_and_never_answered_is_a_finding_by_its_failure_and_role():
    (cluster,) = _found(_over_runs(lambda: _rec(_lk(ok=False, failure="timeout")))).values()
    assert cluster.key == (vs.LOOK_FAILED, "timeout", "look")
    assert "never answered (timeout)" in vs.describe(cluster)
    assert _found(_over_runs(lambda: _rec(_lk(ok=False, failure="http")))) == {}   # not weighed by the policy


def test_a_look_on_a_turn_the_user_had_to_correct_is_a_finding():
    (cluster,) = _found(_over_runs(lambda: _rec(_lk(), corrected=("implicit_correction",
                                                                  "implicit_correction")))).values()
    assert cluster.key == (vs.LOOK_CORRECTED, "implicit_correction", "look") and cluster.recurrence == 6
    assert "had to correct (implicit correction)" in vs.describe(cluster)
    assert _found(_over_runs(lambda: _rec(_lk(), corrected=("confirmed_yes",)))) == {}


def test_a_look_followed_by_a_failed_hands_operation_is_a_finding():
    (cluster,) = _found(_over_runs(lambda: _rec(_lk(role=""), hands="error"))).values()
    assert cluster.key == (vs.LOOK_HANDS_FAILED, "hands.op", "-")
    assert vs.describe(cluster).startswith("sight: a look followed by a hands operation that failed")
    assert _found(_over_runs(lambda: _rec(_lk(), hands="ok"))) == {}


def test_a_withheld_look_is_never_also_counted_as_failed_corrected_or_used():
    found = _found(_over_runs(lambda: _rec(_lk(reason="ax_unavailable", ok=False, failure="timeout"),
                                           corrected=("implicit_correction",), hands="error")))
    assert list(found) == [(vs.LOOK_WITHHELD, "ax_unavailable", "mind")]


def test_an_answered_look_with_no_signal_and_a_look_of_no_run_count_for_nothing():
    assert _found(_over_runs(lambda: _rec(_lk()))) == {}
    assert _found([_rec(_lk(ok=False, failure="timeout"), session="")] * 9) == {}


def test_looks_and_observations_cluster_side_by_side():
    obs = {"at": time.time(), "session": "run-a", "allowed": False, "reason": "ax_unavailable",
           "bundle_id": "com.apple.Terminal"}
    found = _found(_over_runs(lambda: dict(obs)) + _over_runs(lambda: _rec(_lk(ok=False, failure="timeout"))))
    assert set(found) == {(vs.REFUSED, "ax_unavailable", "com.apple.Terminal"), (vs.LOOK_FAILED, "timeout", "look")}


# ------------------------------------------------------------------ the policy
def test_the_shipped_policy_weighs_looks_in_each_signals_own_vocabulary():
    from backend.voice import hearing_outcomes
    from backend.vision import observation_ledger
    looks = vs.policy()["looks"]
    assert set(looks["withheld"]) <= set(observation_ledger.reasons()) - {"allowed"}
    assert set(looks["failed"]) <= set(tt.LOOK_FAILURES) - {"withheld"}
    assert set(looks["corrected"]) <= set(hearing_outcomes.TIER_A) | {hearing_outcomes.IMPLICIT_CORRECTION}
    assert looks["hands_failed"] > 0


def _declared(monkeypatch, change):
    real = policy_file.section

    def section(name, *a, **k):
        found = real(name, *a, **k)
        if name != "vision_sense":
            return found
        found = json.loads(json.dumps(found))
        change(found["looks"])
        return found
    monkeypatch.setattr(policy_file, "section", section)


@pytest.mark.parametrize("change", [
    lambda d: d["withheld"].update(allowed=1.0),
    lambda d: d["withheld"].update(nonsense=1.0),
    lambda d: d["failed"].update(withheld=1.0),
    lambda d: d["failed"].update(timeout=0),
    lambda d: d["corrected"].update(substitution=1.0),
    lambda d: d.update(hands_failed=0),
    lambda d: d.update(hands_failed=True),
    lambda d: d.pop("hands_failed"),
    lambda d: d.pop("failed"),
    lambda d: d.clear(),
])
def test_looks_outside_their_vocabulary_or_unweighed_find_nothing(monkeypatch, change):
    _declared(monkeypatch, change)
    assert vs.policy() is None


def test_a_policy_with_no_looks_finds_nothing(monkeypatch):
    real = policy_file.section

    def section(name, *a, **k):
        found = dict(real(name, *a, **k))
        if name == "vision_sense":
            found.pop("looks")
        return found
    monkeypatch.setattr(policy_file, "section", section)
    assert vs.policy() is None


# ------------------------------------------------------------------ end to end: the sense reads both ledgers
def test_the_sense_reads_the_looks_of_the_trace_and_joins_the_hearing_ledger(trace, monkeypatch, tmp_path):
    from backend.vision import observation_ledger
    from backend.voice import hearing_outcomes
    monkeypatch.setattr(observation_ledger, "records", lambda *a, **k: [])
    monkeypatch.setattr(hearing_outcomes, "records", lambda *a, **k: [{"turn": "utt-1",
                                                                       "outcome": "implicit_correction"}])
    trace.write_text("\n".join(json.dumps({"schema": "turn_trace.1", "turn_id": f"cmd-{i}", "session": run,
                                           "utterance": "utt-1", "spans": [], "looks": [_lk()]})
                               for i, run in enumerate(["run-a", "run-a", "run-b", "run-b"])) + "\n")
    sense = vs.VisionSense()
    records = sense.read()
    assert len(records) == 4 and all(r["corrected"] == ("implicit_correction",) for r in records)
    found = dict(SIGHT, min_recurrence=2)
    (cluster,) = sense.clusters(records, found)
    assert cluster.key == (vs.LOOK_CORRECTED, "implicit_correction", "look") and len(cluster.sessions) == 2


# ------------------------------------------------------------------ the recorder's edges
async def test_a_looks_time_is_never_negative_and_defaults_to_none_taken(trace):
    async with tt.turn("cmd-ms", text="look"):
        tt.looked(caller="mind", profile="p", reason="allowed", ok=True)
        tt.looked(caller="mind", profile="p", reason="allowed", ms=-5, ok=True)
        tt.looked(caller="mind", profile="p", reason="allowed", ms=0.44, ok=True)
    (record,) = await _written(trace)
    assert [g["ms"] for g in record["looks"]] == [0.0, 0.0, 0.4]


async def test_a_look_is_also_an_event_of_the_turns_root_span(trace):
    async with tt.turn("cmd-ev", text="look"):
        tt.looked(caller="mind", profile="p", reason="ax_unavailable", role="look", ok=False, failure="withheld")
        events = [e for e in tt._current().span.events if e.name == "looked"]
    (event,) = events
    assert event.attributes["reason"] == "ax_unavailable" and event.attributes["failure"] == "withheld"
    assert all(isinstance(v, str) for v in event.attributes.values())


async def test_the_rest_of_a_turns_record_is_as_it_was(trace):
    async with tt.turn("cmd-rest", text="x" * 250):
        tt.reply_closed(reason="length", unsaid="and then")
    async with tt.turn("cmd-none", text="short"):
        pass
    first, second = await _written(trace, 2)
    assert len(first["text"]) == 200 and first["closed"][0]["reason"] == "length"
    assert "closed" not in second
    trace.write_text(json.dumps({"turn_id": "t", "session": "r", "outcome": "done", "spans": []}) + "\n")
    assert tt.records(trace)[0]["outcome"] == "done"


async def test_a_withheld_look_took_no_model_time(trace, monkeypatch):
    monkeypatch.setattr("backend.core.secret_vault.frames_leave_unmasked", lambda images: "password field")
    client = _mind(monkeypatch)
    async with tt.turn("cmd-w0", text="look"):
        await _look(client)
    (record,) = await _written(trace)
    assert record["looks"][0]["ms"] == 0.0


def test_an_answered_look_is_never_counted_failed_whatever_else_it_carries():
    assert _found(_over_runs(lambda: _rec(_lk(ok=True, failure="timeout")))) == {}


def test_a_look_of_no_time_counts_every_hands_operation_of_its_turn():
    (rec,) = vs.look_records([_turn(looks=[{k: v for k, v in _lk().items() if k != "at_ms"}],
                                    spans=[{"name": "hands.op", "start_ms": 0.0, "status": "error"}])], [])
    assert rec["hands"] == "error"


@pytest.mark.parametrize("change, why", [
    (lambda found: found.update(looks=["x"]), "vision_sense.looks is not a mapping"),
    (lambda found: found["looks"].update(hands_failed=-1), "vision_sense.looks.hands_failed"),
    (lambda found: found["looks"]["withheld"].update(x=1.0), "vision_sense.looks.withheld names"),
    (lambda found: found["looks"]["failed"].update(x=1.0), "vision_sense.looks.failed names"),
    (lambda found: found["looks"]["corrected"].update(x=1.0), "vision_sense.looks.corrected names"),
])
def test_a_looks_policy_that_does_not_hold_says_which_part(monkeypatch, caplog, change, why):
    real = policy_file.section

    def section(name, *a, **k):
        found = real(name, *a, **k)
        if name != "vision_sense":
            return found
        found = json.loads(json.dumps(found))
        change(found)
        return found
    monkeypatch.setattr(policy_file, "section", section)
    with caplog.at_level("WARNING"):
        assert vs.policy() is None
    assert why in caplog.text
