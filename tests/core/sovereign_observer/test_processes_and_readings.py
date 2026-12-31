"""Which processes are JARVIS's, and what one sample holds (a fake OS backend)."""
from __future__ import annotations

import os

import pytest

from backend.core.sovereign_observer.processes import SAMPLER, Rates, Roles, Table, child_name
from backend.core.sovereign_observer.readings import Readings, app_name

from .conftest import FakeBackend, policy_settings

ROLES = {"kernel": r"unified_supervisor\.py", "audiod": "jarvis-audiod"}


@pytest.mark.parametrize("args, comm, name", [
    (["/v/bin/python3.11", "-m", "backend.audio.worker", "--x"], "python", "backend.audio.worker"),
    (["/v/bin/python", "-u", "/repo/unified_supervisor.py", "--fast"], "python", "unified_supervisor.py"),
    (["/v/bin/python", "-c", "print(1)"], "python", "python"),
    (["/v/bin/Python", "-m"], "Python", "Python"),
    (["/usr/bin/jarvis-audiod", "--port", "9"], "jarvis-audiod", "jarvis-audiod"),
    ([], "launchd", "launchd"), ([], "", "?"), (["/"], "zsh", "zsh"),
])
def test_a_child_is_named_by_what_it_runs_never_its_arguments(args, comm, name):
    assert child_name(args, comm) == name


def _world() -> FakeBackend:
    b = FakeBackend()
    b.add(100, 1, ["/v/python", "/r/unified_supervisor.py"], footprint_mb=3000)
    b.add(101, 100, ["/v/python", "-m", "backend.vision.worker"], footprint_mb=200)
    b.add(102, 101, ["/usr/bin/ffmpeg", "-i", "secret.wav"], footprint_mb=50)
    b.add(200, 1, ["/usr/bin/jarvis-audiod"], footprint_mb=30)
    b.add(300, 1, ["/Applications/Safari.app/Contents/MacOS/Safari"], footprint_mb=900,
          exe="/Applications/Safari.app/Contents/MacOS/Safari")
    b.add(301, 1, ["/Applications/Mail.app/Contents/MacOS/Mail"], footprint_mb=100,
          exe="/Applications/Mail.app/Contents/MacOS/Mail")
    return b


def test_roots_and_their_descendants_are_jarvis_and_named_by_owner():
    b = _world()
    table = Table(b)
    known = table.refresh()
    roles = Roles(ROLES).assign(known, table.added, os.getpid())
    assert roles == {100: "kernel", 101: "kernel/backend.vision.worker", 102: "kernel/ffmpeg",
                     200: "audiod", os.getpid(): SAMPLER}


def test_the_sight_helper_is_counted_as_jarvis_with_the_policys_own_roles(tmp_path):
    """It is started detached, so it is nobody's child: only its role makes its memory JARVIS's."""
    b = _world()
    b.add(201, 1, ["/r/native/jarvis-sightd", "run", "--parent", "100"], footprint_mb=40)
    table = Table(b)
    assert Roles(policy_settings(tmp_path).roles).assign(table.refresh(), table.added, os.getpid())[201] == "sight"


def test_a_process_is_described_once_and_judged_once():
    b = _world()
    table, roles = Table(b), Roles(ROLES)
    roles.assign(table.refresh(), table.added, os.getpid())
    before = b.calls["info"]
    assert roles.assign(table.refresh(), table.added, os.getpid())[100] == "kernel"
    assert table.added == [] and b.calls["info"] == before


def test_another_users_process_is_not_asked_about_again():
    b = _world()
    table = Table(b)
    real_info = b.info
    b.info = lambda pid: None if pid == 300 else real_info(pid)
    table.refresh()
    asked = []
    b.info = lambda pid: asked.append(pid) or real_info(pid)
    table.refresh()
    assert 300 not in asked and 300 in table.unreadable
    del b.procs[300]
    table.refresh()
    assert 300 not in table.unreadable


def test_an_exited_process_is_dropped_and_a_reused_id_is_judged_afresh():
    b = _world()
    table, roles = Table(b), Roles(ROLES)
    roles.assign(table.refresh(), table.added, os.getpid())
    del b.procs[200]
    assert 200 not in roles.assign(table.refresh(), table.added, os.getpid())
    b.add(101, 1, ["/usr/bin/jarvis-audiod"], started=999)          # id 101 reused by a new process
    got = roles.assign(table.refresh(tracked=[101]), table.added, os.getpid())
    assert got[101] == "audiod"                                      # judged afresh: no longer kernel/...
    assert got[102] == "kernel/ffmpeg"                               # its parent died; it is still JARVIS's


def test_a_parent_younger_than_its_child_is_not_its_parent():
    b = FakeBackend()
    b.add(100, 1, ["/r/unified_supervisor.py"], started=50)
    b.add(7, 100, ["/bin/sleep"], started=10)                         # 100 reused after 7 began
    table = Table(b)
    assert 7 not in Roles(ROLES).assign(table.refresh(), table.added, os.getpid())


def test_a_child_keeps_its_role_after_its_parent_dies():
    b = _world()
    table, roles = Table(b), Roles(ROLES)
    roles.assign(table.refresh(), table.added, os.getpid())
    del b.procs[100], b.procs[101]
    b.procs[102]["info"].ppid = 1                                       # reparented to launchd
    assert roles.assign(table.refresh(), table.added, os.getpid())[102] == "kernel/ffmpeg"


def test_rates_need_two_readings_and_never_go_negative():
    r = Rates()
    assert r.of("k", 10.0, {"pageins": 100}) == {"pageins_per_s": None}
    assert r.of("k", 12.0, {"pageins": 300}) == {"pageins_per_s": 100.0}
    assert r.of("k", 13.0, {"pageins": 0}) == {"pageins_per_s": 0.0}
    assert r.of("k", 13.0, {"pageins": 50}) == {"pageins_per_s": None}
    r.keep(["other"])
    assert r.of("k", 20.0, {"pageins": 9}) == {"pageins_per_s": None}


def test_a_counter_the_os_does_not_keep_has_no_rate_and_never_reads_as_zero():
    """Windows keeps no per-process hard-fault or wakeup count: None, never 0 ("nothing happened")."""
    r = Rates()
    r.of("k", 10.0, {"pageins": None, "cpu_ms": 0.0})
    assert r.of("k", 12.0, {"pageins": None, "cpu_ms": 40.0}) == {"pageins_per_s": None, "cpu_ms_per_s": 20.0}
    r.of("j", 10.0, {"pageins": None})
    assert r.of("j", 12.0, {"pageins": 8}) == {"pageins_per_s": None}       # no earlier count to compare


# -- a sample ------------------------------------------------------------------

def _readings(tmp_path, b, **changes):
    s = policy_settings(tmp_path, roles=ROLES, libs_interval_s=10.0, context_interval_s=5.0, context_top=1,
                        **changes)
    return Readings(s, b)


def test_a_sample_holds_every_jarvis_process_with_its_figures(tmp_path):
    b = _world()
    r = _readings(tmp_path, b)
    row, faults, _ = r.sample(0.0)
    procs = {p["pid"]: p for p in row["procs"]}
    assert set(procs) == {100, 101, 102, 200, os.getpid()} and faults == []
    assert procs[100]["footprint_mb"] == 3000.0 and procs[100]["role"] == "kernel"
    assert procs[100]["cpu_ms_per_s"] is None
    b.procs[100]["usage"].cpu_ns, b.procs[100]["usage"].footprint = 2e9, 3100 * 1024 * 1024
    row, _, signals = r.sample(2.0)
    assert {p["pid"]: p for p in row["procs"]}[100]["cpu_ms_per_s"] == 1000.0
    assert signals.footprint_mb_per_s == 50.0


def test_the_slow_readings_run_on_their_own_interval(tmp_path):
    b = _world()
    r = _readings(tmp_path, b)
    assert {"libs", "context"} <= set(r.sample(0.0)[0])
    later = r.sample(4.9)[0]
    assert "libs" not in later and "context" not in later and "system" in later
    assert "context" in r.sample(5.0)[0] and "libs" not in r.sample(5.0)[0]
    assert "libs" in r.sample(10.0)[0]


def test_libs_name_the_families_mapped(tmp_path):
    b = _world()
    libs = {row["pid"]: row for row in _readings(tmp_path, b).sample(0.0)[0]["libs"]}
    assert libs[100]["families"] == ["numpy"] and libs[100]["mapped_files"] == 2
    assert os.getpid() not in libs                                     # unreadable: left out


def test_context_is_the_largest_other_apps_and_never_jarvis(tmp_path):
    b = _world()
    assert _readings(tmp_path, b).sample(0.0)[0]["context"] == [{"app": "Safari", "footprint_mb": 900.0}]


def test_the_consumer_profile_never_reads_other_apps(tmp_path):
    b = _world()
    row = _readings(tmp_path, b, readings=("procs", "system", "power", "libs")).sample(0.0)[0]
    assert "context" not in row and "exe_path" not in b.calls


def test_a_failing_reading_is_a_fault_row_at_each_doubling_and_the_rest_go_on(tmp_path):
    b = _world()
    b.failing.add("memory")
    r = _readings(tmp_path, b)
    counts = [[f["count"] for f in r.sample(float(i))[1]] for i in range(5)]
    assert counts == [[1], [2], [], [4], []]
    assert "system" not in r.sample(9.0)[0] and r.faults.counts["system"] == 6


def test_the_system_reading_turns_counters_into_rates(tmp_path):
    b = _world()
    r = _readings(tmp_path, b)
    r.sample(0.0)
    b.memory_row = {"pressure_level": 2, "counters": {"pageins": 500, "pageouts": 0, "swapins": 0, "swapouts": 40}}
    row, _, signals = r.sample(2.0)
    assert row["system"]["pageins_per_s"] == 250.0 and row["system"]["swapouts_per_s"] == 20.0
    assert "counters" not in row["system"] and row["system"]["disk_free_gb"] > 0
    assert signals.pageins_per_s == 250.0 and signals.pressure_level == 2


def test_no_procs_reading_means_no_growth_signal(tmp_path):
    b = _world()
    b.failing.add("all_pids")
    assert _readings(tmp_path, b).sample(0.0)[2].footprint_mb_per_s is None


@pytest.mark.parametrize("path, app", [
    ("/Applications/Google Chrome.app/Contents/Frameworks/x.app/Helper", "Google Chrome"),
    ("/usr/local/bin/node", "node"), ("", "?"),
])
def test_an_app_is_named_by_its_bundle(path, app):
    assert app_name(path) == app


def test_a_process_naming_itself_as_its_parent_is_judged_by_its_own_command():
    b = FakeBackend()
    b.add(5, 5, ["/bin/zsh"])
    b.add(6, 6, ["/usr/bin/jarvis-audiod"])
    table = Table(b)
    assert Roles(ROLES).assign(table.refresh(), table.added, os.getpid()) == {6: "audiod", os.getpid(): SAMPLER}


def test_what_is_remembered_shrinks_with_what_runs():
    b = _world()
    table, roles = Table(b), Roles(ROLES)
    roles.assign(table.refresh(), table.added, os.getpid())
    for pid in (101, 102, 300):
        del b.procs[pid]
    roles.assign(table.refresh(), table.added, os.getpid())
    assert len(roles._judged) == len(table.known)


def test_the_sampler_growing_is_not_jarvis_growing(tmp_path):
    b = _world()
    r = _readings(tmp_path, b)
    r.sample(0.0)
    sizes = iter([900 * 1024 * 1024])
    real = b.usage
    b.usage = lambda pid: (type(real(pid))(next(sizes)) if pid == os.getpid() else real(pid))
    assert r.sample(1.0)[2].footprint_mb_per_s == 0.0


# -- privacy by not asking: the consumer profile -------------------------------------

def _consumer(tmp_path, b):
    s = policy_settings(tmp_path, roles=ROLES, discovery="tree", readings=("procs", "system", "power", "libs"))
    return Readings(s, b, root=100)


def test_the_consumer_profile_never_names_another_process(tmp_path):
    b = _world()
    r = _consumer(tmp_path, b)
    rows = [r.sample(float(at))[0] for at in range(3)]
    assert {p["pid"] for p in rows[-1]["procs"]} == {100, 101, 102, os.getpid()}
    assert b.touched <= {100, 101, 102, os.getpid()} and "all_pids" not in b.calls and "exe_path" not in b.calls
    assert {lib["pid"] for lib in rows[0]["libs"]} == {100, 101, 102}


def test_the_tree_finds_new_children_and_keeps_orphans_after_the_kernel_dies(tmp_path):
    b = _world()
    r = _consumer(tmp_path, b)
    r.sample(0.0)
    b.add(103, 100, ["/v/python", "-m", "backend.new"])
    assert 103 in {p["pid"] for p in r.sample(1.0)[0]["procs"]}
    del b.procs[100]
    b.procs[101]["info"].ppid = 1
    assert {p["pid"] for p in r.sample(2.0)[0]["procs"]} == {101, 102, 103, os.getpid()}   # every orphan
    assert b.touched <= {100, 101, 102, 103, os.getpid()}


def test_with_no_kernel_the_tree_holds_only_the_sampler(tmp_path):
    b = _world()
    s = policy_settings(tmp_path, roles=ROLES, discovery="tree", readings=("procs",))
    assert [p["role"] for p in Readings(s, b).sample(0.0)[0]["procs"]] == [SAMPLER]
    assert b.touched == {os.getpid()}


def test_a_process_listed_as_its_own_child_is_visited_once(tmp_path):
    b = FakeBackend()
    b.add(5, 5, ["/r/unified_supervisor.py"])
    b.add(6, 5, ["/bin/sleep"])
    s = policy_settings(tmp_path, roles=ROLES, discovery="tree", readings=("procs",))
    pids = {p["pid"] for p in Readings(s, b, root=5).sample(0.0)[0]["procs"]}
    assert pids == {5, 6, os.getpid()} and b.calls["child_pids"] == 2
