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


def test_an_os_that_keeps_no_compressed_figure_is_told_so_not_shown_a_number():
    reading = {**CLEAN, "compressor_mb": None}
    assert preflight.judge(reading, measured_run.section("preflight")) == ([], [])
    found = {"verdict": "clean", "refusals": [], "warnings": []}
    assert "compressed not read," in preflight.said({**found, "reading": reading})
    assert "compressed 200 MB," in preflight.said({**found, "reading": CLEAN})
    assert "compressed 0 MB," in preflight.said({**found, "reading": {**CLEAN, "compressor_mb": 0.0}})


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


def test_a_guide_cut_short_still_writes_its_end_and_a_last_reading(kept, monkeypatch):
    made, said, now = _guide(kept, monkeypatch)
    monkeypatch.setattr(guide, "compressed", lambda policy: [{"command": "Blender", "compressed_mb": now["t"]}])
    lines = iter(range(3))

    def stopped(line):
        said.append(line)
        if "NOW" in line and next(lines) == 1:
            raise KeyboardInterrupt                               # the operator's Ctrl-C at the second line
    made._say = stopped
    plan = [{"phase": "voice", "seconds": 30, "say": ["one", "two", "three"]}, {"phase": "sight", "seconds": 30, "say": ["x"]}]
    with pytest.raises(KeyboardInterrupt):
        made.walk(plan)
    marks = runs.rows(kept / "phases.jsonl")
    assert [(mark["phase"], mark.get("whole")) for mark in marks] == [("voice", None), ("end", False)]
    # Read at the moment it was cut short (ten seconds in), not at the walk's last reading before that.
    assert now["t"] == 10.0 and runs.rows(kept / "compressed.jsonl")[-1]["top"] == [{"command": "Blender", "compressed_mb": 10.0}]
    assert marks[-1]["mono"] >= runs.rows(kept / "compressed.jsonl")[-1]["mono"]      # the reading, then the end


def test_a_guide_that_finishes_reads_once_more_at_its_end(kept, monkeypatch):
    made, _, now = _guide(kept, monkeypatch)
    monkeypatch.setattr(guide, "compressed", lambda policy: [{"command": "x", "compressed_mb": now["t"]}])
    assert made.walk([{"phase": "idle", "seconds": 5, "say": []}]) is True
    assert runs.rows(kept / "phases.jsonl")[-1]["whole"] is True
    assert runs.rows(kept / "compressed.jsonl")[-1]["top"][0]["compressed_mb"] == now["t"] == 5.0   # at the end, not before
    before = len(runs.rows(kept / "compressed.jsonl"))
    made._read()
    assert before >= 1 and len(runs.rows(kept / "compressed.jsonl")) == before + 1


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
    return {"kind": "sample", "since_s": at, "mono_ns": int(at * 1e9), "t": 5000.0 + at,
            "procs": [{"role": role.replace("__", "/"), "footprint_mb": float(size)} for role, size in mb.items()]}


GROWTH = {"after_boot_s": 120.0, "min_minutes": 5.0, "max_points": 240, "settle_turns": 3}


def test_a_leak_is_a_slope_and_a_steady_weight_is_not():
    samples = [_sample(t, kernel=1000 + (t / 3600) * 600, audiod=100, kernel__git=5, sampler=12) for t in range(0, 1800, 10)]
    found = figures.memory(samples, GROWTH)
    assert found["kernel"]["mb_per_hour"] == pytest.approx(600, abs=1) and found["audiod"]["mb_per_hour"] == 0.0
    assert found["kernel"]["warm_up_mb"] == 0 and found["audiod"]["warm_up_mb"] == 0   # a leak is not a warm-up
    assert found[figures.TOTAL]["peak_mb"] == pytest.approx(1000 + 298 + 5 + 100, abs=2)       # the sampler is not JARVIS
    short = figures.memory(samples[:20], GROWTH)["kernel"]
    assert short["mb_per_hour"] is None and short["warm_up_mb"] is None                         # too short to say


def test_something_loaded_once_is_a_warm_up_not_megabytes_an_hour():
    # A speech model at the first thing said: 340 MB, once, four minutes in. Nothing after it.
    samples = [_sample(t, kernel=1500 + (340 if t >= 240 else 0)) for t in range(0, 1800, 10)]
    found = figures.memory(samples, GROWTH)["kernel"]
    assert (found["warm_up_mb"], found["mb_per_hour"]) == (340, 0.0)
    assert figures.slope([(s["since_s"], 1500 + (340 if s["since_s"] >= 240 else 0)) for s in samples[12:]]) * 3600 > 200
    both = [_sample(t, kernel=1500 + (340 if t >= 240 else 0) + t / 3600 * 120) for t in range(0, 1800, 10)]
    found = figures.memory(both, GROWTH)["kernel"]
    assert found["warm_up_mb"] == 340 and found["mb_per_hour"] == pytest.approx(120, abs=1)   # each told on its own


def test_the_settled_slope_is_the_median_of_the_pairs():
    assert figures.settled_slope([(0, 1.0), (1, 3.0), (2, 5.0)]) == 2.0
    assert figures.settled_slope([(0, 0.0), (1, 0.0), (2, 0.0), (3, 0.0), (4, 900.0)]) == 0.0   # one late step
    assert figures.settled_slope([(0, 1.0), (1, 3.0)]) is None                                    # two points say nothing
    assert figures.settled_slope([(1, 1.0), (1, 2.0), (1, 3.0)]) is None                          # all at one time
    assert figures.settled_slope([]) is None


def test_readings_are_thinned_to_one_for_each_equal_slice_of_time():
    # 100 readings in the first ten seconds, then one every hundred: read as they are, the slope is the burst's.
    dense = [(t / 10.0, 5.0) for t in range(100)] + [(float(t), 9.0) for t in range(100, 1001, 100)]
    found = figures.evenly(dense, 10)
    assert [point[0] for point in found] == [9.9, 100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0, 1000.0]
    assert found[0] == (9.9, 5.0) and found[-1] == (1000.0, 9.0)       # the last reading of each slice
    assert figures.evenly(dense, 1) == [(1000.0, 9.0)] and figures.evenly([], 5) == []
    assert figures.evenly([(3.0, 1.0), (3.0, 2.0)], 4) == [(3.0, 2.0)]                           # no time spanned: the last
    assert len(figures.evenly(dense, 240)) <= 240


def test_no_more_readings_than_the_policy_says_are_fitted(monkeypatch):
    fitted = []
    monkeypatch.setattr(figures, "settled_slope", lambda points: fitted.append(len(points)) or 0.0)
    figures.memory([_sample(t, kernel=1000) for t in range(0, 3600, 2)], {**GROWTH, "max_points": 50})
    assert fitted == [50, 50]                                          # the kernel, and the total


def test_a_run_has_settled_once_the_boot_is_over_and_its_first_turns_are_done():
    samples = [_sample(t, kernel=1000) for t in range(0, 900, 10)]
    whens = [5000.0 + at for at in (60, 200, 300, 400, 500, 600)]      # the first one during the boot
    assert figures.settled_since(samples, whens, GROWTH) == 500.0       # the fourth turn after the boot
    assert figures.settled_since(samples, whens, {**GROWTH, "settle_turns": 1}) == 300.0
    assert figures.settled_since(samples, whens[:4], GROWTH) == 120.0   # fewer turns than that: the end of the boot
    assert figures.settled_since(samples, [], GROWTH) == 120.0 and figures.settled_since([], whens, GROWTH) == 120.0
    assert figures.settled_since(samples, [5000.0 + 505], {**GROWTH, "settle_turns": 0}) == 510.0   # the next sample
    # The sample taken exactly as the boot ended is after the boot, and so is a turn that began that second.
    assert figures.settled_since(samples, [5000.0 + 125], {**GROWTH, "settle_turns": 0}) == 130.0
    assert figures.settled_since(samples, [5000.0 + 120, 5000.0 + 300], {**GROWTH, "settle_turns": 1}) == 300.0


def test_the_warm_up_is_measured_from_the_reading_taken_as_the_boot_ended():
    points = [(float(t), 1000.0 if t <= 120 else 1340.0) for t in range(0, 1800, 10)]
    assert figures.growth(points, GROWTH, 300.0) == {"warm_up_mb": 340, "mb_per_hour": 0.0}


def test_a_sample_taken_as_a_phase_began_is_in_that_phase_and_not_the_one_before():
    phases = [{"phase": "idle", "mono": 0.0}, {"phase": "voice", "mono": 60.0}, {"phase": "end", "mono": 120.0}]
    found = figures.by_phase([_sample(0, kernel=100), _sample(60, kernel=900), _sample(60, kernel=900),
                              _sample(120, kernel=7000), _sample(120, kernel=7000)], phases)
    assert [(row["phase"], row["kernel"]) for row in found] == [("idle", 100), ("voice", 900)]


def test_growth_is_measured_from_where_the_run_settled():
    samples = [_sample(t, kernel=1500 + (340 if t >= 240 else 0)) for t in range(0, 1800, 10)]
    found = figures.memory(samples, GROWTH, 600.0)["kernel"]
    assert (found["warm_up_mb"], found["mb_per_hour"]) == (340, 0.0)    # the warm-up is still what grew since the boot
    assert figures.memory(samples, GROWTH, 1700.0)["kernel"]["mb_per_hour"] is None   # under min_minutes of it left
    assert figures.memory(samples, GROWTH, 1500.0)["kernel"]["mb_per_hour"] is None   # 290 s: just under
    assert figures.memory(samples, GROWTH, 1490.0)["kernel"]["mb_per_hour"] == 0.0    # exactly five minutes


def test_samples_after_the_kernel_ended_do_not_lower_its_figures():
    found = figures.memory([_sample(1, kernel=3000), _sample(2, audiod=90)], {**GROWTH, "after_boot_s": 1.0})
    assert found["kernel"]["last_mb"] == 3000 and found["audiod" if "audiod" in found else "kernel"]


def test_memory_is_split_by_the_phases_the_guide_marked():
    phases = [{"phase": "idle", "mono": 0.0}, {"phase": "voice", "mono": 60.0}, {"phase": "end", "mono": 120.0}]
    found = figures.by_phase([_sample(t, kernel=1000 if t < 60 else 2000) for t in range(0, 120, 5)], phases)
    assert [(row["phase"], row["kernel"]) for row in found] == [("idle", 1000), ("voice", 2000)]


def test_a_guide_that_left_no_end_has_its_last_phase_told_up_to_the_last_sample():
    samples = [_sample(t, kernel=1000 if t < 60 else 2000) for t in range(0, 100, 5)]
    phases = [{"phase": "idle", "mono": 0.0}, {"phase": "voice", "mono": 60.0}]                # stopped mid-voice
    found = figures.by_phase(samples, phases)
    assert [(row["phase"], row["minutes"], row["kernel"]) for row in found] == [("idle", 1.0, 1000), ("voice", 0.6, 2000)]
    assert figures.closed(samples, phases)[-1]["phase"] == figures.END
    whole = [*phases, {"phase": "end", "mono": 80.0, "whole": False}]
    assert figures.closed(samples, whole) == whole                                               # its own end is kept
    assert [row["minutes"] for row in figures.by_phase(samples, whole)] == [1.0, 0.3]


def test_the_last_sample_itself_is_inside_the_last_phase():
    samples = [_sample(0, kernel=1000), _sample(10, kernel=1000), _sample(20, kernel=5000)]
    assert figures.by_phase(samples, [{"phase": "voice", "mono": 15.0}])[0]["kernel"] == 5000
    late = figures.closed(samples, [{"phase": "voice", "mono": 30.0}])                           # marked after the last sample
    assert late[-1]["mono"] > late[0]["mono"]


def test_a_run_no_guide_marked_is_told_as_one_phase():
    samples = [_sample(t, kernel=1000 + t) for t in range(0, 120, 5)]
    found = figures.by_phase(samples, [])
    assert [(row["phase"], row["minutes"]) for row in found] == [(figures.UNMARKED, 1.9)]
    assert found[0]["kernel"] == pytest.approx(1057, abs=3)
    assert figures.by_phase([], []) == [] and figures.closed([], []) == []
    assert figures.by_phase([{"kind": "sample", "since_s": 1, "mono_ns": 10 ** 9}], []) == []     # nothing was measured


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
    runs.add(run, "loop-stalls", {"kind": "armed", "process": "audiod"})
    runs.add(run, "loop-stalls", _stall(300, 50))
    for name, at in (("idle", 0.0), ("end", 900.0)):
        runs.add(run, "phases", {"phase": name, "mono": at, "whole": True})
    reading = {"footprint_mb": 2000.0, "compressed_mb": 0.0}
    for at, phase in ((0.0, "voice"), (60.0, "end")):
        runs.add(run, "memory-attribution", {"kind": "deep", "why": f"phase {phase}", "t": at, "n": 0, "phase": phase,
                                             "before": reading, "after": reading, "cost_ms": 5})
    monkeypatch.setattr(report, "capture_of", lambda pid, began: [capture])
    monkeypatch.setattr(report, "_turns", list)
    monkeypatch.setattr(report, "_pauses", lambda *a: [])
    old = {"name": "then", "memory": {"kernel": {"peak_mb": 3849}}, "voice": {"think": {"p50": 2564.2, "n": 23}},
           "sight": {}, "stalls": {"over_ms": 250, "count": 107, "worst_ms": 3220, "minutes": 40}}
    said = report.text(report.measure(run), old)
    for expected in ("DIRTY", "3849", "a.py:1 in f", "baseline 2.67, 3220 ms", "2564.2", "watched: audiod, kernel", "Baseline: then",
                     "what a turn leaves behind (kernel, once settled): not said: only 0 turns after the boot",
                     "What each block left behind", "warm_up_mb", "Median memory in each phase", "idle"):
        assert expected in said, expected
    assert "No guide ran" not in said and "did not reach the end" not in said
    assert report.measure(run)["armed"] == ["audiod", "kernel"]        # the processes that said so, not the one that stalled
    assert "NOTHING" in report.text({**report.measure(run), "armed": []}, None)


def _recorded(kept, tmp_path, monkeypatch, marks, readings, system=None, began=0.0, turns=()):
    """A fifteen-minute run with these guide marks and compressed readings; its report."""
    run = kept / "r"
    run.mkdir()
    (run / runs.HEAD).write_text(json.dumps({"profile": "soak", "pid": 7, "began": began, "commit": "abc",
                                             "preflight": {"verdict": "clean", "refusals": [], "warnings": []}}))
    capture = tmp_path / "capture.jsonl"
    rows = [{"schema": "sovereign_sample.v1", "kind": "sample", "why": "boot", "t": float(t), **_part(t),
             **({"system": system(t) if callable(system) else system} if system else {})} for t in range(0, 900, 5)]
    capture.write_text("".join(json.dumps(row) + "\n" for row in rows))
    for mark in marks:
        runs.add(run, "phases", mark)
    for reading in readings:
        runs.add(run, "compressed", reading)
    monkeypatch.setattr(report, "capture_of", lambda pid, began: [capture])
    monkeypatch.setattr(report, "_turns", lambda: [{"when": float(when), "speech": {}, "milestones": {}} for when in turns])
    monkeypatch.setattr(report, "_when", lambda turn: turn["when"])
    monkeypatch.setattr(report, "_pauses", lambda *a: [])
    return report.measure(run)


def test_a_run_is_as_long_as_from_its_start_to_its_last_sample_and_its_turns_are_those_inside(kept, tmp_path, monkeypatch):
    found = _recorded(kept, tmp_path, monkeypatch, marks=[], readings=[], began=100.0, turns=(99.0, 100.0, 500.0, 895.0, 896.0))
    assert found["minutes"] == pytest.approx((895.0 - 100.0) / 60.0)
    assert found["turns"] == 3                                         # the one as it began and the one as it ended are inside


def test_swap_grew_by_its_peak_over_where_it_began(kept, tmp_path, monkeypatch):
    found = _recorded(kept, tmp_path, monkeypatch, marks=[], readings=[],
                      system=lambda t: {"compressor_mb": 1.0, "swap_used_mb": 100.0 if t < 300 else 400.0 if t < 600 else 250.0})
    assert found["swap_grew_mb"] == 300


def test_a_run_no_guide_walked_keeps_its_phase_and_compressed_tables(kept, tmp_path, monkeypatch):
    found = _recorded(kept, tmp_path, monkeypatch, marks=[], readings=[],
                      system=lambda t: {"compressor_mb": 2236.6 if t == 895 else 111.5, "swap_used_mb": 896.4})
    said = report.text(found, None)
    assert "111.5" not in said.split("the whole Mac")[1]               # the last sample's, not the first's
    assert found["guided"] is False and found["whole"] is False
    assert "No guide ran" in said and "did not reach the end" not in said
    assert [(row["phase"], row["minutes"], row["kernel"]) for row in found["phases"]] == [(figures.UNMARKED, 14.9, 1000)]
    assert figures.UNMARKED in said                                    # one phase: the whole run
    assert "the whole Mac: no per-app reading was taken" in said and "2236.6" in said and "896.4" in said
    assert "(nothing recorded)" not in said.split("Median memory in each phase")[1].split("swap grew")[0]


def test_a_guide_stopped_early_keeps_what_it_recorded(kept, tmp_path, monkeypatch):
    top = [{"command": "Blender", "pid": 9, "mem_mb": 5954.0, "compressed_mb": 1452.0}]
    found = _recorded(kept, tmp_path, monkeypatch, marks=[{"phase": "boot", "mono": 0.0}, {"phase": "voice", "mono": 300.0}],
                      readings=[{"t": 0.5, "mono": 0.5, "top": [{**top[0], "command": "Safari"}]},
                                {"t": 1.0, "mono": 1.0, "top": top}, {"t": 2.0, "mono": 2.0, "top": []}])
    said = report.text(found, None)
    assert found["guided"] is True and found["whole"] is False
    assert "The guide did not reach the end of its phases: the last one is told as far as it got." in said
    assert "No guide ran" not in said
    assert [(row["phase"], row["minutes"]) for row in found["phases"]] == [("boot", 5.0), ("voice", 9.9)]
    assert "Compressed memory at the last reading (MB, all apps)" in said and "Blender" in said   # the last one that has any
    assert "Safari" not in said                                        # ... and not an earlier one


def test_readings_that_all_came_back_empty_leave_the_whole_macs_figure(kept, tmp_path, monkeypatch):
    found = _recorded(kept, tmp_path, monkeypatch, marks=[{"phase": "boot", "mono": 0.0}],
                      readings=[{"t": 1.0, "mono": 1.0, "top": []}, {"t": 2.0, "mono": 2.0}],
                      system={"compressor_mb": 77.5, "swap_used_mb": 3.0})
    said = report.text(found, None)
    assert "the whole Mac: no per-app reading was taken" in said and "77.5" in said and "(MB, all apps)" not in said


def test_a_run_whose_os_keeps_no_compressed_figure_has_none_recorded(kept, tmp_path, monkeypatch):
    found = _recorded(kept, tmp_path, monkeypatch, marks=[{"phase": "boot", "mono": 0.0}], readings=[],
                      system={"compressor_mb": None, "swap_used_mb": 3.0})
    table = report.text(found, None).split("Compressed memory at the last reading", 1)[1]
    assert table.splitlines()[1].strip() == "nothing recorded"


def test_a_whole_guided_run_says_neither(kept, tmp_path, monkeypatch):
    found = _recorded(kept, tmp_path, monkeypatch, readings=[], system={"compressor_mb": 10.0, "swap_used_mb": 0.0},
                      marks=[{"phase": "idle", "mono": 0.0}, {"phase": "end", "mono": 900.0, "whole": True}])
    said = report.text(found, None)
    assert found["guided"] and found["whole"] and "No guide ran" not in said and "did not reach the end" not in said


def test_the_settled_slope_in_the_report_begins_after_the_first_turns(kept, tmp_path, monkeypatch):
    asked = {}
    monkeypatch.setattr(report, "_when", lambda turn: turn["when"])
    turns = [{"when": float(at)} for at in (200, 300, 400, 500, 600)]
    found_since = figures.settled_since

    def since(samples, whens, bounds):
        asked.update(whens=list(whens), bounds=dict(bounds))
        return found_since(samples, whens, bounds)
    monkeypatch.setattr(figures, "settled_since", since)
    monkeypatch.setattr(figures, "memory", lambda samples, bounds, settled: asked.update(settled=settled) or {})
    assert report._memory([{"kind": "sample", **_part(t), "t": float(t)} for t in range(0, 900, 5)], turns)["memory"] == {}
    assert asked["whens"] == [200.0, 300.0, 400.0, 500.0, 600.0]
    assert set(asked["bounds"]) == {"after_boot_s", "min_minutes", "max_points", "settle_turns"}
    declared = policy_file.section(measured_run.SECTION)["growth"]
    after = sorted(when for when in asked["whens"] if when >= declared["after_boot_s"])[int(declared["settle_turns"])]
    assert asked["settled"] == after                                   # a sample every five seconds: one lands on it


def _part(t):
    return {k: v for k, v in _sample(t, kernel=1000).items() if k not in ("kind", "t")}


def test_a_run_whose_jarvis_never_started_says_so(kept, monkeypatch):
    run = runs.create({"profile": "soak", "pid": 7, "began": 0.0, "commit": "", "preflight": {}})
    monkeypatch.setattr(report, "capture_of", lambda pid, began: [])
    with pytest.raises(Refused, match="did JARVIS start"):
        report.measure(run)


def test_the_policy_names_every_part_a_run_reads():
    declared = policy_file.section(measured_run.SECTION)
    assert {"queue", "loop", "imports", "preflight", "compressed", "profiles", "growth", "report", "baseline"} <= set(declared)
