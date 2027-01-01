"""The boot-recovery quarantine is private, counted, and bounded by a circuit breaker.

A quarantined payload is a raw ledger entry (0700 folder, 0600 records put
in place whole); its count is shown in the cockpit's header; and more new
records than the run's posture allows is a storm: every landing is held for
the operator, who is told once, across restarts.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.core import autonomy_posture
from backend.core.ouroboros.governance import boot_recovery_quarantine as Q

REASON = "boot_recovery_missing_provenance"


@pytest.fixture
def on(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "state" / "quarantine"
    monkeypatch.setenv("JARVIS_QUARANTINE_DIR", str(folder))
    for name, value in autonomy_posture.environment(
            {"boot_recovery_quarantine": True, "quarantine_max_per_window": 3, "quarantine_window_s": 1000.0}).items():
        monkeypatch.setenv(name, value)
    return folder


def fill(n: int, *, at: float = 5000.0, start: int = 0) -> None:
    for i in range(start, start + n):
        assert Q.quarantine_op(f"op-{i}", {"n": i}, REASON, now=at + i) is not None


# -- private -------------------------------------------------------------------------------------------------

def test_the_folder_is_private_and_each_record_is_private_and_whole(on):
    fill(2)
    assert stat.S_IMODE(on.stat().st_mode) == 0o700
    records = sorted(on.iterdir())
    assert [p.name for p in records] == ["5000_op-0.json", "5001_op-1.json"]            # no temporary file left
    for path in records:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert json.loads(path.read_text())["reason"] == REASON


def test_a_folder_that_was_open_to_others_is_closed_on_the_next_write(on):
    on.mkdir(parents=True)
    os.chmod(on, 0o755)
    fill(1)
    assert stat.S_IMODE(on.stat().st_mode) == 0o700


def test_a_record_that_cannot_be_put_in_place_leaves_nothing_behind_and_never_raises(on, monkeypatch):
    def refused(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(Q.os, "replace", refused)
    assert Q.quarantine_op("op-x", {"a": 1}, REASON, now=5000.0) is None
    assert list(on.iterdir()) == [] and Q.count() == 0


# -- counted -------------------------------------------------------------------------------------------------

def test_the_count_is_the_records_and_never_the_storms_own_mark(on):
    assert Q.count() == 0                                                  # no folder yet
    fill(5)
    assert Q.first_word_of_storm(now=5010.0) is True and (on / Q.STORM_MARK).exists()
    assert Q.count() == 5 and Q.recent(1000.0, now=5010.0) == 5


@pytest.mark.parametrize("now, window, fresh", [(5010.0, 1000.0, 4), (5010.0, 9.0, 3), (5010.0, 10.0, 4),
                                                (9000.0, 1000.0, 0), (5010.0, 0.0, 0)])
def test_recent_counts_by_the_time_in_each_records_name(on, now, window, fresh):
    fill(4)                                                                # at 5000, 5001, 5002, 5003
    assert Q.recent(window, now=now) == fresh


def test_what_cannot_be_listed_counts_as_none(on, monkeypatch):
    fill(2)

    def broken():
        raise OSError("unreadable")
    monkeypatch.setattr(Q, "_records", broken)
    assert Q.count() == 0 and Q.recent(1000.0) == 0 and Q.storm() == ""


# -- bounded ---------------------------------------------------------------------------------------------------

def test_at_the_bound_there_is_no_storm_and_one_more_is(on):
    fill(3)
    assert Q.storm(now=5010.0) == ""
    fill(1, start=3)
    said = Q.storm(now=5010.0)
    assert said.startswith("4 unrollbackable operations were quarantined in the last 1000 s (more than 3)")
    assert "autonomous landings are paused" in said and str(on) in said


def test_old_records_are_not_a_storm(on):
    fill(10)
    assert Q.storm(now=5000.0 + 5000) == "" and Q.count() == 10


@pytest.mark.parametrize("missing", ["JARVIS_QUARANTINE_MAX_PER_WINDOW", "JARVIS_QUARANTINE_WINDOW_S"])
def test_with_no_bound_declared_there_is_no_breaker(on, monkeypatch, missing):
    monkeypatch.delenv(missing)
    fill(50)
    assert Q.storm(now=5010.0) == "" and Q.first_word_of_storm(now=5010.0) is False


def test_the_operator_is_told_once_per_window_even_across_restarts(on):
    fill(3)
    assert Q.first_word_of_storm(now=5010.0) is False                      # no storm: nothing to say
    fill(2, start=3)
    assert Q.first_word_of_storm(now=5010.0) is True
    assert Q.first_word_of_storm(now=5011.0) is False                      # the same boot, again
    import importlib
    again = importlib.reload(Q)                                            # a restart: no memory but the folder
    assert again.first_word_of_storm(now=5500.0) is False
    assert stat.S_IMODE((on / Q.STORM_MARK).stat().st_mode) == 0o600
    again.quarantine_op("op-late", {}, REASON, now=6005.0)                 # still storming a window later
    again.quarantine_op("op-late2", {}, REASON, now=6006.0)
    again.quarantine_op("op-late3", {}, REASON, now=6007.0)
    again.quarantine_op("op-late4", {}, REASON, now=6008.0)
    assert again.first_word_of_storm(now=6011.0) is True                   # a new window: told again, once
    assert again.first_word_of_storm(now=6012.0) is False


def test_a_mark_that_cannot_be_read_is_no_mark(on):
    fill(5)
    on.joinpath(Q.STORM_MARK).write_text("yesterday")
    assert Q.first_word_of_storm(now=5010.0) is True


# -- what a storm does: landings wait for the operator ---------------------------------------------------------------

class Checkout:
    def __init__(self, root: Path) -> None:
        self._repo_root = root

    def detached_checkout(self, sha: str):
        root = self._repo_root

        class Entered:
            async def __aenter__(self):
                return root

            async def __aexit__(self, *_a):
                return False
        return Entered()


def held(mgr: Any, monkeypatch, *, approved: bool = False) -> Optional[tuple]:
    from backend.core.ouroboros.governance import main_promoter, protected_zones as zones, ready_landings

    async def git(root, *args):
        if args[0] == "diff" and "--diff-filter=D" not in args:      # changed; nothing is deleted
            return 0, b"tests/test_x.py\0", b""
        return 0, b"", b""

    async def gate(*_a, **_k):
        return []
    monkeypatch.setattr(zones, "_git", git)
    monkeypatch.setattr(zones, "gate_change", gate)
    monkeypatch.setattr(zones, "holds_this_manifest", lambda root: True)
    monkeypatch.setattr(zones, "is_production_code", lambda changed: [])
    monkeypatch.setattr(ready_landings, "is_approved", lambda root, sha: approved)
    return asyncio.run(main_promoter._held_for_a_person(mgr, "main", "a" * 40))


def test_in_a_storm_a_test_only_landing_that_would_promote_itself_is_held_for_the_operator(on, tmp_path, monkeypatch):
    mgr = Checkout(tmp_path)
    assert held(mgr, monkeypatch) is None                                  # no storm: it promotes itself
    fill(4, at=__import__("time").time() - 10)
    state, why = held(mgr, monkeypatch)
    assert state == "needs_human_review" and "autonomous landings are paused" in why
    assert held(mgr, monkeypatch, approved=True) is None                   # the operator's own stamp still lands


def test_a_protected_zone_refusal_still_comes_first(on, tmp_path, monkeypatch):
    from backend.core.ouroboros.governance import main_promoter, protected_zones as zones
    fill(4, at=__import__("time").time() - 10)

    async def git(root, *args):
        return 0, b"", b""

    async def gate(*_a, **_k):
        return ["touches a protected zone"]
    monkeypatch.setattr(zones, "_git", git)
    monkeypatch.setattr(zones, "gate_change", gate)
    assert asyncio.run(main_promoter._held_for_a_person(Checkout(tmp_path), "main", "b" * 40)) == (
        "protected_zone_refused", "touches a protected zone")


# -- in the cockpit's header -------------------------------------------------------------------------------------

def test_the_header_reports_the_count_and_the_storm_and_says_nothing_when_it_is_off_and_empty(on, monkeypatch):
    from backend.core.ouroboros.battle_test import cockpit_truth as ct
    from backend.core.ouroboros.ui import truth_header as th
    assert ct._quarantine() == {"quarantined": 0}                          # on, empty: said (it is being watched)
    fill(2, at=__import__("time").time() - 10)
    assert ct._quarantine() == {"quarantined": 2}
    fill(3, at=__import__("time").time() - 5, start=2)
    assert ct._quarantine() == {"quarantined": 5, "quarantine_storm": True}
    assert th.line(ct._quarantine()) == "quarantined 5 (STORM: landings paused)"
    monkeypatch.setenv("JARVIS_BOOT_RECOVERY_QUARANTINE_ENABLED", "false")
    assert ct._quarantine()["quarantined"] == 5                            # off, but holding something: still said
    monkeypatch.setenv("JARVIS_QUARANTINE_DIR", str(on.parent / "empty"))
    assert ct._quarantine() == {}


def test_a_new_record_reaches_an_attached_cockpit_without_polling(on, tmp_path):
    """The bridge follows the quarantine FOLDER: a record put in it re-reads the header."""
    import shutil
    import tempfile
    from backend.core.ouroboros.battle_test import cockpit_truth as ct
    from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachBridge
    on.mkdir(parents=True)
    sock_dir = tempfile.mkdtemp(prefix="ovq", dir="/tmp")
    sent: List[Dict[str, Any]] = []

    async def go():
        bridge = CockpitAttachBridge(path=Path(sock_dir) / "a.sock", truth_provider=ct._quarantine,
                                     truth_paths=lambda: [on.resolve()])
        real = bridge._broadcast
        bridge._broadcast = lambda msg: sent.append(msg) or real(msg)      # type: ignore[method-assign]
        assert await bridge.start()
        for _ in range(300):
            if bridge._truth == {"quarantined": 0}:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        fill(1, at=__import__("time").time())
        for _ in range(500):
            if bridge._truth.get("quarantined") == 1:
                break
            await asyncio.sleep(0.01)
        held_now = dict(bridge._truth)
        await bridge.stop()
        return held_now
    try:
        assert asyncio.run(go()) == {"quarantined": 1}
    finally:
        shutil.rmtree(sock_dir, ignore_errors=True)
    assert [m["truth"] for m in sent if m.get("type") == "truth"][-1] == {"quarantined": 1}


def test_boot_recovery_tells_the_operator_of_a_storm_through_the_one_word_gate():
    from backend.core.ouroboros.governance import governed_loop_service
    source = Path(governed_loop_service.__file__).read_text()
    at = source.index("if _brq.first_word_of_storm():")
    block = source[at:at + 700]
    assert 'reason_code="boot_recovery_quarantine_storm"' in block and 'outcome="manual_intervention_required"' in block
    assert source.index("_quarantine_op(") < at                            # after the record is quarantined


# -- what mutation testing showed was unpinned ---------------------------------------------------------------------

def test_a_window_of_zero_is_no_bound(on, monkeypatch):
    monkeypatch.setenv("JARVIS_QUARANTINE_WINDOW_S", "0")
    fill(50)
    assert Q._bound() is None and Q.storm(now=5010.0) == "" and Q.first_word_of_storm(now=5010.0) is False


def test_a_bound_that_cannot_be_read_is_no_storm_and_no_word(on, monkeypatch):
    fill(5)

    def unreadable():
        raise RuntimeError("posture")
    monkeypatch.setattr(Q, "_bound", unreadable)
    assert Q.storm(now=5010.0) == "" and Q.first_word_of_storm(now=5010.0) is False


def test_a_mark_that_cannot_be_written_is_not_a_word(on, monkeypatch):
    fill(5)

    def refused(*_a, **_k):
        raise OSError("read-only")
    monkeypatch.setattr(Q, "_put", refused)
    assert Q.first_word_of_storm(now=5010.0) is False


def test_the_word_is_said_again_only_after_the_whole_window_has_passed(on):
    fill(5)
    assert Q.first_word_of_storm(now=5010.0) is True
    Q.quarantine_op("late-a", {}, REASON, now=6005.0)
    Q.quarantine_op("late-b", {}, REASON, now=6006.0)
    Q.quarantine_op("late-c", {}, REASON, now=6007.0)
    Q.quarantine_op("late-d", {}, REASON, now=6008.0)
    assert Q.first_word_of_storm(now=6010.0) is False                      # exactly one window later: not yet
    assert Q.first_word_of_storm(now=6010.5) is True
