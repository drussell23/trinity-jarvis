"""The observer as the memory verdict's writer: one verdict per sample, and a
fault row (never a crash, never a guess) when it cannot write one."""
from __future__ import annotations

import json
from pathlib import Path

from backend.core import policy_file
from backend.core.sovereign_observer import verdict
from backend.core.sovereign_observer.observer import Observer
from backend.core.sovereign_observer.settings import handover, parse

from .conftest import FakeBackend, policy_settings
from .test_observer_lifecycle import Clock, Rows, Script

STATE = policy_file.section("memory_sovereign")["state"]
#: Both vocabularies, the same 1000 MB of headroom: macOS's page lists and Linux's / Windows's
#: available estimate -- whichever this OS's policy terms name (headroom_terms[sys.platform]).
MEMORY = {"free_mb": 900.0, "inactive_mb": 100.0, "speculative_mb": 0.0, "available_mb": 1000.0,
          "swap_used_mb": 7.0}


def _run(tmp_path: Path, *, boot=lambda: "boot-x", gpu=lambda: {"gpu_in_use_mb": 64.0}, state=STATE):
    clock, b, rows = Clock(), FakeBackend(), Rows()
    b.add(100, 1, ["/r/unified_supervisor.py"], footprint_mb=500)
    b.memory_row.update(MEMORY)
    b.boot_session, b.gpu_memory = boot, gpu
    b.watch = Script(clock, [set(), {"exit"}])
    s = policy_settings(tmp_path, roles={"kernel": "unified_supervisor"}, readings=("procs", "system"),
                        postmortem_tail_s=0.5, state=dict(state or {}), state_path=str(tmp_path / "v" / "state.json"))
    Observer(s, b, rows, kernel_pid=100, clock=clock, pause=clock.pause).run()
    return tmp_path / "v" / "state.json", rows


def test_each_sample_publishes_the_verdict(tmp_path):
    path, rows = _run(tmp_path)
    samples = [row for row in rows.rows if row["kind"] == "sample"]
    state = verdict.decode(path.read_text())
    assert state.generation_seq == len(samples) and state.writer_boot_session_uuid == "boot-x"
    expected = verdict.TierGate(verdict.parse(STATE, 1.0)).observe(1000.0, 0)       # the policy's own bands
    assert state.available_headroom_mb == 1000.0 and state.pressure_tier == expected
    assert (state.wired_gpu_mb, state.swap_used_mb) == (64.0, 7.0)
    assert samples[0]["system"]["gpu_in_use_mb"] == 64.0                 # recorded in the capture too
    assert not [row for row in rows.rows if row["kind"] == "fault"]


def test_no_boot_id_is_a_fault_row_and_no_verdict(tmp_path):
    def refused():
        raise OSError("no sysctl")
    path, rows = _run(tmp_path, boot=refused)
    assert not path.exists()
    assert [row["reading"] for row in rows.rows if row["kind"] == "fault"] == ["verdict"]
    assert rows.rows[0]["kind"] == "session_start" and rows.rows[-1]["kind"] == "session_end"


def test_a_failing_reading_is_a_fault_and_the_recording_goes_on(tmp_path):
    def broken():
        raise OSError("no IOKit")
    path, rows = _run(tmp_path, gpu=broken)
    assert not path.exists()                                           # the system reading failed whole
    assert rows.rows[-1]["kind"] == "session_end" and rows.rows[-1]["faults"]["system"] >= 1


def test_without_a_state_section_nothing_is_published(tmp_path):
    path, rows = _run(tmp_path, state=None)
    assert not path.exists() and not (tmp_path / "v").exists()


def test_the_state_section_survives_the_handover_to_the_observer(tmp_path):
    raw = {**policy_file.section("memory_sovereign")["observer"], "state": STATE}
    s = parse(raw, out_dir=str(tmp_path), lock_path=str(tmp_path / "l"), state_path=str(tmp_path / "s.json"))
    again = parse(json.loads(json.dumps(handover(s))))
    assert again.state == s.state == STATE and again.state_path == s.state_path
    assert verdict.parse(again.state, again.calm_interval_s).lease_ttl_s == 3 * again.calm_interval_s


def test_a_wrong_state_section_is_refused_before_the_observer_starts(tmp_path):
    raw = {**policy_file.section("memory_sovereign")["observer"], "state": {**STATE, "tiers": []}}
    try:
        parse(raw, out_dir=str(tmp_path), lock_path=str(tmp_path / "l"))
    except ValueError as exc:
        assert "tiers" in str(exc)
    else:
        raise AssertionError("a state section without tiers was taken")
