"""intake/sensors/sense_sensor.py -- the one engine for what a sense shows to be systematic.

A sense is a declaration (``Sense``); the engine reads its ledger off the
loop, clusters by structure, gates on separate runs and recurrence, and --
only when ``senses.mode`` lets it -- proposes through the one route. These
drive the engine with a stand-in sense; ``test_mishearing_sensor.py`` drives
the first real one.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any, Dict, List, Mapping, Optional, Sequence

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance.autonomy import proposal_inbox
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss


def row(session: str, what: str = "slow", weight: float = 1.0) -> Dict[str, Any]:
    return {"session": session, "what": what, "weight": weight}


def by_what(record: Mapping[str, Any]):
    yield ((record.get("what"),), record.get("weight", 0.0), None)


class StandIn(ss.Sense):
    name, source = "body", "body_sense"

    def __init__(self, records: Sequence[Any], *, found: Optional[Dict[str, Any]] = None) -> None:
        self.records, self.read_on, self.after_saw, self.proposal_on = list(records), [], [], []
        self.found = {"enabled": True, "poll_interval_s": 0.01, "max_proposals": 2,
                      "min_sessions": 2, "min_recurrence": 2} if found is None else found

    def policy(self):
        return self.found

    def read(self):
        self.read_on.append(threading.current_thread())
        return self.records

    def clusters(self, records, found):
        return ss.clustered(records, by_what, min_sessions=found["min_sessions"],
                            min_recurrence=found["min_recurrence"])

    def proposal(self, cluster, found):
        self.proposal_on.append(threading.current_thread())
        if cluster.key == ("private",):
            return None
        return {"target": f"tests/body/test_{cluster.fingerprint}.py", "key": cluster.key}

    def envelope(self, proposal, repo):
        return {"repo": repo, **proposal}

    def after(self, records):
        self.after_saw.append(len(records))


@pytest.fixture(autouse=True)
def _mode(monkeypatch):
    held = {"mode": "propose"}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(held) if n == "senses" else real(n, *a, **k))
    ss._SAID.clear()
    yield held
    ss._SAID.clear()


@pytest.fixture
def routed(monkeypatch):
    seen: List[Dict[str, Any]] = []

    async def route(*, router, repo_root, proposal, envelope_factory):
        seen.append({"proposal": proposal, "envelope": envelope_factory(), "router": router, "root": repo_root})
        return "inboxed"
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    return seen


def sensor(sense: ss.Sense) -> ss.SenseSensor:
    return ss.SenseSensor(sense, router="the-router", repo="jarvis", project_root="/repo")


SYSTEMATIC = [row("s1"), row("s2"), row("s2", "stall", 3.0), row("s3", "stall", 3.0)]


# -- clustering -------------------------------------------------------------------------------------

def test_what_recurs_across_runs_is_a_cluster_ranked_by_weight():
    found = ss.clustered(SYSTEMATIC, by_what, min_sessions=2, min_recurrence=2)
    assert [(c.key, c.recurrence, len(c.sessions), c.weight) for c in found] == [(("stall",), 2, 2, 6.0),
                                                                                (("slow",), 2, 2, 2.0)]
    assert found[0].rank == 6.0 and len(found[0].fingerprint) == 12 and found[0].records == SYSTEMATIC[2:]


def test_one_run_or_too_few_times_or_no_weight_is_no_cluster():
    assert ss.clustered([row("s1"), row("s1")], by_what, min_sessions=2, min_recurrence=2) == []
    assert ss.clustered([row("s1"), row("s2")], by_what, min_sessions=2, min_recurrence=3) == []
    assert ss.clustered([row("s1", weight=0.0), row("s2", weight=-1.0)], by_what, min_sessions=1, min_recurrence=1) == []
    assert len(ss.clustered(["junk", None, row("s1"), row("s2")], by_what, min_sessions=2, min_recurrence=2)) == 1


def test_equal_ranks_are_ordered_by_fingerprint_so_a_pass_is_repeatable():
    rows = [row("s1", "a"), row("s2", "a"), row("s1", "b"), row("s2", "b")]
    first = [c.key for c in ss.clustered(rows, by_what, min_sessions=2, min_recurrence=2)]
    assert first == [c.key for c in ss.clustered(list(reversed(rows)), by_what, min_sessions=2, min_recurrence=2)]


def test_a_cluster_class_of_the_senses_own_keeps_what_entries_carry():
    class Kept(ss.SenseCluster):
        def carry(self, carried):
            self.__dict__.setdefault("seen", []).append(carried)

    def carrying(record):
        yield (("k",), 1.0, record["session"])
    [c] = ss.clustered([row("s1"), row("s2")], carrying, min_sessions=2, min_recurrence=2, make=Kept)
    assert isinstance(c, Kept) and c.seen == ["s1", "s2"]


def test_the_score_is_half_at_the_floor_and_one_without_a_floor():
    assert ss.saturating_score(2.0, 2.0) == 0.5 and ss.saturating_score(6.0, 2.0) == 0.75
    assert ss.saturating_score(3.0, 0.0) == 1.0


# -- the mode ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("declared, is_mode, routes", [("observe", "observe", False), ("propose", "propose", True),
                                                       ("act", "propose", True), (" Act ", "propose", True),
                                                       ("", "observe", False), ("everything", "observe", False)])
def test_the_mode_is_the_policys_and_anything_else_observes(_mode, declared, is_mode, routes):
    _mode["mode"] = declared
    assert ss.mode() == is_mode and ss.proposes(ss.mode()) is routes


def test_an_unreadable_policy_observes_and_says_so_once(monkeypatch, caplog):
    def unreadable(name, *a, **k):
        raise RuntimeError("no policy")
    monkeypatch.setattr(policy_file, "section", unreadable)
    with caplog.at_level("WARNING", logger=ss.logger.name):
        assert ss.mode() == ss.OBSERVE and ss.mode() == ss.OBSERVE
    assert len([r for r in caplog.records if "observing only" in r.getMessage()]) == 1


# -- the act lock (North Star 1: act is locked behind Item 6) ----------------------------------------

@pytest.mark.parametrize("declared, owner_scope, in_force", [
    ("observe", False, "observe"), ("observe", True, "observe"),
    ("propose", False, "propose"), ("propose", True, "propose"),
    ("act", False, "propose"), ("act", True, "act"),
    (" Act ", False, "propose"), (" Act ", True, "act"),
])
def test_act_is_in_force_only_with_a_verified_owner_scope(declared, owner_scope, in_force):
    assert ss.mode_in_force(declared, owner_scope) == in_force


def test_the_seam_is_given_no_scope_and_only_true_is_one():
    import inspect
    seam = inspect.signature(ss.mode_in_force).parameters["owner_scope"]
    assert seam.default is ss.NO_OWNER_SCOPE and ss.NO_OWNER_SCOPE is False
    assert ss.mode_in_force("act") == ss.PROPOSE                           # nothing passed: no scope
    for not_verified in (None, 0, 1, "yes", "verified", [True], {"scope": "tests"}, object()):
        assert ss.mode_in_force("act", not_verified) == ss.PROPOSE         # type: ignore[arg-type]


def test_nothing_in_the_engine_passes_a_scope_through_the_seam_yet():
    import ast
    from pathlib import Path
    tree = ast.parse(Path(ss.__file__).read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "mode_in_force"]
    assert len(calls) == 2 and all(len(c.args) == 1 and not c.keywords for c in calls)   # mode() and capped()


@pytest.mark.parametrize("owner_scope", [False, True])
@pytest.mark.parametrize("unreadable", [None, "", "everything", "actt", "act now", "ac", True, 1, 2.0, b"act",
                                        ["act"], ("act",), {"mode": "act"}])
def test_a_value_that_is_not_a_mode_is_observe_whatever_the_scope(unreadable, owner_scope):
    assert ss.mode_in_force(unreadable, owner_scope) == ss.OBSERVE


def test_a_declared_act_is_capped_at_propose_and_said_once(_mode, caplog):
    _mode["mode"] = "act"
    with caplog.at_level("WARNING", logger=ss.logger.name):
        assert (ss.mode(), ss.mode(), ss.declared_mode()) == (ss.PROPOSE, ss.PROPOSE, ss.ACT)
    assert [r.getMessage() for r in caplog.records] == [f"[SenseSensor] senses.mode: {ss.ACT_CAPPED}"]
    assert ss.capped() == ss.ACT_CAPPED and "capped at propose" in ss.ACT_CAPPED and "owner scope" in ss.ACT_CAPPED
    for declared in ("observe", "propose", "everything", ""):
        _mode["mode"] = declared
        assert ss.capped() == ""                                           # nothing caps what is not act


def test_a_policy_that_cannot_be_read_declares_nothing_and_caps_nothing(monkeypatch):
    def unreadable(name, *a, **k):
        raise RuntimeError("no policy")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert ss.declared_mode() is None and ss.capped() == "" and ss.mode() == ss.OBSERVE


def test_a_sensor_under_a_declared_act_proposes_and_reports_propose(_mode, routed):
    _mode["mode"] = "act"
    s = sensor(StandIn(SYSTEMATIC))
    assert s.status()["mode"] == ss.PROPOSE
    assert asyncio.run(s.scan_once()) == ["inboxed", "inboxed"]
    assert s.last_mode == ss.PROPOSE and s.status()["mode"] == ss.PROPOSE


def test_slash_senses_says_the_mode_in_force_and_that_act_is_capped(_mode):
    from backend.core.ouroboros.governance import senses_repl
    _mode["mode"] = "act"
    said = senses_repl.dispatch_senses_command("/senses")
    assert said.ok and said.text.splitlines()[0] == f"senses: mode propose ({ss.ACT_CAPPED})"
    _mode["mode"] = "propose"
    assert senses_repl.dispatch_senses_command("/senses").text.splitlines()[0] == "senses: mode propose"
    drawn = senses_repl.render([], "propose", findings=False, now=0.0, capped="why it is capped")
    assert drawn.splitlines()[0] == "senses: mode propose (why it is capped)"
    assert senses_repl.render([], "observe", findings=False, now=0.0).splitlines()[0] == (
        "senses: mode observe (findings are reported; nothing is proposed)")


# -- a pass -----------------------------------------------------------------------------------------

def test_observe_reports_what_it_found_and_proposes_nothing(_mode, routed, caplog):
    _mode["mode"] = "observe"
    sense = StandIn(SYSTEMATIC)
    s = sensor(sense)
    with caplog.at_level("INFO", logger=ss.logger.name):
        assert asyncio.run(s.scan_once()) == []
    assert routed == [] and sense.proposal_on == [] and s.proposed == {}
    assert [(f["sense"], f["recurrence"], f["sessions"]) for f in s.findings] == [("body", 2, 2), ("body", 2, 2)]
    assert s.last_mode == "observe" and sense.after_saw == [4]            # the ledger is still owed its after-pass
    assert len([r for r in caplog.records if "observed (observe, not proposed)" in r.getMessage()]) == 2


def test_propose_routes_each_cluster_through_the_one_route_best_first(routed):
    sense = StandIn(SYSTEMATIC)
    s = sensor(sense)
    assert asyncio.run(s.scan_once()) == ["inboxed", "inboxed"]
    assert [r["proposal"]["key"] for r in routed] == [("stall",), ("slow",)]
    assert routed[0]["envelope"]["repo"] == "jarvis" and routed[0]["router"] == "the-router"
    assert str(routed[0]["root"]) == "/repo" and set(s.proposed.values()) == {"inboxed"} and len(s.proposed) == 2


def test_a_pass_is_capped_and_a_cluster_that_may_not_be_proposed_does_not_use_the_cap(routed):
    rows = SYSTEMATIC + [row("s1", "private", 9.0), row("s2", "private", 9.0), row("s1", "third"), row("s2", "third")]
    sense = StandIn(rows, found={"enabled": True, "poll_interval_s": 1, "max_proposals": 2,
                                 "min_sessions": 2, "min_recurrence": 2})
    assert asyncio.run(sensor(sense).scan_once()) == ["inboxed", "inboxed"]
    assert ("private",) not in [r["proposal"]["key"] for r in routed] and len(routed) == 2


def test_the_ledger_and_the_proposal_are_read_off_the_loop(routed):
    sense = StandIn(SYSTEMATIC)

    async def go():
        await sensor(sense).scan_once()
        return threading.current_thread()
    loop_thread = asyncio.run(go())
    assert sense.read_on and all(t is not loop_thread for t in sense.read_on + sense.proposal_on)


@pytest.mark.parametrize("found", [None, {"enabled": False, "poll_interval_s": 1, "max_proposals": 2}])
def test_a_sense_without_a_policy_or_switched_off_does_nothing(routed, found):
    sense = StandIn(SYSTEMATIC, found=found)
    sense.found = found
    assert asyncio.run(sensor(sense).scan_once()) == [] and sense.read_on == [] and routed == []


def test_an_unreadable_ledger_is_a_pass_that_learned_nothing(routed):
    sense = StandIn(SYSTEMATIC)
    sense.read = lambda: (_ for _ in ()).throw(OSError("unreadable"))    # type: ignore[assignment]
    assert asyncio.run(sensor(sense).scan_once()) == [] and routed == [] and sense.after_saw == []


def test_a_proposal_that_fails_still_gives_the_ledger_its_after_pass(monkeypatch):
    async def failing(**kw):
        raise RuntimeError("inbox unavailable")
    monkeypatch.setattr(proposal_inbox, "route_proposal", failing)
    sense = StandIn(SYSTEMATIC)
    assert asyncio.run(sensor(sense).scan_once()) == [] and sense.after_saw == [4]


def test_an_after_pass_that_fails_never_fails_the_pass(routed):
    sense = StandIn(SYSTEMATIC)
    sense.after = lambda records: (_ for _ in ()).throw(RuntimeError("replay broke"))   # type: ignore[assignment]
    assert asyncio.run(sensor(sense).scan_once()) == ["inboxed", "inboxed"]


def test_a_cancelled_pass_is_cancelled_not_swallowed(routed):
    sense = StandIn(SYSTEMATIC)

    async def go():
        gate = threading.Event()
        sense.read = lambda: (gate.wait(5), SYSTEMATIC)[1]               # type: ignore[assignment]
        task = asyncio.ensure_future(sensor(sense).scan_once())
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return "cancelled"
        finally:
            gate.set()
    assert asyncio.run(go()) == "cancelled"


# -- the loop ---------------------------------------------------------------------------------------

def test_the_loop_polls_at_the_senses_interval_and_stops_cleanly(routed):
    sense = StandIn(SYSTEMATIC)

    async def go():
        s = sensor(sense)
        await s.start()
        await s.start()                                                   # idempotent: one task
        for _ in range(200):
            if len(sense.after_saw) >= 3:
                break
            await asyncio.sleep(0.01)
        await s.stop()
        seen = len(sense.after_saw)
        await asyncio.sleep(0.05)
        return seen, len(sense.after_saw), s._task
    seen, later, task = asyncio.run(go())
    assert seen >= 3 and later == seen and task is None


def test_a_policy_that_stops_holding_keeps_the_last_interval_and_one_that_never_held_stops(routed):
    sense = StandIn(SYSTEMATIC)

    async def held_then_gone():
        s = sensor(sense)
        await s.start()
        await asyncio.sleep(0.03)
        sense.found = None
        await asyncio.sleep(0.05)
        still = s._running
        await s.stop()
        return still, s._interval

    async def never():
        s = sensor(StandIn(SYSTEMATIC, found=None))
        s.sense.found = None
        await s.start()
        await asyncio.sleep(0.03)
        return s._running
    assert asyncio.run(held_then_gone()) == (True, 0.01) and asyncio.run(never()) is False


def test_the_base_declaration_must_be_filled_in():
    bare = ss.Sense()
    for call in (bare.policy, bare.read, lambda: bare.clusters([], {}), lambda: bare.proposal(None, {}),
                 lambda: bare.envelope(None, "")):
        with pytest.raises(NotImplementedError):
            call()
    bare.name = "x"
    assert bare.after([]) is None and bare.describe(ss.SenseCluster(("k",))) == "x: 0 times in 0 runs"


# -- what mutation testing showed was not pinned ------------------------------------------------------

def test_a_mode_that_is_not_one_is_said_once(_mode, caplog):
    _mode["mode"] = "everything"
    with caplog.at_level("WARNING", logger=ss.logger.name):
        ss.mode(), ss.mode()
    said = [r.getMessage() for r in caplog.records]
    assert len(said) == 1 and "'everything'" in said[0] and "observe, propose, act" in said[0]


def test_a_new_sensor_has_found_and_proposed_nothing_and_a_bare_sense_has_no_name():
    s = sensor(StandIn([]))
    assert (s.findings, s.proposed, s.last_mode, s.last_pass, s._running, s._interval) == ([], {}, "", None, False, None)
    assert (ss.Sense.name, ss.Sense.source) == ("", "")


def test_stop_ends_a_sensor_asleep_between_passes_at_once_and_waits_for_it(routed):
    sense = StandIn(SYSTEMATIC, found={"enabled": True, "poll_interval_s": 3600, "max_proposals": 2,
                                       "min_sessions": 2, "min_recurrence": 2})

    async def go():
        s = sensor(sense)
        await s.start()
        while not sense.after_saw:
            await asyncio.sleep(0.01)
        task = s._task
        began = asyncio.get_running_loop().time()
        await s.stop()
        return task.done(), asyncio.get_running_loop().time() - began, s._running
    done, took, running = asyncio.run(go())
    assert done is True and took < 5 and running is False


def test_stop_before_start_and_twice_is_nothing():
    async def go():
        s = sensor(StandIn([]))
        await s.stop()
        await s.start()
        await s.stop()
        await s.stop()
        return s._task, s._running
    assert asyncio.run(go()) == (None, False)


def test_the_live_sensors_and_their_status_are_what_slash_senses_reads(_mode, routed):
    _mode["mode"] = "observe"
    s = sensor(StandIn(SYSTEMATIC))
    assert s in ss.live()
    before = s.status()
    assert (before["sense"], before["declared"], before["enabled"], before["mode"], before["last_pass"]) == (
        "body", True, True, "observe", None)
    asyncio.run(s.scan_once())
    after = s.status()
    assert isinstance(after["last_pass"], float) and len(after["findings"]) == 2 and after["proposed"] == {}
    off = sensor(StandIn([], found=None))
    off.sense.found = None
    assert (off.status()["declared"], off.status()["enabled"]) == (False, False)
    off.sense.policy = lambda: (_ for _ in ()).throw(RuntimeError("x"))   # type: ignore[assignment]
    assert off.status()["declared"] is False                             # a status never raises


def test_slash_senses_says_the_mode_each_sense_and_on_request_its_findings(_mode, routed):
    from backend.core.ouroboros.governance import senses_repl
    _mode["mode"] = "observe"
    for held in list(ss._LIVE):
        ss._LIVE.discard(held)
    assert "no sense sensor is running" in senses_repl.dispatch_senses_command("/senses").text
    s = sensor(StandIn(SYSTEMATIC))
    asyncio.run(s.scan_once())
    plain = senses_repl.dispatch_senses_command("/senses")
    assert plain.ok and "mode observe (findings are reported; nothing is proposed)" in plain.text
    assert "body: enabled; last pass 0 s ago; 2 finding(s); 0 proposed" in plain.text
    assert "body: 2 times in 2 runs" not in plain.text
    detail = senses_repl.dispatch_senses_command("/senses findings").text
    assert detail.count("body: 2 times in 2 runs") == 2 and s.findings[0]["fingerprint"] in detail
    assert senses_repl.dispatch_senses_command("/senses mode act") == senses_repl.SensesDispatchResult(
        False, "usage: /senses [findings | effects | calibration]")


def test_slash_senses_reads_the_age_of_a_pass_and_never_raises(monkeypatch):
    from backend.core.ouroboros.governance import senses_repl
    assert senses_repl._ago(None, 100.0) == "no pass yet"
    assert senses_repl._ago(100.0, 130.0) == "last pass 30 s ago"
    assert senses_repl._ago(100.0, 100.0 + 5 * 60 + 2) == "last pass 5 min ago"
    assert senses_repl._ago(100.0, 100.0 + 2 * 3600 + 7 * 60) == "last pass 2 h 7 min ago"
    text = senses_repl.render([{"sense": "sight", "declared": False, "enabled": False, "last_pass": None,
                                "findings": [], "proposed": {"a": "inboxed"}}], "act", findings=False, now=0.0,
                              declared=("sight",))
    assert text.splitlines() == ["senses: mode act", "  sight: not in the policy; no pass yet; 0 finding(s); 1 proposed"]
    assert "switched off" in senses_repl.render([{"sense": "x", "declared": True, "enabled": False, "last_pass": None,
                                                  "findings": [], "proposed": {}}], "propose", findings=False, now=0.0)
    monkeypatch.setattr(ss, "live", lambda: (_ for _ in ()).throw(RuntimeError("broken")))
    failed = senses_repl.dispatch_senses_command("/senses")
    assert failed.ok is False and "RuntimeError: broken" in failed.text


def test_the_repl_registry_can_route_slash_senses():
    import inspect
    from backend.core.ouroboros.governance import senses_repl
    params = list(inspect.signature(senses_repl.dispatch_senses_command).parameters.values())
    assert params[0].name == "line"                       # the registry routes with the line alone:
    assert all(p.kind is p.KEYWORD_ONLY and p.default is None for p in params[1:])   # the rest are test seams
