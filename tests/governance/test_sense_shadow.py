"""governance/sense_shadow.py -- what an observing sense would have proposed, judged by later runs."""
from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from backend.core import policy_file, state_dirs
from backend.core.ouroboros.governance import capability_contract, protected_zones, sense_shadow as sh, senses_repl
from backend.core.ouroboros.governance.autonomy import proposal_inbox
from backend.core.ouroboros.governance.intake.sensors import sense_sensor as ss

SHADOW = {"min_findings": 2, "min_runs": 2, "quiet_runs": 2, "max_repeat_rate": 0.2, "max_false_alarm_rate": 0.4,
          "keep": 50}
FOUND = {"enabled": True, "poll_interval_s": 1, "max_proposals": 1, "min_sessions": 2, "min_recurrence": 2}


class StandIn(ss.Sense):
    """Finds what recurs by name; proposes a fix to ``<name>.py`` whose words follow *says*."""

    name, source = "body", "body_sense"

    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []
        self.says, self.where, self.broken, self.proposed_on = "fix it", "src", "", []

    def policy(self):
        return FOUND

    def read(self):
        return self.records

    def clusters(self, records, found):
        return ss.clustered(records, lambda r: [((r["what"],), 1.0, None)] if r.get("what") else [],
                            min_sessions=found["min_sessions"], min_recurrence=found["min_recurrence"])

    def proposal(self, cluster, found):
        self.proposed_on.append(threading.current_thread())
        what = cluster.key[0]
        if what == self.broken:
            raise RuntimeError("cannot be built")
        if what == "private":
            return None
        return proposal_inbox.Proposal(producer="body_sense", target_file=f"{self.where}/{what}.py",
                                       description=f"{self.says}: SECRET WORDS {what}")

    def envelope(self, proposal, repo):
        return SimpleNamespace(source=self.source, evidence={}, target_files=(proposal.target_file,),
                               requires_human_ack=True)


def runs(what: str, *sessions: str) -> List[Dict[str, Any]]:
    return [{"session": s, "what": what} for s in sessions]


@pytest.fixture
def policy(monkeypatch):
    held = {"mode": "observe", "shadow": dict(SHADOW)}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: held if n == "senses" else real(n, *a, **k))
    sh._SAID.clear()
    yield held
    sh._SAID.clear()


@pytest.fixture
def repo(policy, tmp_path, monkeypatch):
    monkeypatch.setattr(sh, "record_path", lambda: tmp_path / "state" / sh.FILENAME)
    (tmp_path / "src").mkdir()
    for name in "abc":
        (tmp_path / "src" / f"{name}.py").write_text(name)
    return tmp_path


def note(sense: StandIn, repo: Path, records: List[Dict[str, Any]], now: float = 100.0) -> int:
    return sh.note(sense, sense.clusters(records, FOUND), records, FOUND, root=repo, repo="jarvis", now=now)


def kept(repo: Path) -> Dict[str, Dict[str, Any]]:
    held = json.loads((repo / "state" / sh.FILENAME).read_text())
    return {e["target"][4:-3]: e for e in held["findings"].values()}


def states(repo: Path) -> Dict[str, str]:
    return {k: sh.state_of(e, SHADOW["quiet_runs"]) for k, e in kept(repo).items()}


FIRST = runs("a", "s1", "s2")


# -- one finding, as later runs judge it --------------------------------------------------------------

def test_a_new_finding_waits_and_the_same_records_again_say_nothing_more(repo):
    sense = StandIn()
    assert note(sense, repo, FIRST) == 1 and states(repo) == {"a": sh.WAITING}
    assert note(sense, repo, FIRST + runs("a", "s2")) == 1 and states(repo) == {"a": sh.WAITING}
    assert kept(repo)["a"]["first_at"] == 100.0


def test_it_is_solid_once_it_comes_back_in_a_later_run_even_the_one_still_going(repo):
    sense = StandIn()
    note(sense, repo, FIRST)
    note(sense, repo, FIRST + runs("a", "s3"))
    assert states(repo) == {"a": sh.SOLID} and len(kept(repo)["a"]["again"]) == 1


def test_it_is_solid_when_it_comes_back_after_its_old_records_are_gone(repo):
    sense = StandIn()
    note(sense, repo, FIRST)
    note(sense, repo, runs("a", "s3"))                      # once only: too rare to be reported, still seen
    assert states(repo) == {"a": sh.SOLID}


def test_what_later_runs_showed_is_kept_when_their_records_are_gone(repo):
    sense = StandIn()
    note(sense, repo, FIRST + runs("c", "s1", "s2"))
    note(sense, repo, runs("a", "s3") + runs("b", "s3", "s4"))
    note(sense, repo, runs("b", "s4", "s5"))
    assert states(repo)["a"] == sh.SOLID
    note(sense, repo, runs("b", "s5", "s6"))
    assert states(repo)["c"] == sh.FALSE_ALARM and len(kept(repo)["c"]["without"]) == 3    # s3, s4, s5


def test_enough_later_runs_without_it_make_it_a_false_alarm_and_the_last_run_does_not_count(repo):
    sense = StandIn()
    note(sense, repo, FIRST)
    note(sense, repo, FIRST + runs("b", "s3", "s4"))
    assert states(repo)["a"] == sh.WAITING                   # s4 may still be going
    note(sense, repo, FIRST + runs("b", "s3", "s4", "s5"))
    assert states(repo)["a"] == sh.FALSE_ALARM


def test_a_run_counted_as_without_it_is_taken_back_when_it_shows_the_finding(repo):
    sense = StandIn()
    note(sense, repo, FIRST)
    note(sense, repo, FIRST + runs("b", "s3", "s4", "s5"))
    note(sense, repo, FIRST + runs("b", "s3", "s4", "s5") + runs("a", "s3") + runs("b", "s5"))
    assert states(repo)["a"] == sh.SOLID and len(kept(repo)["a"]["without"]) == 1


def test_a_finding_that_went_quiet_after_its_file_changed_says_nothing_either_way(repo):
    sense = StandIn()
    note(sense, repo, FIRST)
    (repo / "src" / "a.py").write_text("fixed")
    note(sense, repo, FIRST + runs("b", "s3", "s4", "s5"))
    assert states(repo)["a"] == sh.CHANGED
    (repo / "src" / "a.py").write_text("a")                  # put back: it was still changed in between
    note(sense, repo, FIRST + runs("b", "s3", "s4", "s5"))
    assert states(repo)["a"] == sh.CHANGED
    note(sense, repo, FIRST + runs("a", "s6"))
    assert states(repo)["a"] == sh.SOLID


# -- what the gates would have said -------------------------------------------------------------------

@pytest.mark.parametrize("module, name, answer, why", [
    (capability_contract, "refusal", "no contract", "contract"),
    (protected_zones, "zone_of", object(), "protected_zone"),
    (proposal_inbox, "_is_governance", True, "governance")])
def test_a_finding_a_gate_would_turn_away_is_refused_however_often_it_comes_back(repo, monkeypatch, module, name,
                                                                                 answer, why):
    monkeypatch.setattr(module, name, lambda *a, **k: answer)
    sense = StandIn()
    note(sense, repo, FIRST)
    note(sense, repo, FIRST + runs("a", "s3"))
    assert kept(repo)["a"]["refused"] == why and states(repo) == {"a": sh.REFUSED}
    monkeypatch.undo()
    monkeypatch.setattr(sh, "record_path", lambda: repo / "state" / sh.FILENAME)
    monkeypatch.setattr(sh, "bar", lambda: sh.Bar(2, 2, 2, 0.2, 0.4, 50))
    note(sense, repo, FIRST + runs("a", "s3"))               # the gate lets it through now
    assert states(repo) == {"a": sh.SOLID}


def test_the_same_finding_under_a_new_key_is_a_repeat_only_while_the_inbox_would_hold_the_old_one(repo, monkeypatch):
    monkeypatch.setattr(proposal_inbox, "ttl_s", lambda: 50.0)
    sense = StandIn()

    def repeats(where: str, now: float) -> int:
        sense.where = where
        note(sense, repo, FIRST, now=now)
        return kept(repo)["a"]["repeats"]
    assert repeats("src", 100.0) == 0 and repeats("src", 110.0) == 0
    assert repeats("one", 120.0) == 1                        # the same finding, against another file
    assert repeats("one", 121.0) == 1                        # the key it now has: nothing new
    assert repeats("two", 170.0) == 1                        # 50 s after the last key: the inbox let it go
    assert repeats("src", 171.0) == 2


def test_a_finding_whose_counts_grow_is_no_repeat(repo):
    sense = StandIn()
    for says in ("3 times", "4 times", "5 times"):
        sense.says = says
        note(sense, repo, FIRST)
    assert kept(repo)["a"]["repeats"] == 0


# -- the record ---------------------------------------------------------------------------------------

def test_a_finding_the_sense_would_not_propose_is_no_failure(repo, caplog):
    with caplog.at_level("DEBUG", logger=sh.logger.name):
        assert note(StandIn(), repo, runs("private", "s1", "s2")) == 0
    assert caplog.records == []


def test_every_finding_is_kept_past_the_proposal_cap_and_one_that_cannot_be_built_loses_no_other(repo):
    sense = StandIn()
    sense.broken = "b"
    records = FIRST + runs("b", "s1", "s2") + runs("c", "s1", "s2") + runs("private", "s1", "s2")
    assert note(sense, repo, records) == 2 and set(kept(repo)) == {"a", "c"}


def test_the_record_holds_no_words_and_no_run_id_and_is_private(repo):
    note(StandIn(), repo, runs("a", "session-one", "session-two"))
    path = repo / "state" / sh.FILENAME
    text = path.read_text()
    assert "SECRET" not in text and "session-one" not in text
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


def test_the_oldest_findings_are_dropped_past_the_bound(repo, policy):
    policy["shadow"]["keep"] = 1
    sense = StandIn()
    note(sense, repo, FIRST, now=1.0)
    assert note(sense, repo, runs("c", "s1", "s2"), now=2.0) == 1 and set(kept(repo)) == {"c"}


def test_a_pass_of_one_sense_leaves_anothers_findings_as_they_were(repo):
    note(StandIn(), repo, FIRST)
    other = StandIn()
    other.name = "hands"
    assert note(other, repo, runs("b", "s3", "s4", "s5", "s6")) == 1
    assert states(repo)["a"] == sh.WAITING and kept(repo)["a"]["without"] == []


def test_records_without_a_run_are_no_run(repo):
    assert sh._runs([{"session": ""}, {}, "junk", {"session": "x"}, {"session": "x"}]) == [sh._short("x")]


@pytest.mark.parametrize("held", ["not json", "[]", json.dumps({"schema": "other", "findings": {"x": {}}})])
def test_a_record_of_another_shape_is_begun_again(repo, held):
    (repo / "state").mkdir()
    (repo / "state" / sh.FILENAME).write_text(held)
    assert note(StandIn(), repo, FIRST) == 1 and set(kept(repo)) == {"a"}


def test_a_record_that_cannot_be_written_is_said_and_never_raised(repo, monkeypatch, caplog):
    def locked(*a, **k):
        raise state_dirs.StateDirError("locked")
    monkeypatch.setattr(state_dirs, "atomic_update_json", locked)
    with caplog.at_level("WARNING", logger=sh.logger.name):
        assert note(StandIn(), repo, FIRST) == 0
    assert "was not recorded" in caplog.text


def test_the_record_is_in_the_state_folder():
    assert sh.record_path() == state_dirs.get().data_dir / "ouroboros" / "sense_shadow.json"


# -- the bar ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("change", [{"min_findings": 0}, {"min_runs": 0}, {"quiet_runs": 0}, {"keep": 0},
                                    {"max_repeat_rate": 1.0}, {"max_false_alarm_rate": -0.1}, {"keep": "many"}])
def test_a_bar_that_does_not_hold_records_nothing_and_is_said_once(repo, policy, caplog, change):
    policy["shadow"].update(change)
    with caplog.at_level("WARNING", logger=sh.logger.name):
        assert note(StandIn(), repo, FIRST) == 0 and note(StandIn(), repo, FIRST) == 0
    assert len(caplog.records) == 1 and not (repo / "state").exists()
    assert "does not hold" in sh.render()


def test_without_a_checkout_nothing_is_recorded(repo, caplog):
    sense = StandIn()
    with caplog.at_level("DEBUG", logger=sh.logger.name):
        assert sh.note(sense, sense.clusters(FIRST, FOUND), FIRST, FOUND, root=None, repo="jarvis") == 0
    assert caplog.records == [] and not (repo / "state").exists()


def test_the_shipped_bar_is_the_operators():
    found = sh.bar()
    assert found is not None and (found.min_findings, found.min_runs) == (5, 2)
    assert policy_file.section("senses")["mode"] == "propose"        # the operator's word, 2026-12-31


@pytest.mark.parametrize("target, kind", [("tests/core/test_x.py", "test"), ("docs/a.md", "docs"),
                                          ("config/a.YAML", "config"), ("backend/core/x.py", "production")])
def test_the_kind_of_work_is_the_files(target, kind):
    assert sh.kind_of_work(target) == kind


def entry(state: str = sh.SOLID, *, run: str = "r1", repeats: int = 0, kind: str = "test") -> Dict[str, Any]:
    return {"sense": "body", "kind": kind, "refused": "contract" if state == sh.REFUSED else "",
            "again": [run] if state in (sh.SOLID, sh.REFUSED) else [], "changed": state == sh.CHANGED,
            "without": ["x", "y"] if state == sh.FALSE_ALARM else [], "repeats": repeats}


def standing(*entries: Dict[str, Any]) -> sh.Standing:
    return sh._standing(("body", "test"), entries, sh.Bar(2, 2, 2, 0.2, 0.4, 50))


def test_the_bar_is_met_by_enough_solid_findings_over_enough_runs():
    assert standing(entry(run="r1"), entry(run="r2")).met is True
    assert standing(entry(run="r1"), entry(run="r1")).met is False
    assert standing({**entry(), "again": ["r1", "r2"]}).met is False


def test_too_many_repeats_or_false_alarms_do_not_meet_it_and_the_limit_itself_does():
    pair = [entry(run="r1"), entry(run="r2")]
    four = pair + [entry(), entry()]
    assert standing(*four[:3], entry(repeats=1)).repeat_rate == 0.2 and standing(*four[:3], entry(repeats=1)).met
    assert standing(entry(run="r1"), entry(run="r2", repeats=1)).met is False
    assert standing(*pair, entry(sh.FALSE_ALARM)).met is True
    two_wrong = standing(*pair, entry(sh.FALSE_ALARM), entry(sh.FALSE_ALARM))
    assert two_wrong.false_alarm_rate == 0.5 and two_wrong.met is False
    assert standing(*pair, entry(sh.FALSE_ALARM), entry(sh.FALSE_ALARM), entry(sh.WAITING)).false_alarm_rate == 0.5


def test_what_was_refused_changed_or_waits_counts_neither_for_nor_against():
    st = standing(entry(run="r1"), entry(run="r2"), entry(sh.REFUSED, run="r3", repeats=9), entry(sh.CHANGED),
                  entry(sh.WAITING))
    assert st.met and st.runs == 2 and st.repeat_rate == 0.0 and st.false_alarm_rate == 0.0
    assert dict(st.counts) == {sh.SOLID: 2, sh.WAITING: 1, sh.FALSE_ALARM: 0, sh.CHANGED: 1, sh.REFUSED: 1}
    assert standing(entry(sh.REFUSED)).repeat_rate == 0.0


# -- what is shown ------------------------------------------------------------------------------------

def test_slash_senses_shadow_says_how_each_kind_of_work_stands(repo):
    assert sh.render() == "senses shadow: nothing recorded yet"
    sense = StandIn()
    note(sense, repo, FIRST)
    note(sense, repo, FIRST + runs("a", "s3"))
    said = senses_repl.dispatch_senses_command("/senses shadow")
    assert said.ok and said.text.splitlines()[1] == (
        "  body, production: not yet; 1 solid (needs 2); in 1 runs (needs 2); 0% repeats (at most 20%); "
        "0% false alarms (at most 40%)")
    assert "shadow" in senses_repl.dispatch_senses_command("/senses nothing").text


def test_kinds_are_judged_apart_and_the_rest_is_counted_on_the_line():
    asked = sh.Bar(1, 1, 2, 0.2, 0.4, 50)
    line = sh._line(sh._standing(("body", "test"), [entry(), entry(sh.WAITING), entry(sh.CHANGED), entry(sh.REFUSED)],
                                 asked), asked)
    assert line.startswith("  body, test: bar met; 1 solid (needs 1)")
    assert line.endswith("1 waiting; 1 changed since; 1 refused by a gate")


def test_a_record_that_cannot_be_read_is_said_not_shown_as_no_evidence(repo):
    (repo / "state").mkdir()
    (repo / "state" / sh.FILENAME).write_text("not json")
    assert sh.render() == "senses shadow: the record cannot be read (JSONDecodeError)"


# -- the engine ---------------------------------------------------------------------------------------

def scan(sense: StandIn, repo: Path) -> Any:
    class NoRouter:
        async def ingest(self, envelope):
            raise AssertionError("an observing sense routed work")

    async def go():
        return await ss.SenseSensor(sense, router=NoRouter(), repo="jarvis", project_root=repo).scan_once()
    return asyncio.run(go())


def test_an_observing_pass_writes_it_down_off_the_loop_and_routes_nothing(repo, monkeypatch):
    monkeypatch.setattr(proposal_inbox, "submit", lambda *a, **k: pytest.fail("an observing sense used the inbox"))
    sense = StandIn()
    sense.records = FIRST
    assert scan(sense, repo) == [] and states(repo) == {"a": sh.WAITING}
    assert sense.proposed_on and all(t is not threading.main_thread() for t in sense.proposed_on)


def test_a_bar_that_is_met_changes_no_mode_and_still_routes_nothing(repo, policy):
    policy["shadow"].update(min_findings=1, min_runs=1)
    sense = StandIn()
    sense.records = FIRST
    scan(sense, repo)
    sense.records = FIRST + runs("a", "s3")
    assert scan(sense, repo) == [] and "bar met" in sh.render()
    assert ss.mode() == ss.OBSERVE and scan(sense, repo) == []


def test_a_proposing_pass_writes_no_shadow(repo, policy, monkeypatch):
    async def route(**kw):
        return "inboxed"
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    policy["mode"] = "propose"
    sense = StandIn()
    sense.records = FIRST
    assert scan(sense, repo) == ["inboxed"] and not (repo / "state").exists()
