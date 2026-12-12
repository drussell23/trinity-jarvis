"""The quarantine keeps a record for a time, archives it whole, and lets the archive go: by policy.

2026-12-06: the quarantine held 2,584 records, most half a year old, and that
was the number ``/landings`` showed. Nothing ever left it.
"""
from __future__ import annotations

import asyncio
import logging
import os
import stat
import threading
from pathlib import Path

import pytest

from backend.core import autonomy_posture, policy_file
from backend.core.ouroboros.governance import boot_recovery_quarantine as Q
from backend.core.ouroboros.governance import quarantine_retention as R

DAY = 86400
NOW = 1_800_000_000.0                                   # 2027-01-15 UTC
POLICY = {"enabled": True, "archive_after_s": 30 * DAY, "purge_after_s": 365 * DAY, "batch_max": 100}


@pytest.fixture
def store(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "state" / "quarantine"
    monkeypatch.setenv("JARVIS_QUARANTINE_DIR", str(folder))
    for name, value in autonomy_posture.environment(
            {"boot_recovery_quarantine": True, "quarantine_max_per_window": 3, "quarantine_window_s": float(DAY)}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(R, "settings", lambda: R.parse(POLICY))
    return folder


def put(days_old: float, op: str = "op") -> str:
    out = Q.quarantine_op(op, {"n": 1}, "boot_recovery_missing_provenance", now=NOW - days_old * DAY)
    assert out is not None
    return Path(out).name


def names(folder: Path):
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


# -- the policy ----------------------------------------------------------------------------------------------

def test_the_shipped_policy_holds_and_purges_later_than_it_archives():
    found = R.parse(policy_file.section(R.SECTION))
    assert found.enabled is True and found.batch_max >= 1
    assert found.purge_after_s is None or found.purge_after_s > found.archive_after_s > 0


@pytest.mark.parametrize("change", [
    {"enabled": "yes"}, {"enabled": 1}, {"archive_after_s": 0}, {"archive_after_s": -1}, {"archive_after_s": True},
    {"archive_after_s": "30"}, {"archive_after_s": float("inf")}, {"purge_after_s": 30 * DAY},
    {"purge_after_s": 29 * DAY}, {"purge_after_s": False}, {"purge_after_s": float("nan")},
    {"batch_max": 0}, {"batch_max": 1.5}, {"batch_max": True}, {"batch_max": "9"},
])
def test_a_policy_that_does_not_hold_is_refused(change):
    with pytest.raises((ValueError, TypeError)):
        R.parse({**POLICY, **change})


@pytest.mark.parametrize("missing", sorted(POLICY))
def test_every_setting_is_required(missing):
    with pytest.raises(KeyError):
        R.parse({k: v for k, v in POLICY.items() if k != missing})


def test_an_age_without_end_is_refused_even_with_no_purge_age_to_compare_it_with():
    with pytest.raises(ValueError, match="archive_after_s is not a number above zero"):
        R.parse({**POLICY, "archive_after_s": float("inf"), "purge_after_s": None})


def test_the_bounds_themselves_are_allowed():
    found = R.parse({**POLICY, "archive_after_s": 0.5, "purge_after_s": None, "batch_max": 1})
    assert (found.archive_after_s, found.purge_after_s, found.batch_max) == (0.5, None, 1)
    assert R.parse({**POLICY, "purge_after_s": 30 * DAY + 1}).purge_after_s == 30 * DAY + 1


def test_a_policy_that_does_not_hold_sweeps_nothing_and_says_so(store, monkeypatch, caplog):
    old = put(200)
    monkeypatch.undo()                                                     # the real settings() again ...
    monkeypatch.setenv("JARVIS_QUARANTINE_DIR", str(store))
    monkeypatch.setattr(policy_file, "section", lambda name: {"enabled": True})
    caplog.set_level(logging.WARNING, logger=R.logger.name)
    assert R.settings() is None and R.sweep(now=NOW) == R.Swept()
    assert names(store) == [old] and "does not hold (KeyError" in caplog.text


def test_settings_reads_its_own_section(monkeypatch):
    asked = []
    monkeypatch.setattr(policy_file, "section", lambda name: asked.append(name) or dict(POLICY))
    assert R.settings() == R.parse(POLICY) and asked == ["quarantine_retention"]


def test_a_switched_off_policy_sweeps_nothing(store, monkeypatch):
    old = put(200)
    monkeypatch.setattr(R, "settings", lambda: R.parse({**POLICY, "enabled": False}))
    assert R.sweep(now=NOW) == R.Swept() and names(store) == [old]


# -- the time in a name --------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, at", [
    ("1700000000_op-1.json", 1700000000), ("5_x.json", 5), ("0_x.json", 0),
    ("op-1.json", None), ("_op.json", None), ("17x_op.json", None), ("1700000000.json", None),
    ("-5_op.json", None), ("١٢٣_op.json", None), ("", None), ("1700000000", None),
])
def test_the_time_is_the_whole_number_before_the_first_underscore(name, at):
    assert R.stamp(name) == at


# -- archiving -----------------------------------------------------------------------------------------------

def test_an_old_record_is_moved_whole_to_its_month_and_a_young_one_stays(store):
    old, young = put(200, "old"), put(3, "young")
    before = (store / old).read_bytes()
    assert R.sweep(now=NOW) == R.Swept(archived=1)
    month = store / "archive" / "2026-06"
    assert names(store) == [young, "archive"] and names(month) == [old]
    assert (month / old).read_bytes() == before
    for path in (store / "archive", month):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert stat.S_IMODE((month / old).stat().st_mode) == 0o600
    assert Q.count() == 1 and R.archived() == 1


def test_the_age_bound_is_strict_and_read_from_the_name_not_the_file_clock(store):
    at_bound, past = put(30, "a"), put(30.001, "b")
    os.utime(store / at_bound, (1.0, 1.0))                                 # an ancient file clock changes nothing
    os.utime(store / past, (NOW, NOW))                                     # nor does a fresh one
    assert R.sweep(now=NOW) == R.Swept(archived=1)
    assert names(store) == [at_bound, "archive"]


def test_records_go_to_the_month_of_their_own_time_in_utc(store):
    first = Q.quarantine_op("a", {}, "r", now=1782863999.0)                # 2026-06-30 23:59:59 UTC
    second = Q.quarantine_op("b", {}, "r", now=1782864000.0)               # 2026-07-01 00:00:00 UTC
    assert R.sweep(now=NOW).archived == 2
    assert names(store / "archive") == ["2026-06", "2026-07"]
    assert names(store / "archive" / "2026-06") == [Path(first).name]
    assert names(store / "archive" / "2026-07") == [Path(second).name]


def test_a_record_inside_the_storm_breakers_window_is_never_archived(store, monkeypatch):
    monkeypatch.setattr(R, "settings", lambda: R.parse({**POLICY, "archive_after_s": 60.0, "purge_after_s": None}))
    for i in range(5):
        put(0.5, f"op-{i}")                                                # 12 h old: past 60 s, inside the 1-day window
    was = Q.storm(now=NOW)
    assert was and R.sweep(now=NOW) == R.Swept()
    assert Q.storm(now=NOW) == was and Q.count() == 5


def test_with_no_breaker_declared_the_policys_age_alone_decides(store, monkeypatch):
    monkeypatch.delenv("JARVIS_QUARANTINE_WINDOW_S", raising=False)
    monkeypatch.setattr(Q, "_bound", lambda: None)
    monkeypatch.setattr(R, "settings", lambda: R.parse({**POLICY, "archive_after_s": 60.0, "purge_after_s": None}))
    put(0.5)
    assert R.sweep(now=NOW) == R.Swept(archived=1)


def test_a_posture_that_cannot_be_read_is_no_breaker(store, monkeypatch):
    def broken():
        raise RuntimeError("posture")
    monkeypatch.setattr(Q, "_bound", broken)
    put(200)
    assert R.sweep(now=NOW) == R.Swept(archived=1)


def test_a_record_from_the_future_and_one_without_a_time_are_left_and_the_latter_counted(store):
    future = put(-5, "future")
    (store / "op-undated.json").write_text("{}")
    (store / Q.STORM_MARK).write_text("1.0")
    assert R.sweep(now=NOW) == R.Swept(undated=1)
    assert names(store) == sorted([future, "op-undated.json", Q.STORM_MARK])


def test_a_pass_takes_the_oldest_first_up_to_its_bound_and_says_what_it_left(store, monkeypatch, caplog):
    monkeypatch.setattr(R, "settings", lambda: R.parse({**POLICY, "batch_max": 2}))
    kept = [put(100 + i, f"op-{i}") for i in range(5)]                     # op-4 is the oldest
    caplog.set_level(logging.INFO, logger=R.logger.name)
    assert R.sweep(now=NOW) == R.Swept(archived=2, left=3)
    assert names(store) == sorted(kept[:3] + ["archive"])
    assert "archived 2, deleted 0 from the archive; 3 left for the next pass" in caplog.text
    assert R.sweep(now=NOW) == R.Swept(archived=2, left=1) and R.sweep(now=NOW) == R.Swept(archived=1)
    assert Q.count() == 0 and R.archived() == 5


def test_a_pass_with_nothing_to_do_says_nothing_and_makes_no_archive(store, caplog):
    put(3)
    caplog.set_level(logging.INFO, logger=R.logger.name)
    assert R.sweep(now=NOW) == R.Swept() and not (store / "archive").exists()
    assert [r for r in caplog.records if r.name == R.logger.name] == []


def test_no_quarantine_folder_is_nothing_to_do_and_none_is_made(store):
    assert R.sweep(now=NOW) == R.Swept() and not store.exists()
    assert R.archived() == 0 and R.said() == ""


def test_a_record_another_pass_already_moved_is_neither_archived_nor_failed(store, monkeypatch):
    put(200)
    real = os.replace

    def gone(src, dst):
        real(src, dst)
        raise FileNotFoundError(src)
    monkeypatch.setattr(R.os, "replace", gone)
    assert R.sweep(now=NOW) == R.Swept()


def test_a_record_that_cannot_be_moved_stays_where_it_was_and_is_counted(store, monkeypatch, caplog):
    stuck, fine = put(200, "stuck"), put(201, "fine")
    real = os.replace

    def refuse(src, dst):
        if "stuck" in str(src):
            raise PermissionError("no")
        real(src, dst)
    monkeypatch.setattr(R.os, "replace", refuse)
    caplog.set_level(logging.WARNING, logger=R.logger.name)
    assert R.sweep(now=NOW) == R.Swept(archived=1, failed=1)
    assert names(store) == sorted([stuck, "archive"]) and f"{stuck} was not archived (PermissionError" in caplog.text
    assert fine in names(store / "archive" / "2026-06")


def test_two_passes_at_once_archive_each_record_once(store):
    kept = [put(100 + i, f"op-{i}") for i in range(40)]
    results, go = [], threading.Barrier(4)

    def run():
        go.wait(10)
        results.append(R.sweep(now=NOW))
    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.archived for r in results) == 40 and sum(r.failed for r in results) == 0
    assert Q.count() == 0 and R.archived() == 40
    assert sorted(p.name for p in R._archived_records()) == sorted(kept)


# -- letting the archive go ----------------------------------------------------------------------------------

def archive_one(store, days_old: float, op: str) -> Path:
    name = put(days_old, op)
    at = R.stamp(name)
    month = store / "archive" / R._month(at)
    month.mkdir(parents=True, exist_ok=True)
    os.replace(store / name, month / name)
    return month / name


def test_an_archived_record_past_the_purge_age_is_deleted_and_its_empty_month_removed(store):
    gone, stays = archive_one(store, 400, "gone"), archive_one(store, 100, "stays")
    assert R.sweep(now=NOW) == R.Swept(purged=1)
    assert not gone.exists() and not gone.parent.exists() and stays.exists()


def test_the_purge_bound_is_strict(store):
    at_bound, past = archive_one(store, 365, "a"), archive_one(store, 365.001, "b")
    assert R.sweep(now=NOW) == R.Swept(purged=1) and at_bound.exists() and not past.exists()


def test_with_no_purge_age_the_archive_is_kept_for_good(store, monkeypatch):
    monkeypatch.setattr(R, "settings", lambda: R.parse({**POLICY, "purge_after_s": None}))
    kept = archive_one(store, 4000, "ancient")
    assert R.sweep(now=NOW) == R.Swept() and kept.exists()


def test_a_record_is_never_archived_and_deleted_in_one_pass(store):
    name = put(4000, "ancient")
    assert R.sweep(now=NOW) == R.Swept(archived=1)                         # deleting ran before it was archived
    assert R.archived() == 1
    assert R.sweep(now=NOW) == R.Swept(purged=1) and R.archived() == 0 and name not in names(store)


def test_archiving_and_deleting_share_one_pass_bound(store, monkeypatch):
    monkeypatch.setattr(R, "settings", lambda: R.parse({**POLICY, "batch_max": 3}))
    for i in range(4):
        archive_one(store, 400 + i, f"dead-{i}")
    put(100, "a"), put(101, "b")
    assert R.sweep(now=NOW) == R.Swept(archived=2, purged=1, left=3)
    assert R.sweep(now=NOW) == R.Swept(purged=3)


def test_deleting_takes_the_oldest_month_first(store, monkeypatch):
    monkeypatch.setattr(R, "settings", lambda: R.parse({**POLICY, "batch_max": 1}))
    newer, older = archive_one(store, 400, "newer"), archive_one(store, 500, "older")
    assert R.sweep(now=NOW) == R.Swept(purged=1, left=1) and newer.exists() and not older.exists()


def test_an_archived_file_without_a_time_is_never_deleted(store):
    kept = archive_one(store, 400, "x").parent / "no-time.json"
    kept.write_text("{}")
    assert R.sweep(now=NOW) == R.Swept(purged=1) and kept.exists() and kept.parent.exists()


def test_an_archived_record_that_cannot_be_deleted_is_counted_and_one_already_gone_is_not(store, monkeypatch, caplog):
    stuck, vanishing = archive_one(store, 400, "stuck"), archive_one(store, 401, "vanishing")
    real = Path.unlink

    def unlink(self, *a, **k):
        if "stuck" in self.name:
            raise PermissionError("no")
        real(self, *a, **k)
        raise FileNotFoundError(self)
    monkeypatch.setattr(Path, "unlink", unlink)
    caplog.set_level(logging.WARNING, logger=R.logger.name)
    assert R.sweep(now=NOW) == R.Swept(failed=1)
    assert stuck.exists() and not vanishing.exists() and "was not deleted (PermissionError" in caplog.text


def test_a_month_that_still_holds_something_is_kept(store):
    gone = archive_one(store, 400, "gone")
    (gone.parent / "notes.txt").write_text("the operator's")
    assert R.sweep(now=NOW) == R.Swept(purged=1) and (gone.parent / "notes.txt").exists()


# -- what is said --------------------------------------------------------------------------------------------

def test_the_header_says_what_is_held_and_what_is_archived(store):
    assert R.said() == ""
    put(3, "young")
    assert R.said() == "quarantined 1"
    put(200, "old")
    R.sweep(now=NOW)
    assert R.said() == "quarantined 1 (1 archived)"
    for path in store.glob("*.json"):
        path.unlink()
    assert R.said() == "quarantined 0 (1 archived)"


def test_an_archive_that_cannot_be_listed_counts_as_none(store, monkeypatch):
    archive_one(store, 100, "x")

    def broken():
        raise OSError("unreadable")
    monkeypatch.setattr(R, "_archived_records", broken)
    assert R.archived() == 0


def test_slash_landings_shows_the_archive_beside_the_count(store, tmp_path):
    from backend.core.ouroboros.governance import landings_repl
    put(3, "young"), put(200, "old")
    R.sweep(now=NOW)
    text = asyncio.run(landings_repl.dispatch_landings_command("/landings", repo_root=tmp_path)).text
    assert "quarantined 1 (1 archived)" in text.splitlines()[0]


# -- never raises, off the loop ------------------------------------------------------------------------------

def test_a_pass_that_breaks_is_logged_and_never_raised(store, monkeypatch, caplog):
    put(200)

    def broken(*_a, **_k):
        raise RuntimeError("disk")
    monkeypatch.setattr(R, "_pass", broken)
    caplog.set_level(logging.WARNING, logger=R.logger.name)
    assert R.sweep(now=NOW) == R.Swept() and "the pass did not finish" in caplog.text


def test_the_clock_is_the_real_one_when_none_is_given(store, monkeypatch):
    put(200)
    monkeypatch.setattr(R.time, "time", lambda: NOW)
    assert R.sweep() == R.Swept(archived=1)
    put(200, "again")
    monkeypatch.setattr(R.time, "time", lambda: NOW - 300 * DAY)           # a clock before the record: nothing is old
    assert R.sweep() == R.Swept()


def test_the_pass_runs_off_the_loop_and_a_failure_to_run_it_is_not_raised(store, monkeypatch):
    seen = []
    monkeypatch.setattr(R, "sweep", lambda: seen.append(threading.current_thread()) or R.Swept(archived=7))
    assert asyncio.run(R.sweep_off_loop()) == R.Swept(archived=7)
    assert seen and seen[0] is not threading.main_thread()

    def broken():
        raise RuntimeError("no thread")
    monkeypatch.setattr(R, "sweep", broken)
    assert asyncio.run(R.sweep_off_loop()) == R.Swept()


def test_boot_runs_the_pass_after_reconciliation(monkeypatch):
    from backend.core.ouroboros.governance import governed_loop_service as gls
    order = []

    class Service:
        async def _reconcile_on_boot(self):
            order.append("reconcile")

    async def swept():
        order.append("sweep")
        return R.Swept()
    monkeypatch.setattr(R, "sweep_off_loop", swept)
    asyncio.run(gls.GovernedLoopService._reconcile_then_keep_quarantine(Service()))
    assert order == ["reconcile", "sweep"]


def test_a_reconciliation_that_fails_is_not_followed_by_a_pass(monkeypatch):
    from backend.core.ouroboros.governance import governed_loop_service as gls
    ran = []

    class Service:
        async def _reconcile_on_boot(self):
            raise RuntimeError("ledger")

    async def swept():
        ran.append(1)
    monkeypatch.setattr(R, "sweep_off_loop", swept)
    with pytest.raises(RuntimeError):
        asyncio.run(gls.GovernedLoopService._reconcile_then_keep_quarantine(Service()))
    assert ran == []


def test_start_calls_the_one_seam_that_does_both():
    import inspect
    from backend.core.ouroboros.governance import governed_loop_service as gls
    source = inspect.getsource(gls.GovernedLoopService.start)
    assert "await self._reconcile_then_keep_quarantine()" in source and "self._reconcile_on_boot()" not in source
