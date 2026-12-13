"""Each sense says its part of a spoken turn the moment the turn settles (cockpit spec 18.1, slice 4b).

* a sense's part is declared in the policy (``sense_turns.senses``): its stages (a name ending in "."
  is a family) or a milestone, and its words -- no per-sense table in code;
* its time is the span its stages cover (nested stages count once), or when the turn reached its milestone;
* "usually ..." is said only when the turn is slow against the sense's OWN history, per app when
  enough turns acted in it, else over every turn; the turn itself is never its own history;
* one ``sense.turn`` per sense with a line, in ``senses.declared`` order, under the SENSE's name,
  referring to the turn (``refs: [v-N]``) and saying how many lines the turn has (``of``);
* structure only: the words never reach a line.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import event_spine as es, policy_file
from backend.core.ouroboros.governance import sense_baseline as sb
from backend.core.ouroboros.governance import sense_turns as st

POLICY = {
    **policy_file.section("event_spine"),
    "max_events": 500, "max_age_s": 3600, "segment_events": 100, "queue_max": 256, "batch_max": 32,
    "lock_timeout_s": 0.3, "say_max_chars": 120, "event_max_bytes": 4096, "id_block": 4,
    "poll_min_s": 0.01, "poll_max_s": 0.05, "read_max": 500, "op_refs_max": 3, "turn_refs_max": 3,
    "reserve": {"kernel": ["finding", "turn"], "ov": ["finding", "op"]},
}
SECTION = {
    "enabled": True, "slow_factor": 2.0, "slow_excess_s": 0.5, "baseline_min_samples": 3, "recent_turns": 50,
    "senses": {"hands": {"stages": ["hands.", "app."], "says": "worked in {t}"},
               "sight": {"stages": ["screen.capture"], "says": "looked in {t}"},
               "body": {"milestone": "first_sound", "says": "first sound at {t}"}},
}
SECRET = "the vault code is swordfish"


def stage(name: str, start: Any, ms: Any, parent: Any = None) -> Dict[str, Any]:
    return {"name": name, "start_ms": start, "ms": ms, "status": "ok", "id": name, "parent": parent}


def turn(ref: str = "v-9", *, sight_ms: float = 400.0, app: str = "Calendar", **extra: Any) -> Dict[str, Any]:
    out = {"ref": ref, "stages": [stage("hands.op", 100, 300), stage("app.launch_or_activate", 150, 100, "hands.op"),
                                  stage("screen.capture", 500, sight_ms), stage("intent_classify", 0, 50)],
           "milestones": {"first_sound": 1500.0, "done": 2000.0},
           "acts": [{"action": "open_app", "ok": True, "continues": False, "app": app}] if app else [],
           "utterance": SECRET}
    out.update(extra)
    return out


@pytest.fixture
def found(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: SECTION if name == st.SECTION else {})
    from backend.core.ouroboros.governance import sense_registry
    monkeypatch.setattr(sense_registry, "declared_ids", lambda: ("hearing", "body", "sight", "promise", "hands"))
    st._said.clear()
    held = st.policy()
    assert held is not None
    return held


# -- the policy -------------------------------------------------------------------------------------

def test_the_shipped_policy_holds_and_names_only_declared_senses():
    st._said.clear()
    held = st.policy()
    assert held is not None and held.enabled
    from backend.core.ouroboros.governance import sense_registry
    assert set(held.senses) <= set(sense_registry.declared_ids())


@pytest.mark.parametrize("change", [
    {"enabled": "yes"}, {"slow_factor": 1.0}, {"slow_excess_s": -1}, {"baseline_min_samples": 1},
    {"recent_turns": 2}, {"senses": {}}, {"senses": {"x": "stages"}},
    {"senses": {"x": {"stages": ["a"], "milestone": "m", "says": "in {t}"}}},
    {"senses": {"x": {"says": "in {t}"}}},
    {"senses": {"x": {"stages": ["a"], "says": "no time"}}},
    {"senses": {"x": {"stages": ["a"], "says": "{t} and {t}"}}},
    {"senses": {"x": {"stages": ["a"], "says": "{t} {other}"}}},
    {"senses": {"x": {"stages": ["a"], "says": "{t}"}}},
])
def test_a_section_that_does_not_hold_is_none_said_once(monkeypatch, caplog, change):
    monkeypatch.setattr(policy_file, "section", lambda name: {**SECTION, **change})
    st._said.clear()
    assert st.policy() is None and st.policy() is None
    assert sum("does not hold" in r.getMessage() for r in caplog.records) == 1


def test_a_missing_key_is_none(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {k: v for k, v in SECTION.items() if k != "recent_turns"})
    st._said.clear()
    assert st.policy() is None


# -- a sense's part of one turn ----------------------------------------------------------------------

def test_a_stage_is_the_senses_by_name_or_by_family():
    assert st.owns("hands.op", ("hands.",)) and st.owns("voice_gate", ("voice_gate",))
    assert not st.owns("hands", ("hands.",)) and not st.owns("voice_gate_x", ("voice_gate",))
    assert not st.owns("xhands.op", ("hands.",)) and not st.owns(None, ("hands.",))


def test_the_time_is_the_span_the_stages_cover_and_nested_count_once(found):
    hands, sight, body = (found.senses[s] for s in ("hands", "sight", "body"))
    assert st.took_ms(turn(), hands) == 300.0              # hands.op 100-400 holds app.* 150-250
    assert st.took_ms(turn(), sight) == 400.0
    assert st.took_ms(turn(), body) == 1500.0               # the milestone, when reached
    assert st.took_ms({"stages": [], "milestones": {}}, hands) is None
    assert st.took_ms({"milestones": {"first_sound": True}}, body) is None       # not a number
    assert st.took_ms({"stages": [stage("hands.x", None, 5), stage("hands.y", 0, "slow")]}, hands) is None
    for bad in (-5, float("nan"), float("inf")):                            # no time a stage could have taken
        assert st.took_ms({"milestones": {"first_sound": bad}}, body) is None


def test_the_ledger_shape_is_read_like_the_spine_shape(found):
    ledger = {"spans": turn()["stages"]}                     # turn_trace.structure says "spans"
    assert st.took_ms(ledger, found.senses["hands"]) == 300.0
    assert st.stages_of({"stages": ["junk", stage("a", 0, 1)]}) == [stage("a", 0, 1)]


def test_the_app_is_the_first_action_that_names_one():
    acts = [{"action": "look_at_screen", "ok": True}, {"action": "open_app", "app": "Notes"}, {"app": "Mail"}]
    assert st.context({"acts": acts}) == "Notes"
    assert st.context({"acts": [{"app": "  "}, "junk"]}) == "" and st.context({}) == ""


def test_usual_is_learned_per_app_and_over_every_turn(found):
    history = [turn(f"v-{i}", sight_ms=400.0) for i in range(3)] + [turn(f"w-{i}", sight_ms=900.0, app="") for i in range(3)]
    usual = st.learned(history, found.senses["sight"], 3)
    assert usual["Calendar"].median == 400.0 and usual["Calendar"].n == 3
    assert usual[""].n == 6 and set(usual) == {"Calendar", ""}


def test_a_line_says_usually_only_when_the_turn_is_slow_against_its_own_history(found):
    sight, rule = found.senses["sight"], found.rule
    history = [turn(f"v-{i}", sight_ms=400.0) for i in range(3)]
    usual = st.learned(history, sight, 3)
    assert st.line(turn(sight_ms=500.0), sight, usual, rule) == (st.SAID, "looked in 0.5s", False)
    assert st.line(turn(sight_ms=2300.0), sight, usual, rule) == (st.SAID, "looked in 2.3s (usually 0.4s in Calendar)", True)
    other_app = turn(sight_ms=2300.0, app="Mail")                # no usual for Mail: the turns' own
    assert st.line(other_app, sight, usual, rule) == (st.SAID, "looked in 2.3s (usually 0.4s)", True)
    assert st.line(turn(sight_ms=2300.0), sight, {}, rule) == (st.SAID, "looked in 2.3s", False)   # no history yet
    assert st.line({"stages": []}, sight, usual, rule) == (st.OK, "", False)


def test_twice_as_slow_but_under_the_excess_is_no_surprise(found):
    sight = found.senses["sight"]
    usual = {"": sb.Usual(median=100.0, mad=1.0, n=9)}
    assert st.line(turn(sight_ms=500.0, app=""), sight, usual, found.rule)[2] is False      # 0.4s over: under 0.5s
    assert st.line(turn(sight_ms=700.0, app=""), sight, usual, found.rule)[2] is True


# -- the lines of a settled turn ----------------------------------------------------------------------

def test_one_line_per_declared_sense_in_declared_order_under_its_own_name(found):
    said = st.lines("v-9", turn(), [], found)
    assert [e["who"] for e in said] == ["body", "sight", "hands"]          # senses.declared order
    assert all(e["kind"] == st.KIND and e["refs"] == ["v-9"] and e["data"]["of"] == 3 for e in said)
    assert [e["data"]["state"] for e in said] == [st.SAID] * 3
    quiet = st.lines("v-9", {"stages": [], "milestones": {}}, [], found)
    assert [(e["say"], e["data"]["state"]) for e in quiet] == [(st.OK, st.OK)] * 3
    assert SECRET not in repr(said)


def test_the_turn_is_never_its_own_history_and_history_is_bounded(found):
    slow = turn("v-9", sight_ms=5000.0)
    fast = [turn(f"v-{i}", sight_ms=100.0) for i in range(2)]
    sight = [e for e in st.lines("v-9", slow, fast + [slow], found) if e["who"] == "sight"][0]
    assert sight["data"]["surprise"] is False                               # 2 earlier turns: under the 3 a usual needs
    sight = [e for e in st.lines("v-9", slow, fast + [turn("v-2", sight_ms=100.0)], found) if e["who"] == "sight"][0]
    assert sight["data"]["surprise"] is True                                # a third earlier turn: now it is
    bounded = st.Policy(found.enabled, found.rule, 3, found.senses)
    old = [turn(f"v-{i}", sight_ms=100.0) for i in range(5)]
    new = [turn(f"v-{i + 5}", sight_ms=5000.0) for i in range(3)]
    sight = [e for e in st.lines("v-9", slow, old + new, bounded) if e["who"] == "sight"][0]
    assert sight["data"]["surprise"] is False                               # only the newest 3 count


def test_handle_says_lines_only_for_settled_turns_with_an_id(found):
    sent: List[Dict[str, Any]] = []

    def publish(kind, say, **fields):
        sent.append({"kind": kind, "say": say, **fields})
        return True
    events = [{"kind": "turn.opened", "id": "v-8"}, {"kind": "turn.settled", "data": turn()},
              {"kind": "turn.settled", "id": "v-9", "data": turn()}]
    assert st.handle(events, history=lambda: [], publish=publish) == 3
    assert {e["refs"][0] for e in sent} == {"v-9"} and {e["who"] for e in sent} == {"body", "sight", "hands"}


def test_handle_reads_nothing_when_no_turn_settled_or_lines_are_off(found, monkeypatch):
    reads: List[int] = []
    assert st.handle([{"kind": "op.started"}], history=lambda: reads.append(1) or [], publish=None) == 0
    off = {**SECTION, "enabled": False}
    monkeypatch.setattr(policy_file, "section", lambda name: off)
    assert st.handle([{"kind": "turn.settled", "id": "v-9"}], history=lambda: reads.append(1) or []) == 0
    assert reads == []


def test_handle_never_raises(found):
    def broken():
        raise OSError("unreadable")
    assert st.handle([{"kind": "turn.settled", "id": "v-9", "data": turn()}], history=broken) == 0


# -- on the real spine ---------------------------------------------------------------------------------

def test_a_sense_turn_refers_to_its_turn_and_carries_no_id(monkeypatch, tmp_path):
    s = es.parse(POLICY)
    monkeypatch.setattr(es, "settings", lambda: s)
    monkeypatch.setattr(es, "directory", lambda: tmp_path)
    es.reset_for_tests()
    try:
        spine = es.attach("ov")
        assert spine is not None
        assert es.publish(st.KIND, "looked in 0.4s", who="sight", refs=["v-9"], data={"state": st.SAID})
        assert not es.publish(st.KIND, "looked", id="v-9")                   # a sense line names no turn as its own
        assert spine.flush(5)
        (event,) = [e for e in es.read().events if e["kind"] == st.KIND]
        assert event["who"] == "sight" and event["refs"] == ["v-9"] and "id" not in event
    finally:
        es.reset_for_tests()


def test_the_reader_says_each_senses_line_when_a_turn_settles(monkeypatch, tmp_path, found):
    s = es.parse(POLICY)
    monkeypatch.setattr(es, "settings", lambda: s)
    monkeypatch.setattr(es, "directory", lambda: tmp_path)
    from backend.core import turn_trace
    monkeypatch.setattr(turn_trace, "records", lambda path=None: [])
    es.reset_for_tests()
    reader = st.SenseTurns()
    try:
        spine = es.attach("kernel")
        assert spine is not None
        es.publish("turn.settled", "turn answered in 2.0s", id="v-1", data={"stages": [], "milestones": {}})
        assert spine.flush(5)
        asyncio.run(reader.start())                                         # from where the ring stands: v-1 is past
        es.publish("turn.settled", "turn answered in 2.0s", id="v-2", data=turn("v-2"))
        assert spine.flush(5)
        end, lines = time.monotonic() + 5, []
        while len(lines) < 3 and time.monotonic() < end:
            lines = [e for e in es.read().events if e["kind"] == st.KIND]
            time.sleep(0.02)
        assert [(e["who"], e["refs"]) for e in lines] == [("body", ["v-2"]), ("sight", ["v-2"]), ("hands", ["v-2"])]
    finally:
        reader.stop()
        assert reader._follower is None                                     # let go: a later start opens afresh
        reader.stop()                                                       # twice: nothing more to stop
        es.reset_for_tests()


def test_no_spine_or_no_policy_starts_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(es, "settings", lambda: None)
    reader = st.SenseTurns()
    asyncio.run(reader.start())
    assert reader._follower is None
    s = es.parse(POLICY)
    monkeypatch.setattr(es, "settings", lambda: s)
    monkeypatch.setattr(es, "directory", lambda: tmp_path)
    monkeypatch.setattr(policy_file, "section", lambda name: {})           # a spine, but no lines declared
    st._said.clear()
    asyncio.run(reader.start())
    try:
        assert reader._follower is None
    finally:
        reader.stop()


def test_the_intake_layer_holds_the_reader_with_its_sensors():
    src = Path(__file__).resolve().parents[2].joinpath(
        "backend/core/ouroboros/governance/intake/intake_layer_service.py").read_text()
    assert "self._sensors.append(SenseTurns())" in src
