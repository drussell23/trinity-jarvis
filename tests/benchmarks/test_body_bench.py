"""The body benchmark: a clean start is judged, phases are walked, and the figures add up."""
from __future__ import annotations

import copy
import json
import os
import sys

import pytest

from backend.core import measured_run, policy_file
from scripts.benchmarks.body import __main__ as cli
from scripts.benchmarks.body import figures, guide, preflight, report, runs, waterfall
from scripts.benchmarks.sight import host
from scripts.benchmarks.sight.settings import Refused

CLEAN = {"uptime_hours": 0.4, "swap_used_mb": 0.0, "pressure_level": 1, "free_pct": 70, "compressor_mb": 200.0,
         "load_per_cpu": 0.2, "busy": {}, "large": {}, "beside": [], "power": {"low_power": False}}


@pytest.fixture
def kept(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "root", lambda: tmp_path)
    return tmp_path


# ---------------------------------------------------------------- preflight
def test_a_freshly_restarted_mac_is_clean():
    assert preflight.judge(CLEAN, measured_run.section("preflight")) == ([], [])


@pytest.mark.parametrize("change, said", [({"swap_used_mb": 9431.0}, "swap"), ({"pressure_level": 2}, "pressure"),
                                          ({"load_per_cpu": 4.8}, "load"), ({"beside": [["tests", 42]]}, "tests is running")])
def test_what_would_be_mistaken_for_jarvis_refuses_the_run(change, said):
    refusals, _ = preflight.judge({**CLEAN, **change}, measured_run.section("preflight"))
    assert len(refusals) == 1 and said in refusals[0]


def test_an_old_boot_a_large_app_and_low_power_are_said_not_refused():
    refusals, warnings = preflight.judge({**CLEAN, "uptime_hours": 758.0, "large": {"cpptools": 1400.0 + 200},
                                          "power": {"low_power": True}}, measured_run.section("preflight"))
    assert refusals == [] and len(warnings) == 3


def test_a_bound_missing_from_the_policy_is_named_never_assumed():
    policy = copy.deepcopy(dict(measured_run.section("preflight")))
    del policy["refuse"]["swap_used_mb"]
    with pytest.raises(ValueError, match="swap_used_mb"):
        preflight.judge(CLEAN, policy)


@pytest.mark.parametrize("spent, seconds", [("0:03.76", 3.76), ("77:13.50", 4633.5), ("2:00:01.00", 7201.0), ("1-02:00:00.00", 93600.0)])
def test_ps_time_is_read_in_seconds(spent, seconds):
    assert preflight._seconds(spent) == pytest.approx(seconds)


def test_a_watched_service_is_measured_between_two_looks_and_one_not_seen_is_said():
    names = ["audiomxd", "coreaudiod", "gone", "new"]
    found = preflight._watched({"audiomxd": 3.0, "coreaudiod": 77.0, "gone": 1.0},
                               {"audiomxd": 5.7, "coreaudiod": 77.03, "new": 4.0}, names, 3.0)
    assert found == {"audiomxd": 900, "coreaudiod": 10, "gone": None, "new": None}
    reading = {**CLEAN, "watched": found}
    refusals, warnings = preflight.judge(reading, measured_run.section("preflight"))
    assert refusals == [] and warnings == ["audiomxd is using 900 ms of CPU a second"]
    said = preflight.said({"verdict": "warned", "refusals": [], "warnings": warnings, "reading": reading})
    assert "audiomxd 900 ms/s, coreaudiod 10 ms/s, gone not read" in said


def test_services_that_ps_cannot_list_are_left_out(monkeypatch):
    monkeypatch.setattr(preflight.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no ps")))
    assert preflight._service_cpu(["audiomxd"]) == {}


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS services")
def test_the_macs_own_audio_services_are_readable_here():
    watch = measured_run.section("preflight")["watch"]
    assert "audiomxd" in watch and set(preflight._service_cpu(watch)) == set(watch)


def test_the_live_readings_have_every_field_the_judge_and_the_text_read():
    reader = host.os_reader()
    if reader is None:
        pytest.skip("no memory reader for this OS yet")
    policy = {**measured_run.section("preflight"), "sample_s": 0.2}
    reading = preflight.read(reader, policy)
    assert set(CLEAN) | {"watched"} <= set(reading) and set(reading["watched"]) == set(policy["watch"])
    preflight.judge(reading, policy)
    assert "swap" in preflight.said({"verdict": "clean", "refusals": [], "warnings": [], "reading": reading})


def test_a_dirty_start_is_refused_before_a_run_exists_and_jarvis_is_never_started(kept, monkeypatch, capsys):
    monkeypatch.setattr(preflight, "check", lambda: {"verdict": "refused", "refusals": ["swap"], "warnings": [], "reading": CLEAN})
    monkeypatch.setattr(os, "execve", lambda *a: pytest.fail("JARVIS was started"))
    assert cli.main(["start"]) == cli.EXIT_REFUSED and list(kept.iterdir()) == []
    assert "Restart the Mac" in capsys.readouterr().err


def test_a_clean_start_becomes_the_kernel_with_the_run_in_its_environment(kept, monkeypatch):
    began = {}
    monkeypatch.setattr(preflight, "check", lambda: {"verdict": "clean", "refusals": [], "warnings": [], "reading": CLEAN})
    monkeypatch.setattr(os, "execve", lambda path, argv, env: began.update(argv=argv, env=env))
    monkeypatch.setattr(os, "chdir", lambda path: None)
    cli.main(["start", "--profile", "soak"])
    run = runs.find()
    assert began["argv"][-1].endswith("unified_supervisor.py") and began["env"][measured_run.ENV] == str(run)
    head = runs.head(run)
    assert head["pid"] == os.getpid() and head["profile"] == "soak" and (run / runs.HEAD).stat().st_mode & 0o777 == 0o600


# ---------------------------------------------------------------- the guide
def test_both_profiles_are_whole_and_as_long_as_asked():
    minutes = {name: sum(p["seconds"] for p in guide.phases(name)) / 60 for name in ("benchmark", "soak")}
    assert 10 <= minutes["benchmark"] <= 13 and 40 <= minutes["soak"] <= 45
    with pytest.raises(Refused):
        guide.phases("nope")


def _guide(kept, monkeypatch, **given):
    now = {"t": 0.0}
    said = []
    monkeypatch.setattr(guide, "compressed", lambda policy: [])

    def rest(seconds):
        now["t"] += seconds
    made = guide.Guide(kept, say=said.append, clock=lambda: now["t"], rest=rest,
                       alive=given.get("alive", lambda: True), booted=given.get("booted", lambda: False))
    return made, said, now


def test_every_line_is_said_once_in_order_and_the_phases_are_marked(kept, monkeypatch):
    made, said, now = _guide(kept, monkeypatch, booted=lambda: now_past(20))

    def now_past(seconds):
        return now["t"] >= seconds
    plan = [{"phase": "boot", "seconds": 180, "say": []}, {"phase": "voice", "seconds": 30, "say": ["one", "two", "three"]}]
    assert made.walk(plan) is True
    assert [line.strip() for line in said if "NOW" in line] == ["NOW: one", "NOW: two", "NOW: three"]
    assert 49 <= now["t"] <= 52                                   # the boot ended when the kernel said so, not at 180
    assert [r["phase"] for r in runs.rows(kept / "phases.jsonl")] == ["boot", "voice", "end"]


def test_the_guide_stops_when_jarvis_is_gone(kept, monkeypatch):
    made, _, _ = _guide(kept, monkeypatch, alive=lambda: False)
    assert made.walk(guide.phases("benchmark")) is False
    assert runs.rows(kept / "phases.jsonl")[-1]["whole"] is False


def test_booted_reads_only_new_whole_lines(tmp_path):
    path = tmp_path / "capture.jsonl"
    path.write_text('{"kind":"marker","stage":"backend"}\n{"kind":"marker","stage":"comp')
    ask = guide.booted(lambda: path)
    assert ask() is False
    with path.open("a") as file:
        file.write('lete"}\n')
    assert ask() is True and guide.booted(lambda: None)() is False


def test_top_is_read_with_its_units():
    found = guide.parse_top("PID    MEM   CMPRS COMMAND\n95365  5954M 1452M Blender\n7  2G+ 512K- Google Chrome He\n8 900B 0B x\n")
    assert found[0] == {"pid": 95365, "mem_mb": 5954.0, "compressed_mb": 1452.0, "command": "Blender"}
    assert found[1]["mem_mb"] == 2048.0 and found[1]["compressed_mb"] == 0.5 and found[1]["command"] == "Google Chrome He"


# ---------------------------------------------------------------- the figures
def _sample(at, **mb):
    return {"kind": "sample", "since_s": at, "mono_ns": int(at * 1e9),
            "procs": [{"role": role.replace("__", "/"), "footprint_mb": float(size)} for role, size in mb.items()]}


def test_a_leak_is_a_slope_and_a_steady_weight_is_not():
    policy = {"after_boot_s": 120.0, "min_minutes": 5.0}
    samples = [_sample(t, kernel=1000 + (t / 3600) * 600, audiod=100, kernel__git=5, sampler=12) for t in range(0, 1800, 10)]
    found = figures.memory(samples, policy)
    assert found["kernel"]["mb_per_hour"] == pytest.approx(600, abs=1) and found["audiod"]["mb_per_hour"] == 0.0
    assert found[figures.TOTAL]["peak_mb"] == pytest.approx(1000 + 298 + 5 + 100, abs=2)       # the sampler is not JARVIS
    assert figures.memory(samples[:20], policy)["kernel"]["mb_per_hour"] is None                # too short to say


def test_samples_after_the_kernel_ended_do_not_lower_its_figures():
    found = figures.memory([_sample(1, kernel=3000), _sample(2, audiod=90)], {"after_boot_s": 1.0, "min_minutes": 5.0})
    assert found["kernel"]["last_mb"] == 3000 and found["audiod" if "audiod" in found else "kernel"]


def test_memory_is_split_by_the_phases_the_guide_marked():
    phases = [{"phase": "idle", "mono": 0.0}, {"phase": "voice", "mono": 60.0}, {"phase": "end", "mono": 120.0}]
    found = figures.by_phase([_sample(t, kernel=1000 if t < 60 else 2000) for t in range(0, 120, 5)], phases)
    assert [(row["phase"], row["kernel"]) for row in found] == [("idle", 1000), ("voice", 2000)]


def _stall(ms, end, place="a.py:1 in f", held="code", pid=7, **more):
    return {"kind": "stall", "process": "kernel", "pid": pid, "t": end, "ms": ms, "held": held, "place": place, "at": "x:1 in y", **more}


def test_the_culprits_are_ranked_by_the_time_they_cost():
    stalls = [_stall(100, 10)] * 3 + [_stall(2000, 50, "b.py:9 in g")]
    first, second = figures.freezes(stalls, [])
    assert (first["culprit"], first["count"], first["max_ms"]) == ("b.py:9 in g", 1, 2000)
    assert (second["count"], second["total_ms"], second["p95_ms"]) == (3, 300, 100)


def test_a_collection_is_blamed_on_the_collector_only_when_it_is_the_same_process_and_time():
    pause = {"pid": 7, "t": 100.0, "ms": 900.0}
    assert figures.culprit(_stall(1000, 100.02), [pause]) == "(garbage collection)"
    assert figures.culprit(_stall(1000, 100.02, pid=8), [pause]) == "a.py:1 in f"
    assert figures.culprit(_stall(1000, 105.0), [pause]) == "a.py:1 in f"
    assert "not scheduled" in figures.culprit(_stall(100, 5, "", "idle"), [])
    assert "native" in figures.culprit(_stall(100, 5, "", "unseen"), [])
    assert "waking" in figures.culprit(_stall(100, 5, waking=True), [])


def test_imports_are_added_up_by_package_for_the_kernel_alone():
    rows = [{"kind": "import", "pid": pid, "module": m, "self_ms": 10.0, "self_mb": mb, "shared": False}
            for pid, m, mb in ((7, "torch", 100.0), (7, "torch.nn", 50.0), (7, "numpy", 11.0), (8, "torch", 999.0))]
    assert [(r["package"], r["mb"]) for r in figures.imports(rows, 7)] == [("torch", 150.0), ("numpy", 11.0)]


# ---------------------------------------------------------------- the waterfall
TURN = {"speech": {"endpoint_wait_ms": 256, "finalize_ms": 700.0, "end_of_speech_to_words_ms": 1000.0},
        "milestones": {"speaker_known": -200.0, "fast_first_token": 1500.0, "deep_first_token": 2500.0, "first_line": 1700.0,
                       "first_sound": 1950.0}, "spans": [{"name": "vision.chat", "ms": 800.0}, {"name": "other", "ms": 5.0}]}


def test_the_stages_of_a_turn_add_up_to_the_whole():
    found = waterfall.stages(TURN)
    assert sum(found[name] for name in waterfall.VOICE) == found[waterfall.WHOLE] == 2950.0
    assert found["voice_out"] == 250.0 and found[waterfall.SPEAKER] == -200.0


def test_a_line_said_before_any_model_answered_never_makes_a_negative_stage():
    early = {**TURN, "milestones": {"first_line": 300.0, "fast_first_token": 1500.0, "first_sound": 450.0}}
    found = waterfall.stages(early)
    assert (found["think"], found["first_line"], found["voice_out"]) == (300.0, 0.0, 150.0)
    assert sum(found[name] for name in waterfall.VOICE) == found[waterfall.WHOLE]


def test_a_moment_not_recorded_leaves_the_turn_out_of_that_stage_only():
    old = {"speech": TURN["speech"], "milestones": {"first_sound": 900.0}, "spans": []}
    found = waterfall.voice([TURN, old, {"speech": {}, "milestones": {}}])
    assert found["voice_out"]["n"] == 1 and found["transcribe"]["n"] == 2 and found[waterfall.WHOLE]["n"] == 2


def test_quantiles_of_nothing_are_nothing_and_sight_is_picked_by_name():
    assert waterfall.spread([]) == {"n": 0} and waterfall.spread([5.0])["p99.9"] == 5.0
    assert list(waterfall.named([TURN], waterfall.SIGHT)) == ["vision.chat"]


# ---------------------------------------------------------------- the report
def test_a_whole_run_is_told_beside_the_baseline(kept, tmp_path, monkeypatch):
    run = kept / "r"
    run.mkdir()
    (run / runs.HEAD).write_text(json.dumps({"profile": "soak", "pid": 7, "began": 0.0, "commit": "abc",
                                             "preflight": {"verdict": "refused", "refusals": ["swap"], "warnings": []}}))
    capture = tmp_path / "capture.jsonl"
    rows = [{"schema": "sovereign_sample.v1", "kind": "sample", "why": "boot", "t": float(t), **_part(t)} for t in range(0, 900, 5)]
    capture.write_text("".join(json.dumps(row) + "\n" for row in rows))
    runs.add(run, "loop-stalls", {"kind": "armed", "process": "kernel"})
    runs.add(run, "loop-stalls", _stall(300, 50))
    for name, at in (("idle", 0.0), ("end", 900.0)):
        runs.add(run, "phases", {"phase": name, "mono": at, "whole": True})
    monkeypatch.setattr(report, "capture_of", lambda pid, began: [capture])
    monkeypatch.setattr(report, "_turns", list)
    monkeypatch.setattr(report, "_pauses", lambda *a: [])
    old = {"name": "then", "memory": {"kernel": {"peak_mb": 3849}}, "voice": {"think": {"p50": 2564.2, "n": 23}},
           "sight": {}, "stalls": {"over_ms": 250, "count": 107, "worst_ms": 3220, "minutes": 40}}
    said = report.text(report.measure(run), old)
    for expected in ("DIRTY", "3849", "a.py:1 in f", "baseline 2.67, 3220 ms", "2564.2", "watched: kernel", "Baseline: then"):
        assert expected in said, expected
    assert "NOTHING" in report.text({**report.measure(run), "armed": []}, None)


def _part(t):
    return {k: v for k, v in _sample(t, kernel=1000).items() if k != "kind"}


def test_a_run_whose_jarvis_never_started_says_so(kept, monkeypatch):
    run = runs.create({"profile": "soak", "pid": 7, "began": 0.0, "commit": "", "preflight": {}})
    monkeypatch.setattr(report, "capture_of", lambda pid, began: [])
    with pytest.raises(Refused, match="did JARVIS start"):
        report.measure(run)


def test_the_policy_names_every_part_a_run_reads():
    declared = policy_file.section(measured_run.SECTION)
    assert {"queue", "loop", "imports", "preflight", "compressed", "profiles", "growth", "report", "baseline"} <= set(declared)
