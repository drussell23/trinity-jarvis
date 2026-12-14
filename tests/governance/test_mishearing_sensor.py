"""D-4.5 B1: systematic mishearings proposed as regression tests, and work an open PR touches held back.

* github_cli: the one gh reader -- an answer or (None, why), never an exception.
* Goal Discovery's gate holds back a target an open pull request changes; a
  GitHub it cannot ask holds back nothing (said once).
* public_vocabulary: JARVIS's declared words and the host dictionary's
  never-capitalised words -- no name passes.
* MishearingSensor: clusters by structure, gated on separate runs and
  recurrence, ranked by severity; a fixture only from public words; through
  the one proposal route; O+V only READS the voice runtime.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import github_cli
from backend.core.ouroboros.governance.autonomy import goal_discovery as gd
from backend.core.ouroboros.governance.intake.sensors import mishearing_sensor as ms
from backend.core.ouroboros.governance.intake.sensors import sense_sensor
from backend.voice import hearing_outcomes as ho
from backend.voice import public_vocabulary as pv

GH = {"timeout_s": 5.0, "max_output_bytes": 100000, "open_prs_limit": 3, "open_prs_ttl_s": 60.0}
SENSOR = {"enabled": True, "poll_interval_s": 60.0, "min_sessions": 2, "min_recurrence": 2, "max_proposals": 2,
          "test_dir": "tests/voice/mishearings",
          "weights": {"rejected_with_correction": 1.0, "confirmed_yes": 0.8, "implicit_correction": 0.6,
                      "rejected_no": 0.3, "expired_or_unrelated": 0.0}}


def hearing_sensor(*, router, repo, project_root) -> sense_sensor.SenseSensor:
    """The hearing sense on the engine, as the intake layer builds it."""
    return sense_sensor.SenseSensor(ms.HearingSense(), router=router, repo=repo, project_root=project_root)


@pytest.fixture(autouse=True)
def _policy(monkeypatch, tmp_path):
    github_cli.reset_for_tests()
    gd._OPEN_PRS_UNASKED.clear()
    words = tmp_path / "words"
    words.write_text("\n".join(["set", "reminder", "four", "fifteen", "transfer", "money", "note", "open",
                                "sam", "Sam", "bob", "Bob", "Zebulon", "paris", "iPhone"]))
    real = policy_file.section
    # These tests are of PROPOSING: the mode that routes (``senses.mode``; observe is tests/governance/test_sense_sensor.py).
    sections = {"github_cli": GH, "mishearing_sensor": SENSOR, "public_vocabulary": {"lexicon_path": str(words)},
                "senses": {"mode": "propose"}}
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(sections[n]))
                        if n in sections else real(n, *a, **k))
    yield
    github_cli.reset_for_tests()


def fake_gh(tmp_path: Path, monkeypatch, body: str) -> Path:
    """A ``gh`` of the test's own on PATH: *body* is its shell script."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    exe = bindir / "gh"
    exe.write_text("#!/bin/sh\n" + body + "\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}/usr/bin:/bin")
    return exe


# -- the one gh reader ---------------------------------------------------------------------------

def test_gh_json_reads_what_gh_prints(tmp_path, monkeypatch):
    fake_gh(tmp_path, monkeypatch, """[ "$1 $2" = "pr list" ] || exit 9\necho '[{"number": 7}]'""")
    assert asyncio.run(github_cli.gh_json("pr", "list")) == ([{"number": 7}], "")


@pytest.mark.parametrize("body,why,limit", [
    ("echo boom >&2; exit 4", "gh exited 4: boom", 10.0),
    ("echo not json", "gh printed no JSON", 10.0),
    ("sleep 5", "gh took longer than 0.3 s", 0.3),
    ("head -c 200 /dev/zero | tr '\\0' 'x'", "gh printed more than 100 bytes", 10.0),
])
def test_a_gh_that_cannot_answer_is_an_answer_not_an_exception(tmp_path, monkeypatch, body, why, limit):
    monkeypatch.setitem(GH, "timeout_s", limit)
    monkeypatch.setitem(GH, "max_output_bytes", 100)
    fake_gh(tmp_path, monkeypatch, body)
    began = time.monotonic()
    data, said = asyncio.run(github_cli.gh_json("pr", "list"))
    assert data is None and said.startswith(why) and time.monotonic() - began < limit + 3


def test_nothing_gh_started_outlives_its_timeout(tmp_path, monkeypatch):
    """gh starts children (git, credential helpers); one holding the pipes
    kept the read open past its timeout. The whole group ends with it."""
    pidfile = tmp_path / "child.pid"
    monkeypatch.setitem(GH, "timeout_s", 1.5)        # long enough for the script to start its child, loaded or not
    fake_gh(tmp_path, monkeypatch, f"sleep 30 & echo $! > {pidfile}\nwait")
    began = time.monotonic()
    assert asyncio.run(github_cli.gh_json("pr", "list"))[1] == "gh took longer than 1.5 s"
    assert time.monotonic() - began < 1.5 + 3
    child = int(pidfile.read_text())
    for _ in range(100):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        pytest.fail(f"gh's child {child} outlived the read")


def test_a_unit_test_never_asks_the_real_github(tmp_path, monkeypatch):
    """tests/network_guard.py refuses a gh the test did not make: the code
    sees GitHub unreachable (and is told why), never the network."""
    real = shutil.which("gh", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin")
    if real is None:
        pytest.skip("no gh installed on this host to refuse")
    monkeypatch.setenv("PATH", os.path.dirname(real))
    data, why = asyncio.run(github_cli.gh_json("pr", "list"))
    assert data is None and why == "gh could not start: PermissionError"


def test_no_gh_or_no_policy_asks_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert asyncio.run(github_cli.gh_json("pr", "list")) == (None, "gh is not installed")
    for bad in ({}, dict(GH, timeout_s=0), dict(GH, open_prs_limit=0)):
        monkeypatch.setattr(policy_file, "section", lambda n, *a, b=bad, **k: dict(b))
        assert asyncio.run(github_cli.gh_json("pr", "list")) == (None, "no github_cli policy")


def test_open_pr_files_maps_each_file_to_its_prs_once_per_ttl(tmp_path, monkeypatch):
    calls = tmp_path / "calls"
    fake_gh(tmp_path, monkeypatch, f"""echo x >> {calls}
echo '[{{"number": 5, "files": [{{"path": "a.py"}}, {{"path": "b.py"}}]}},
       {{"number": 9, "files": [{{"path": "a.py"}}, {{"nope": 1}}, "junk"]}},
       {{"number": true, "files": [{{"path": "c.py"}}]}}, "junk"]'""")
    files, why = asyncio.run(github_cli.open_pr_files(str(tmp_path)))
    assert why == "" and files == {"a.py": (5, 9), "b.py": (5,)}
    asyncio.run(github_cli.open_pr_files(str(tmp_path)))
    assert calls.read_text().count("x") == 1                                     # read once per ttl
    monkeypatch.setitem(GH, "open_prs_ttl_s", 0.0001)
    time.sleep(0.01)
    asyncio.run(github_cli.open_pr_files(str(tmp_path)))
    assert calls.read_text().count("x") == 2


def test_open_pr_files_says_a_list_cut_at_its_limit_and_refuses_a_non_list(tmp_path, monkeypatch, caplog):
    import logging
    fake_gh(tmp_path, monkeypatch, """echo '[{"number": 1}, {"number": 2}, {"number": 3}]'""")
    with caplog.at_level(logging.INFO, logger="Ouroboros.GitHubCLI"):
        assert asyncio.run(github_cli.open_pr_files(str(tmp_path))) == ({}, "")
    assert "the limit" in caplog.text
    github_cli.reset_for_tests()
    fake_gh(tmp_path, monkeypatch, """echo '{"number": 1}'""")
    assert asyncio.run(github_cli.open_pr_files(str(tmp_path))) == (None, "gh pr list did not print a list")


# -- Goal Discovery holds back what an open PR changes -------------------------------------------

def _work(target: str) -> gd.DiscoveredWork:
    return gd.DiscoveredWork(target_file=target, kind="model_proposal", evidence="e")


def test_the_gate_holds_back_a_target_an_open_pr_changes(caplog):
    import logging
    gate = gd._EligibilityGate(dag_index={}, cooldown=None, open_prs={"tests/a.py": (12, 14)})
    with caplog.at_level(logging.INFO, logger="Ouroboros.GoalDiscovery"):
        assert gate.cheap_ok(_work("tests/a.py")) is False
        assert gate.admit(_work("tests/a.py"), frozenset()) is False
    assert "open pull request #12, #14" in caplog.text
    assert gate.admit(_work("tests/b.py"), frozenset()) is True


def test_unknown_open_prs_hold_back_nothing_and_are_said_once(monkeypatch, caplog):
    import logging

    async def unknown(cwd):
        return None, "gh is not installed"
    monkeypatch.setattr(github_cli, "open_pr_files", unknown)
    with caplog.at_level(logging.WARNING, logger="Ouroboros.GoalDiscovery"):
        assert asyncio.run(gd._open_prs("/repo")) is None
        assert asyncio.run(gd._open_prs("/repo")) is None
    assert caplog.text.count("open pull requests not known (gh is not installed)") == 1
    assert gd._EligibilityGate(dag_index={}, cooldown=None, open_prs=None).admit(_work("x.py"), frozenset())

    async def known(cwd):
        return {"x.py": (3,)}, ""
    monkeypatch.setattr(github_cli, "open_pr_files", known)
    assert asyncio.run(gd._open_prs("/repo")) == {"x.py": (3,)} and "/repo" not in gd._OPEN_PRS_UNASKED

    async def broken(cwd):
        raise RuntimeError("boom")
    monkeypatch.setattr(github_cli, "open_pr_files", broken)
    assert asyncio.run(gd._open_prs("/repo")) is None


def test_a_discovery_pass_reads_the_open_prs_once_for_its_gate(monkeypatch, tmp_path):
    seen: List[Any] = []
    real = gd._EligibilityGate

    def gate(**kw):
        seen.append(kw.get("open_prs"))
        return real(**kw)

    async def files(root):
        return {"z.py": (1,)}
    monkeypatch.setattr(gd, "_EligibilityGate", gate)
    monkeypatch.setattr(gd, "_open_prs", files)
    asyncio.run(gd.discover(repo_root=tmp_path, limit=1))
    assert seen == [{"z.py": (1,)}]


# -- the public vocabulary ------------------------------------------------------------------------

def test_a_word_is_public_only_when_no_one_can_be_named_by_it():
    vocabulary = pv.words()
    assert all(pv.is_public(w, vocabulary) for w in ("set", "reminders", "transfer", "four", "fifteen", "jarvis",
                                                      "the", "notes"))
    assert not any(pv.is_public(w, vocabulary) for w in ("sam", "bob", "zebulon", "hunter2", "4:15", "kiara", "",
                                                          "iphone"))                  # an inner capital names a thing
    assert pv.all_public(["set a reminder", ""], vocabulary) and not pv.all_public(["text sam"], vocabulary)


def test_without_the_dictionary_only_declared_words_count(monkeypatch, tmp_path):
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: {"lexicon_path": str(tmp_path / "none")})
    vocabulary = pv.words()
    assert pv.is_public("jarvis", vocabulary) and pv.is_public("fifteen", vocabulary)
    assert not pv.is_public("transfer", vocabulary)


def test_a_word_written_as_a_name_is_found_however_long_the_run():
    from backend.voice.asr_context import names_in
    assert names_in("Jarvis text Sam that I am late") == ["Sam"]                  # one letter is no name
    assert names_in("set a reminder") == [] and names_in("") == []
    assert names_in("open TextEdit") == ["TextEdit"] and names_in("iPhone is here") == ["iPhone"]
    assert names_in("call Anna Maria Louisa Beth Smith now") == ["Anna", "Maria", "Louisa", "Beth", "Smith"]


def test_number_words_are_the_words_of_counting():
    from backend.core.redaction.spoken_secrets import number_words
    assert {"four", "fifteen", "fifty", "oh", "double", "hundred", "for"} <= number_words()


# -- the sensor -----------------------------------------------------------------------------------

def record(session: str, outcome: str = "rejected_with_correction", *, heard="had", meant="set", kind="substitution",
           junction=True, mic="built_in:aa", snr="20-30", words=("jarvis", "had", "a", "reminder"),
           redacted=False, at=None) -> Dict[str, Any]:
    r = {"at": at if at is not None else time.time(), "session": session, "outcome": outcome, "mic_profile": mic,
         "snr_band": snr, "heard": " ".join(words), "reading": "", "meant": "jarvis set a reminder",
         "pairs": [{"heard": heard, "meant": meant, "kind": kind, "numeric": False, "wake_junction": junction}],
         "words": list(words), "lattice": [{"confidence": 0.9 - i / 10, "state": "editable", "wake_junction": i == 1,
                                            "alternatives": 1} for i in range(len(words))]}
    if redacted:
        r = {k: v for k, v in r.items() if k not in ("heard", "reading", "meant", "pairs", "words")}
        r["redacted"] = True
    return r


def test_a_mishearing_recurring_across_runs_is_one_cluster_ranked_by_severity():
    rows = [record("s1"), record("s2", "implicit_correction"), record("s3", "confirmed_yes"),
            record("s1", heard="for it", meant="four fifteen", kind="split", junction=False),
            record("s2", heard="for it", meant="four fifty", kind="split", junction=False)]
    found = ms.clusters(rows, ms.policy())
    assert [(c.key[:3], c.recurrence, len(c.sessions)) for c in found] == [
        (("substitution", "had", True), 3, 3), (("split", "for it", False), 2, 2)]
    assert found[0].rank == pytest.approx(1.0 + 0.6 + 0.8) and found[1].meant == {"four fifteen": 1, "four fifty": 1}


def test_one_run_one_fluke_or_no_weight_is_no_cluster():
    found = ms.policy()
    assert ms.clusters([record("s1"), record("s1")], found) == []                     # one run
    assert ms.clusters([record("s1"), record("s2", heard="sat")], found) == []        # once each
    assert ms.clusters([record("s1", "expired_or_unrelated"), record("s2", "expired_or_unrelated")], found) == []
    assert ms.clusters([record("s1", redacted=True), record("s2", redacted=True)], found) == []
    assert ms.clusters([record("s1", meant="had"), record("s2", meant="had")], found) == []   # no confusion
    assert ms.clusters(["junk", {"pairs": ["junk"]}, record("s1"), record("s2")], found)[0].recurrence == 2


def test_a_record_marked_redacted_is_never_used_whatever_it_holds():
    """Part A keeps no words of a redacted hearing; an old or tampered
    record that says redacted AND carries pairs is still never read."""
    marked = [dict(record(s), redacted=True) for s in ("s1", "s2", "s3")]
    assert all(r["pairs"] for r in marked) and ms.clusters(marked, ms.policy()) == []


def test_recurrence_has_its_own_minimum_past_the_runs(monkeypatch):
    monkeypatch.setitem(SENSOR, "min_recurrence", 3)
    assert ms.clusters([record("s1"), record("s2")], ms.policy()) == []           # two runs, only twice
    assert len(ms.clusters([record("s1"), record("s2"), record("s2")], ms.policy())) == 1


def test_the_cluster_key_keeps_mics_bands_and_the_junction_apart():
    found = ms.policy()
    rows = [record("s1", mic="bluetooth:bb"), record("s2"), record("s3", snr="<10"), record("s4", junction=False)]
    assert ms.clusters(rows, found) == []


def test_the_fixture_is_the_newest_hearing_of_its_cluster():
    old = record("s1", at=1.0, words=("jarvis", "had", "a", "note"))
    new = record("s2", at=2.0, words=("jarvis", "had", "a", "reminder"))
    c = ms.clusters([new, old], ms.policy())[0]
    assert ms.fixture(c)["heard"] == "jarvis had a reminder"


def test_a_fixture_keeps_the_hearing_exactly_when_every_word_is_public():
    c = ms.clusters([record("s1", at=1.0), record("s2", at=2.0)], ms.policy())[0]
    data = ms.fixture(c)
    assert data["schema"] == "mishearing_fixture.1" and data["heard"] == "jarvis had a reminder"
    assert [s["word"] for s in data["lattice"]] == ["jarvis", "had", "a", "reminder"]
    assert data["lattice"][1] == {"confidence": 0.8, "state": "editable", "wake_junction": True, "alternatives": 1,
                                  "word": "had"}
    assert data["cluster"]["recurrence"] == 2 and data["cluster"]["sessions"] == 2


@pytest.mark.parametrize("words", [("jarvis", "text", "sam"), ("jarvis", "text", "Zebulon"), ("jarvis", "set", "4:15"),
                                   ("jarvis", "set", "kiara")])
def test_a_hearing_with_a_word_that_may_name_someone_makes_no_fixture(words):
    c = ms.clusters([record("s1", words=words), record("s2", words=words)], ms.policy())[0]
    assert ms.fixture(c) is None


def test_a_word_written_as_a_name_makes_no_fixture_even_if_the_dictionary_has_it():
    words = ("jarvis", "transfer", "money", "to", "Paris")
    c = ms.clusters([record("s1", words=words), record("s2", words=words)], ms.policy())[0]
    assert pv.is_public("paris", pv.words()) and ms.fixture(c) is None


def _routed(monkeypatch) -> List[Any]:
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    sent: List[Any] = []

    async def route(*, router, repo_root, proposal, envelope_factory):
        sent.append((proposal, envelope_factory(), repo_root))
        return "inboxed"
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    return sent


def test_a_pass_proposes_each_cluster_through_the_one_route(monkeypatch, tmp_path):
    sent = _routed(monkeypatch)
    monkeypatch.setattr(ho, "records", lambda now=None: [record("s1"), record("s2"), record("s3")])
    sensor = hearing_sensor(router=object(), repo="jarvis", project_root=tmp_path)
    assert asyncio.run(sensor.scan_once()) == ["inboxed"]
    ((proposal, envelope, root),) = sent
    fingerprint = ms.clusters([record("s1"), record("s2"), record("s3")], ms.policy())[0].fingerprint
    assert proposal.target_file == f"tests/voice/mishearings/test_{fingerprint}.py" and root == tmp_path
    assert proposal.producer == ms.PRODUCER and proposal.evidence["fixture"]["heard"] == "jarvis had a reminder"
    assert '"had" heard where "set" was meant' in proposal.description and "3 runs" in proposal.description
    assert 0.5 < proposal.score < 1.0                                       # past the least evidence
    assert envelope.source == ms.SOURCE and envelope.requires_human_ack is True
    assert sensor.proposed == {fingerprint: "inboxed"}


def test_the_score_is_half_at_the_least_evidence():
    c = ms.Cluster(("substitution", "had", True, "", ""), recurrence=2, weight=2.0)
    sensor = hearing_sensor(router=None, repo="jarvis", project_root=None)
    assert sensor.sense.proposal_with(c, {}, ms.policy()).score == pytest.approx(0.5)


def test_a_pass_is_capped_skips_unpublishable_clusters_and_proposes_nothing_switched_off(monkeypatch, tmp_path):
    sent = _routed(monkeypatch)
    rows = []
    for i, heard in enumerate(("note", "sat", "open", "money")):
        names = ("jarvis", "text", "sam") if heard == "sat" else ("jarvis", heard, "a", "reminder")
        rows += [record(f"s{i}a", heard=heard, words=names), record(f"s{i}b", heard=heard, words=names)]
    monkeypatch.setattr(ho, "records", lambda now=None: rows)
    sensor = hearing_sensor(router=None, repo="jarvis", project_root=tmp_path)
    assert asyncio.run(sensor.scan_once()) == ["inboxed", "inboxed"]                 # max_proposals 2
    assert all("sam" not in json.dumps(p.evidence) for p, _e, _r in sent)
    sent.clear()
    monkeypatch.setitem(SENSOR, "enabled", False)
    assert asyncio.run(sensor.scan_once()) == [] and sent == []


def test_a_failing_pass_proposes_nothing_and_the_loop_survives(monkeypatch, tmp_path):
    monkeypatch.setattr(ho, "records", lambda now=None: 1 / 0)
    sensor = hearing_sensor(router=None, repo="jarvis", project_root=tmp_path)
    assert asyncio.run(sensor.scan_once()) == []


@pytest.mark.parametrize("bad", [{}, dict(SENSOR, weights={"made_up": 1.0}), dict(SENSOR, weights={"confirmed_yes": -1}),
                                 dict(SENSOR, weights={"confirmed_yes": 0.0}), dict(SENSOR, min_sessions=0),
                                 dict(SENSOR, test_dir="../outside"), dict(SENSOR, test_dir="")])
def test_a_policy_that_does_not_hold_proposes_nothing(monkeypatch, bad):
    monkeypatch.setattr(policy_file, "section", lambda n, *a, b=bad, **k: json.loads(json.dumps(b)))
    assert ms.policy() is None
    assert asyncio.run(hearing_sensor(router=None, repo="j", project_root=None).scan_once()) == []


def test_the_loop_polls_at_the_policy_interval_and_stops_without_one(monkeypatch):
    passes: List[int] = []
    sensor = hearing_sensor(router=None, repo="j", project_root=None)

    async def scan():
        passes.append(1)
        return []
    monkeypatch.setattr(sensor, "scan_once", scan)
    monkeypatch.setitem(SENSOR, "poll_interval_s", 0.01)

    async def go():
        await sensor.start()
        await asyncio.sleep(0.1)
        await sensor.stop()
    asyncio.run(go())
    assert len(passes) >= 3
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: {})
    fresh = hearing_sensor(router=None, repo="j", project_root=None)
    monkeypatch.setattr(fresh, "scan_once", scan)
    fresh._running = True
    asyncio.run(asyncio.wait_for(fresh._loop(), 2.0))                                 # returns: no interval ever
    assert fresh._running is False


def test_the_shipped_policy_holds_and_the_sensor_ships_switched_off(monkeypatch):
    monkeypatch.undo()
    found = ms.policy()
    assert found is not None and found["enabled"] is False and github_cli.policy() is not None
    assert pv.words()


def test_the_source_is_registered_where_every_background_source_is():
    from backend.core.ouroboros.governance import session_budget_authority, urgency_router
    from backend.core.ouroboros.governance.intake import intent_envelope
    from backend.core.ouroboros.governance.intent.signals import SignalSource
    assert ms.SOURCE in intent_envelope._VALID_SOURCES and ms.SOURCE in urgency_router._BACKGROUND_SOURCES
    assert SignalSource(ms.SOURCE).value == ms.SOURCE
    assert ms.SOURCE in session_budget_authority._BACKGROUND_TIER_SIGNAL_SOURCES


def test_the_hearing_runtime_never_imports_what_reads_it():
    """One-way: O+V reads the hearing ledger. Nothing of the voice runtime
    imports this sensor, Goal Discovery, the inbox or the gh reader; and the
    ledger and the vocabulary name no O+V module at all."""
    root = Path(__file__).resolve().parents[2]
    readers = ("mishearing_sensor", "goal_discovery", "proposal_inbox", "github_cli")
    for folder in ("backend/voice", "backend/audio"):
        for path in (root / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            assert not any(r in text for r in readers), path
    for name in ("hearing_outcomes.py", "public_vocabulary.py"):
        assert "ouroboros" not in (root / "backend/voice" / name).read_text(encoding="utf-8"), name


# -- the hearing sense on the engine (sense_sensor) ----------------------------------------------------

def test_the_hearing_sense_runs_on_the_one_engine_built_by_the_intake_layer():
    sensor = hearing_sensor(router=None, repo="jarvis", project_root=None)
    assert (sensor.sense.name, sensor.sense.source) == ("hearing", ms.SOURCE)
    assert issubclass(ms.Cluster, sense_sensor.SenseCluster) and not hasattr(ms, "MishearingSensor")
    layer = (Path(__file__).resolve().parents[2]
             / "backend/core/ouroboros/governance/intake/intake_layer_service.py").read_text(encoding="utf-8")
    assert "sense_registry.entries()" in layer                              # the layer starts every declared sense


def test_a_finding_says_the_shape_of_a_mishearing_and_never_its_words():
    rows = [record("s1"), record("s2"), record("s3")]
    c = ms.clusters(rows, ms.policy())[0]
    said = ms.HearingSense().describe(c)
    assert said.startswith("hearing: a substitution mishearing") and "3 times in 3 runs" in said
    assert "had" not in said.split() and "set" not in said.split()         # the user's words stay in the ledger
    junction = ms.Cluster(("split", "x", True, "", "low"), recurrence=2)
    assert "at the wake-word junction (unknown mic, SNR low)" in ms.HearingSense().describe(junction)
    plain = ms.Cluster(("split", "x", False, "usb:1", "low"), recurrence=2)
    assert "junction" not in ms.HearingSense().describe(plain) and "(usb:1, SNR low)" in ms.HearingSense().describe(plain)


def test_after_a_pass_the_lock_bar_is_replayed_on_the_same_records_and_filed(monkeypatch):
    from backend.core.ouroboros.governance import hearing_policy_replay
    seen = []
    monkeypatch.setattr(hearing_policy_replay, "replay", lambda records: ("replayed", len(records)))
    monkeypatch.setattr(hearing_policy_replay, "file_report", seen.append)
    ms.HearingSense().after([record("s1"), record("s2")])
    assert seen == [("replayed", 2)]


def test_in_observe_mode_a_systematic_mishearing_is_reported_and_not_proposed(monkeypatch, tmp_path):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n, *a, **k: {"mode": "observe"} if n == "senses" else real(n, *a, **k))
    from backend.voice import hearing_outcomes
    monkeypatch.setattr(hearing_outcomes, "records", lambda: [record("s1"), record("s2"), record("s3")])
    routed = []

    async def route(**kw):
        routed.append(kw)
        return "inboxed"
    from backend.core.ouroboros.governance.autonomy import proposal_inbox
    monkeypatch.setattr(proposal_inbox, "route_proposal", route)
    sensor = hearing_sensor(router=None, repo="jarvis", project_root=tmp_path)
    assert asyncio.run(sensor.scan_once()) == [] and routed == []
    assert len(sensor.findings) == 1 and sensor.findings[0]["sense"] == "hearing"
