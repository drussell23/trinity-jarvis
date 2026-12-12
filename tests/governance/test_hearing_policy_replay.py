"""D-4.5 B3: the lattice's lock bar replayed on the owner's verified outcomes -- reported, never applied."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import hearing_policy_replay as hp
from backend.voice import hearing_outcomes as ho
from backend.voice import hypothesis_lattice as hl

REPLAY = {"enabled": True, "min_records": 2, "min_sessions": 2,
          "lock_min_confidence": {"min": 0.85, "max": 0.98, "step": 0.01}}
CORRECTIONS = {"max_phrases": 4, "min_sessions": 2, "min_token_chars": 3, "implicit_min_confidence": 0.8,
               "implicit_min_snr_db": 20}
LATTICE = {"lock_min_confidence": 0.9, "wake_junction_words": 2}


@pytest.fixture(autouse=True)
def _policy(monkeypatch, tmp_path):
    real = policy_file.section
    sections = {"hearing_policy_replay": REPLAY, "asr_corrections": CORRECTIONS, "asr_lattice": LATTICE}
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(sections[n]))
                        if n in sections else real(n, *a, **k))
    monkeypatch.setattr(hp, "reports_dir", lambda: tmp_path / "reports")
    yield


def rec(session: str, words, confidences, heard: str, meant: str, outcome: str = "rejected_with_correction",
        junction=(), **extra) -> Dict[str, Any]:
    return {"at": time.time(), "session": session, "outcome": outcome, "words": list(words),
            "lattice": [{"confidence": c, "state": "x", "wake_junction": i in junction, "alternatives": 0}
                        for i, c in enumerate(confidences)],
            "pairs": [{"heard": heard, "meant": meant, "kind": "substitution", "numeric": False,
                       "wake_junction": False}], **extra}


# "jarvis open the nodes": "nodes" (0.93, sure enough to lock at 0.9) was "notes".
SURE_BUT_WRONG = ("jarvis", "open", "the", "nodes"), (0.99, 0.97, 0.96, 0.93)


def rows(n: int = 2, confidences=SURE_BUT_WRONG[1], **kw) -> List[Dict[str, Any]]:
    return [rec(f"s{i}", SURE_BUT_WRONG[0], confidences, "nodes", "notes", **kw) for i in range(n)]


# -- the evidence ----------------------------------------------------------------------------------

def test_the_corrected_words_are_found_where_they_were_heard():
    r = rec("s", ("jarvis", "had", "a", "reminder", "for", "it"), [0.9] * 6, "for it", "four fifteen")
    assert hp._corrected(r) == [4, 5]
    assert hp._corrected(dict(r, pairs=[{"heard": "", "meant": "a"}, {"heard": "reminder", "meant": "reminder"},
                                        {"heard": "missing", "meant": "y"}, "junk"])) == []   # no change is no correction
    twice = rec("s", ("the", "cat", "saw", "the", "dog"), [0.9] * 5, "the", "a")
    assert hp._corrected(twice) == [0]                                      # where it was heard first


def test_only_verified_outcomes_with_a_whole_lattice_are_evidence():
    good = rows(1)[0]
    unverified = dict(good, outcome="rejected_no")
    torn = dict(good, lattice=good["lattice"][:2])
    unclear = dict(good, outcome="implicit_correction", meant_confidence=0.5, meant_snr_band=">=30")
    nothing_corrected = dict(good, pairs=[])
    found = hp.evidence([good, unverified, torn, unclear, nothing_corrected, "junk"])
    assert found == [("s0", [(0.99, False, False), (0.97, False, False), (0.96, False, False), (0.93, False, True)])]


def test_counts_use_the_lattices_own_lock_rule_and_never_lock_the_junction():
    found = hp.evidence([rec("s", ("jarvis", "set", "a"), (0.99, 0.95, 0.8), "set", "sat", junction=(1,))])
    assert hp.counts(found, Decimal("0.9")) == {"locked_corrected_words": 0, "editable_correct_words": 1}
    found = hp.evidence(rows(1))
    assert hp.counts(found, Decimal("0.9")) == {"locked_corrected_words": 1, "editable_correct_words": 0}
    assert hp.counts(found, Decimal("0.94")) == {"locked_corrected_words": 0, "editable_correct_words": 0}
    assert hp.counts(found, Decimal("0.97")) == {"locked_corrected_words": 0, "editable_correct_words": 1}
    assert hl.is_locked(0.9, at_junction=False, lock_min_confidence=0.9)            # at the bar: locked
    assert not hl.is_locked(0.99, at_junction=True, lock_min_confidence=0.9)


# -- the replay ----------------------------------------------------------------------------------------

def test_the_least_bar_that_locks_no_corrected_word_is_proposed():
    finding = hp.replay(rows(), current=0.9)
    assert finding["at_current"]["locked_corrected_words"] == 2 and finding["proposed"] == 0.94
    assert finding["at_proposed"] == {"locked_corrected_words": 0, "editable_correct_words": 0}
    assert finding["evidence"] == {"records": 2, "runs": 2} and finding["unreachable"] is False


def test_the_current_bar_is_read_from_the_lattice_policy():
    assert hp.replay(rows())["current"] == 0.9


def test_nothing_is_proposed_when_no_corrected_word_was_locked():
    finding = hp.replay(rows(confidences=(0.99, 0.97, 0.96, 0.6)), current=0.9)
    assert finding["proposed"] is None and finding["unreachable"] is False
    assert finding["at_current"]["locked_corrected_words"] == 0


def test_a_bar_the_envelope_cannot_reach_is_reported_as_such():
    finding = hp.replay(rows(confidences=(0.99, 0.97, 0.96, 0.985)), current=0.9)
    assert finding["proposed"] is None and finding["unreachable"] is True


def test_nothing_locked_at_the_envelopes_top_is_not_unreachable():
    finding = hp.replay(rows(confidences=(0.99, 0.97, 0.96, 0.6)), current=0.98)
    assert finding["proposed"] is None and finding["unreachable"] is False


def test_a_bar_set_above_the_envelope_that_locks_nothing_is_neither_proposed_nor_unreachable():
    """The operator set the bar higher than the envelope (0.99): nothing corrected
    is locked there, though every envelope bar would lock the 0.985 word."""
    finding = hp.replay(rows(confidences=(0.995, 0.997, 0.996, 0.985)), current=0.99)
    assert finding["at_current"]["locked_corrected_words"] == 0
    assert finding["proposed"] is None and finding["unreachable"] is False


def test_only_a_raise_is_ever_proposed(monkeypatch):
    monkeypatch.setitem(REPLAY, "lock_min_confidence", {"min": 0.85, "max": 0.98, "step": 0.01})
    finding = hp.replay(rows(confidences=(0.99, 0.97, 0.96, 0.93)), current=0.95)
    assert finding["proposed"] is None                                    # 0.95 locks nothing corrected already


@pytest.mark.parametrize("change", [{"min_records": 3}, {"min_sessions": 3}, {"enabled": False}])
def test_thin_evidence_or_switched_off_reports_nothing(monkeypatch, change):
    for k, v in change.items():
        monkeypatch.setitem(REPLAY, k, v)
    assert hp.replay(rows(), current=0.9) is None


def test_one_run_is_never_enough():
    assert hp.replay([rec("s1", *SURE_BUT_WRONG, "nodes", "notes")] * 3, current=0.9) is None


@pytest.mark.parametrize("bad", [{}, dict(REPLAY, min_records=0), dict(REPLAY, lock_min_confidence={"min": 0.9,
                                 "max": 0.8, "step": 0.01}), dict(REPLAY, lock_min_confidence={"min": 0.8, "max": 1.2,
                                 "step": 0.01}), dict(REPLAY, lock_min_confidence={"min": 0.8, "max": 0.9, "step": 0})])
def test_a_policy_that_does_not_hold_replays_nothing(monkeypatch, bad):
    monkeypatch.setattr(policy_file, "section", lambda n, *a, b=bad, **k: json.loads(json.dumps(b)))
    assert hp.policy() is None and hp.replay(rows(), current=0.9) is None


def test_the_shipped_policy_holds(monkeypatch):
    monkeypatch.undo()
    found = hp.policy()
    assert found is not None and found["min"] <= Decimal(str(hl.policy()["lock_min_confidence"])) <= found["max"]


def test_a_replay_that_cannot_read_reports_nothing(monkeypatch):
    monkeypatch.setattr(ho, "records", lambda now=None: 1 / 0)
    assert hp.replay(current=0.9) is None


# -- the report ----------------------------------------------------------------------------------------

def test_the_report_states_the_finding_the_exact_change_and_why_clear_turns_are_unaffected():
    text = hp.markdown(hp.replay(rows(), current=0.9))
    assert "2 word(s) the user corrected were locked" in text and "lock_min_confidence: 0.94   # was 0.9" in text
    assert "not applied" in text and "Clear turns are unaffected by construction" in text
    assert "envelope itself" in hp.markdown(hp.replay(rows(confidences=(0.99, 0.97, 0.96, 0.985)), current=0.9))
    assert "no change is proposed" in hp.markdown(hp.replay(rows(confidences=(0.99, 0.97, 0.96, 0.6)), current=0.9))


def test_a_finding_is_filed_once_owner_only_and_the_policy_is_never_written(tmp_path):
    policy_path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    before = policy_path.read_bytes()
    finding = hp.replay(rows(), current=0.9)
    path = hp.file_report(finding)
    assert path is not None and path.suffix == ".json" and path.with_suffix(".md").exists()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and json.loads(path.read_text())["proposed"] == 0.94
    assert hp.file_report(finding) is None                                # the same finding: filed already
    changed = hp.replay(rows(3), current=0.9)
    assert changed["digest"] != finding["digest"] or hp.file_report(changed) is None
    assert hp.file_report(None) is None
    assert policy_path.read_bytes() == before


def test_the_command_prints_the_report_and_files_it(monkeypatch, capsys):
    monkeypatch.setattr(ho, "records", lambda now=None: rows())
    assert hp.main([]) == 0
    out = capsys.readouterr().out
    assert "Proposed change" in out and "Filed:" in out
    assert hp.main([]) == 0 and "Already filed" in capsys.readouterr().out
    monkeypatch.setattr(ho, "records", lambda now=None: [])
    assert hp.main([]) == 1


def test_the_sensors_pass_files_the_replay(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance.intake.sensors import mishearing_sensor as ms
    from tests.governance.test_mishearing_sensor import SENSOR
    real = policy_file.section
    sections = {"hearing_policy_replay": REPLAY, "asr_corrections": CORRECTIONS, "asr_lattice": LATTICE,
                "mishearing_sensor": SENSOR}
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(sections[n]))
                        if n in sections else real(n, *a, **k))
    monkeypatch.setattr(ho, "records", lambda now=None: rows())
    filed: List[Any] = []
    monkeypatch.setattr(hp, "file_report", lambda finding: filed.append(finding))
    from backend.core.ouroboros.governance.intake.sensors import sense_sensor
    asyncio.run(sense_sensor.SenseSensor(ms.HearingSense(), router=None, repo="j", project_root=tmp_path).scan_once())
    assert [f["proposed"] for f in filed] == [0.94]
