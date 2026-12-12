"""The guided wake calibration: lines composed from live authorities (nobody writes them),
clips judged before they are kept, one folder per input profile, the bench run
with the live wake phrases under that profile."""
from __future__ import annotations

import asyncio
import json
import os
import types
import wave
from pathlib import Path
from typing import Any, Dict

import pytest

from backend.voice import wake_calibration as wc


def test_the_lines_are_composed_for_this_mac_from_live_authorities(monkeypatch) -> None:
    """The recorder asks the registry for the wake phrases, the app library for what is installed, the
    workspace for what is open, the ledger for what a bench saw inserted -- and writes no line itself."""
    from backend.voice import asr_bias_calibration as cal
    from backend.voice import asr_context, calibration_prompts
    asked: Dict[str, Any] = {}

    async def inventory():
        return ["installed"], ["asked-for"]

    def build(**kw):
        asked.update(kw)
        return [wc.Prompt("w-1", wc.POSITIVE, "JARVIS hello", wc.STRATUM_WAKE)]
    monkeypatch.setattr(asr_context, "app_library_inventory", inventory)
    monkeypatch.setattr(wc, "apps_open_now", lambda: ["Finder"])
    monkeypatch.setattr(cal, "records", lambda: [{"inserted": ["slack"]}, {"inserted": ["preview", "slack"]}, {}])
    monkeypatch.setattr(calibration_prompts, "build", build)
    monkeypatch.setattr(calibration_prompts, "system_speller", lambda: "speller")
    [line] = asyncio.run(wc.prompts_for_this_mac())
    assert line.text == "JARVIS hello" and asked["name"] == wc.assistant_name()
    assert asked["installed"] == ["installed"] and asked["in_use"] == ["Finder", "asked-for"]      # open now first
    assert asked["measured"] == ["preview", "slack"] and asked["familiar"] == "speller"
    assert "jarvis" in asked["wake"]


def test_the_apps_open_now_are_asked_fresh_the_one_in_front_first(monkeypatch) -> None:
    from backend.ghost_hands import running_apps
    monkeypatch.setattr(running_apps, "frontmost", lambda: "Xcode")
    monkeypatch.setattr(running_apps, "regular", lambda: ["Finder", "Xcode", "Notes"])
    monkeypatch.setattr(running_apps, "display_name", lambda a: a)
    assert wc.apps_open_now() == ["Xcode", "Finder", "Notes"]
    monkeypatch.setattr(running_apps, "frontmost", lambda: None)
    assert wc.apps_open_now() == ["Finder", "Xcode", "Notes"]

    def gone():
        raise RuntimeError("no workspace")
    monkeypatch.setattr(running_apps, "regular", gone)
    assert wc.apps_open_now() == []


def tone(n: int, v: float) -> list:
    return [v if i % 2 else -v for i in range(n)]


@pytest.mark.parametrize("xs,heard,why", [
    (tone(16000, 0.1), "", "no words"),
    (tone(800, 0.1), "hi", "too short"),
    (tone(16000, 0.0001), "hi", "too quiet"),
    (tone(16000, 1.0), "hi", "clipped"),
])
def test_a_clip_is_judged_before_it_is_kept(xs, heard, why) -> None:
    reason, _ = wc.judge(xs, heard=heard, rate=16000)
    assert reason and why in reason


def test_a_good_clip_is_kept_with_its_measurements() -> None:
    reason, facts = wc.judge(tone(16000, 0.1), heard="jarvis open notes", rate=16000)
    assert reason is None and facts["seconds"] == 1.0 and facts["clip_fraction"] == 0.0
    assert -21 < facts["dbfs"] < -19


def test_the_bounds_are_settings(monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_WAKE_CAL_MIN_SPEECH_S", "2")
    assert "too short" in wc.judge(tone(16000, 0.1), heard="hi", rate=16000)[0]
    monkeypatch.setenv("JARVIS_WAKE_CAL_MIN_SPEECH_S", "0.5")
    monkeypatch.setenv("JARVIS_WAKE_CAL_MIN_DBFS", "-10")
    assert "too quiet" in wc.judge(tone(16000, 0.1), heard="hi", rate=16000)[0]


def test_a_kept_clip_is_16_bit_mono_at_its_rate(tmp_path) -> None:
    f = tmp_path / "c.wav"
    wc.write_wav(f, tone(1600, 0.5), 16000)
    with wave.open(str(f)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 16000, 1600)
    assert not list(tmp_path.glob("*.tmp"))


def test_each_profile_has_its_own_stable_folder() -> None:
    a, b = "UID-1|bluetooth|48000", "UID-1|bluetooth|16000"
    assert wc.slug(a) != wc.slug(b) and wc.slug(a) == wc.slug(a)
    assert "/" not in wc.slug("name:USB Mic|?|?")


def status(state: str = "listening", profile: str = "UID-1|usb|48000") -> Dict[str, Any]:
    return {"state": state, "graph": {"input_device": "EarPods", "input_device_uid": "UID-1",
                                      "input_transport": "usb", "raw_rate": 48000.0},
            "asr_context": {"profile": profile}}


def frame(kind: str, payload: Dict[str, Any], binary: bytes = b"") -> Any:
    return types.SimpleNamespace(type=kind, payload={"type": kind, **payload}, binary=binary)


def test_the_session_pairs_each_turn_with_its_processed_audio_and_watches_the_input() -> None:
    async def go() -> None:
        s = wc.Session()
        s._on(frame("status", status("starting")))
        assert s.input is None                                    # not listening yet
        s._on(frame("status", status()))
        assert s.input is not None and s.input.profile == "UID-1|usb|48000" and s.input.rate == 48000.0
        s._on(frame("voice_sample_processed", {"utterance_id": "u1", "sample_rate": 16000}, b"\x00" * 64))
        s._on(frame("turn_end", {"utterance_id": "u1", "text": "jarvis open notes"}))
        u = s.utterances.get_nowait()
        assert u["text"] == "jarvis open notes" and len(u["audio"]) == 64 and u["rate"] == 16000
        s._on(frame("turn_end", {"utterance_id": "u2", "text": "no audio came"}))
        assert s.utterances.get_nowait()["audio"] == b""            # judged as too short, never invented
        s._on(frame("status", status(profile="UID-1|usb|16000")))
        assert s.input_changed.is_set()
    asyncio.run(go())


def test_recording_refuses_without_a_terminal_or_while_jarvis_runs(monkeypatch) -> None:
    monkeypatch.setattr(wc.sys.stdin, "isatty", lambda: False, raising=False)
    assert "terminal" in (wc.refusal() or "")
    monkeypatch.setattr(wc.sys.stdin, "isatty", lambda: True, raising=False)
    import backend.core.supervisor_singleton as ss
    monkeypatch.setattr(ss, "is_supervisor_running", lambda: (True, {"pid": 4242}))
    assert "4242" in (wc.refusal() or "")
    monkeypatch.setattr(ss, "is_supervisor_running", lambda: (False, None))
    assert wc.refusal() is None


def test_the_bench_runs_with_the_live_wake_phrases_under_the_profile(tmp_path) -> None:
    m = {"schema": wc.MANIFEST_SCHEMA, "profile": "UID-1|usb|48000", "device": "EarPods",
         "clips": [{"prompt_id": "n01", "role": wc.NEGATIVE, "expected": "the car is outside", "file": "n01.wav"},
                   {"prompt_id": "p01", "role": wc.POSITIVE, "expected": "JARVIS open notes", "file": "p01.wav"}]}
    argv = wc.bench_argv(Path("/bin/jarvis-audiod"), tmp_path, m, ["jarvis", "hey jarvis"], record_it=True,
                         targets=["jarvis"])
    assert argv[:2] == ["/bin/jarvis-audiod", "bench-bias"]
    assert argv.count("--phrase") == 2 and "--record" in argv
    assert argv[argv.index("--target") + 1] == "jarvis" and argv.count("--target") == 1
    assert argv[argv.index("--profile") + 1] == "UID-1|usb|48000" and argv[argv.index("--device") + 1] == "EarPods"
    assert argv[-2:] == [f"{tmp_path / 'n01.wav'}=the car is outside", f"{tmp_path / 'p01.wav'}=JARVIS open notes"]
    assert wc.wake_phrase_list() == sorted(set(wc.wake_phrase_list()), key=wc.wake_phrase_list().index)


def test_manifests_round_trip_and_a_foreign_file_is_ignored(tmp_path) -> None:
    d = tmp_path / wc.slug("P")
    d.mkdir()
    wc.write_manifest(d, {"schema": wc.MANIFEST_SCHEMA, "profile": "P", "device": "x", "clips": []})
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / wc.MANIFEST).write_text('{"schema": "something-else"}')
    assert [m["profile"] for _, m in wc.manifests(tmp_path)] == ["P"]
    assert wc.manifests(tmp_path / "missing") == []


def test_calibrations_are_read_from_the_daemons_runtime_folder(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_RUNTIME_DIR", str(tmp_path))
    (tmp_path / "asr_bias.jsonl").write_text(
        json.dumps({"schema": "asr_bias.2", "profile": "P", "input_device": "x", "weight_per_token": 2.0}) + "\n"
        + "not json\n"
        + json.dumps({"schema": "asr_bias.2", "profile": "P", "input_device": "x", "weight_per_token": 3.0}) + "\n"
        + json.dumps({"schema": "asr_bias.1", "input_device": "Old", "weight_per_token": 9.0}) + "\n")
    cal = wc.calibrations()
    assert cal["P"]["weight_per_token"] == 3.0 and cal["name:Old"]["weight_per_token"] == 9.0


def test_the_bench_report_is_read_back_in_words() -> None:
    entry = {"phrases": ["jarvis", "xcode", "a", "b"], "memory_slots": 2}
    r = {"unbiased_recalled": 15,
         "sweep": [{"weight_per_token": 0.5, "recalled": 16, "positives": 20, "false_insertions": 0, "negatives": 19},
                   {"weight_per_token": 4.5, "recalled": 17, "positives": 20, "false_insertions": 3, "negatives": 19,
                    "files": [{"file": "/x/h-1.wav", "false_insertion": True}, {"file": "/x/n-1.wav", "false_insertion": True},
                              {"file": "/x/h-2.wav", "false_insertion": True}, {"file": "/x/n-2.wav"}]}]}
    strata = {"h-1.wav": wc.STRATUM_ADVERSARIAL, "h-2.wav": wc.STRATUM_ADVERSARIAL}
    lines = wc.render_bench("active_command_apps", entry, r, {"weight": 0.5, "reason": "the lowest"}, strata)
    assert lines[0].startswith("active_command_apps: 4 phrases (2 of them made-up names") and "15 clip(s)" in lines[0]
    assert "heard 16 of 20, inserted into 0 of 19" in lines[1] and "(" not in lines[1]
    assert lines[2].endswith("inserted into 3 of 19 (2 adversarial, 1 ordinary)")
    assert lines[-1] == "  picked: 0.5 -- the lowest"
    none = wc.render_bench("s", {"phrases": ["jarvis"]}, r, {"weight": None, "reason": "too few"}, {})
    assert none[0].startswith("s: 1 phrases;") and none[-1] == "  no weight picked: too few"


def test_a_clips_stratum_and_apps_are_read_from_its_manifest() -> None:
    m = {"clips": [{"file": "a.wav", "role": wc.POSITIVE, "stratum": wc.STRATUM_APP, "apps": ["finder"]},
                   {"file": "b.wav", "role": wc.POSITIVE, "apps": ["finder", "xcode"]},
                   {"file": "c.wav", "role": wc.NEGATIVE}]}
    assert wc.strata_of(m) == {"a.wav": wc.STRATUM_APP, "b.wav": wc.STRATUM_WAKE, "c.wav": wc.STRATUM_ORDINARY}
    assert wc.clip_apps(m) == ["finder", "xcode"] and wc.clip_apps({}) == []


def test_a_calibration_measured_per_state_is_said_per_state() -> None:
    assert wc.said_weight({"weight_per_token": 9}) == "9"
    assert wc.said_weight({"weight_per_token": 1, "tier_weights": {"wake_only_idle": 6, "active_command_apps": 1}}) == (
        "wake_only_idle 6, active_command_apps 1")
    assert wc.said_weight({"weight_per_token": 2, "tier_weights": {}}) == "2"


# -- the bench: each state's list, measured at its real size, filed with what was measured ----------------------


def _bench_world(tmp_path, monkeypatch, *, free_mb: float = 8000.0, results: Any = None):
    """A profile with clips, a daemon that is current, and a bench that answers from *results* (state by call)."""
    from backend.audio import mac_audio_daemon as mad
    from backend.voice import asr_bias_calibration as cal
    from backend.voice import asr_bias_tiers as tiers
    from backend.voice import asr_context
    folder = tmp_path / "rec" / "mic"
    folder.mkdir(parents=True)
    m = {"schema": wc.MANIFEST_SCHEMA, "profile": "UID-1|built_in|48000", "device": "Mic",
         "clips": [{"prompt_id": "a-1", "role": wc.POSITIVE, "expected": "JARVIS open Finder", "file": "a-1.wav",
                    "stratum": wc.STRATUM_APP, "apps": ["finder"]},
                   {"prompt_id": "n-1", "role": wc.NEGATIVE, "expected": "the car is outside", "file": "n-1.wav",
                    "stratum": wc.STRATUM_ORDINARY}]}
    wc.write_manifest(folder, m)
    ledger = tmp_path / "asr_bias.jsonl"
    monkeypatch.setattr(cal, "ledger_path", lambda: ledger)
    monkeypatch.setattr(cal, "model_id", lambda: "model-1")

    async def current():
        return None

    async def inventory():
        return [asr_context.InstalledApp("Finder", "/Applications/Finder.app"),
                asr_context.InstalledApp("Xcode", "/Applications/Xcode.app")], []
    monkeypatch.setattr(wc, "daemon_current", current)
    monkeypatch.setattr(mad, "daemon_binary", lambda: Path("/bin/jarvis-audiod"))
    monkeypatch.setattr(asr_context, "app_library_inventory", inventory)
    monkeypatch.setattr(asr_context, "alias_groups", lambda: [])
    monkeypatch.setattr(tiers, "lexicon", lambda: frozenset("finder binder kinder finer funder fonder minder winder hinder tinder abab baba abba".split()))
    monkeypatch.setattr(wc, "free_memory_mb", lambda: free_mb)
    # A dictionary this small spells few made-up names: the bench is asked for as many as it can supply.
    import copy
    from backend.core import policy_file
    real = policy_file.section
    section = copy.deepcopy(dict(real("asr_bias")))
    section["bench_selection"]["synthetic_memory_slots"] = 5
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == "asr_bias" else real(name))
    runs: list = []
    clean = {"unbiased_recalled": 0, "sweep": [
        {"weight_per_token": w, "recalled": 1, "positives": 1, "false_insertions": 0, "negatives": 12} for w in (0.5, 1.0)]}

    async def run(argv):
        runs.append(list(argv))
        answer = (results or [clean, clean])[len(runs) - 1]
        return (answer, "") if isinstance(answer, dict) else (None, answer)
    monkeypatch.setattr(wc, "run_bench", run)
    return tmp_path / "rec", ledger, runs


def test_each_states_list_is_benched_at_its_real_size_and_filed_with_its_stamp(tmp_path, monkeypatch, capsys) -> None:
    from backend.voice import asr_bias_calibration as cal
    root, ledger, runs = _bench_world(tmp_path, monkeypatch)
    assert asyncio.run(wc.bench(root, record_it=True)) == 0
    idle, active = runs

    def phrases(argv):
        return [argv[i + 1] for i, a in enumerate(argv) if a == "--phrase"]

    def targets(argv):
        return [argv[i + 1] for i, a in enumerate(argv) if a == "--target"]
    assert phrases(idle) == wc.wake_phrase_list() and targets(idle) == ["jarvis"]
    assert "--record" not in idle and "--record" not in active            # the stamp is filed here, not by the daemon
    assert idle[idle.index("--weights") + 1] == ",".join(f"{w:g}" for w in cal.bench_policy()["sweep"])
    slots = cal.bench_policy()["synthetic_memory_slots"]
    listed = phrases(active)
    assert "xcode" in listed and "finder" in listed                        # Finder collides, but the clips command it
    assert len([p for p in listed if p not in wc.wake_phrase_list() and p not in ("xcode", "finder")]) == slots
    assert targets(active) == ["jarvis", "finder"]
    [record] = cal.records(ledger)
    assert record["tier_weights"] == {"wake_only_idle": 0.5, "active_command_apps": 0.5}
    assert record["lists"]["active_command_apps"]["memory_slots"] == slots and record["model_id"] == "model-1"
    assert record["lists"]["active_command_apps"]["bias_list_size"] == len(listed)
    assert record["profile"] == "UID-1|built_in|48000" and record["weight_per_token"] == 0.5
    out = capsys.readouterr().out
    assert "filed in" in out and "made-up names" in out


def test_the_daemon_reads_the_active_lists_weight_from_the_stamp(tmp_path, monkeypatch) -> None:
    from backend.voice import asr_bias_calibration as cal

    def at(weight):
        return {"unbiased_recalled": 0, "sweep": [
            {"weight_per_token": weight, "recalled": 1, "positives": 1, "false_insertions": 0, "negatives": 12}]}
    root, ledger, _runs = _bench_world(tmp_path, monkeypatch, results=[at(6.0), at(1.0)])
    assert asyncio.run(wc.bench(root, record_it=True)) == 0
    [record] = cal.records(ledger)
    assert record["tier_weights"] == {"wake_only_idle": 6.0, "active_command_apps": 1.0}
    assert record["weight_per_token"] == 1.0


def test_without_record_nothing_is_filed(tmp_path, monkeypatch, capsys) -> None:
    root, ledger, runs = _bench_world(tmp_path, monkeypatch)
    assert asyncio.run(wc.bench(root, record_it=False)) == 0
    assert len(runs) == 2 and not ledger.exists() and "not filed (run it with --record)" in capsys.readouterr().out


def test_the_model_is_not_loaded_without_memory_to_spare(tmp_path, monkeypatch, capsys) -> None:
    root, ledger, runs = _bench_world(tmp_path, monkeypatch, free_mb=100.0)
    assert asyncio.run(wc.bench(root, record_it=True)) == 1
    out = capsys.readouterr().out
    assert runs == [] and not ledger.exists() and "100 MB of memory is free" in out and "nothing filed" in out


def test_a_bench_that_fails_or_picks_nothing_files_nothing(tmp_path, monkeypatch, capsys) -> None:
    dirty = {"unbiased_recalled": 0, "sweep": [
        {"weight_per_token": 0.5, "recalled": 1, "positives": 1, "false_insertions": 1, "negatives": 12,
         "files": [{"file": "n-1.wav", "false_insertion": True, "completions": [{"phrase": "finder", "accepted": True}]}]}]}
    for results, said in (([dirty], "no weight picked"), (["the model could not get memory"], "could not get memory")):
        root, ledger, runs = _bench_world(tmp_path / said.replace(" ", "_"), monkeypatch, results=results)
        assert asyncio.run(wc.bench(root, record_it=True)) == 1
        out = capsys.readouterr().out
        assert len(runs) == 1 and not ledger.exists() and said in out and "nothing filed" in out


def test_what_a_bench_saw_inserted_is_filed_with_it(tmp_path, monkeypatch, capsys) -> None:
    from backend.voice import asr_bias_calibration as cal
    sweep = [{"weight_per_token": 0.5, "recalled": 1, "positives": 1, "false_insertions": 0, "negatives": 12},
             {"weight_per_token": 9.0, "recalled": 1, "positives": 1, "false_insertions": 1, "negatives": 12,
              "files": [{"file": "n-1.wav", "false_insertion": True, "completions": [{"phrase": "xcode", "accepted": True}]}]}]
    root, ledger, _runs = _bench_world(tmp_path, monkeypatch, results=[{"unbiased_recalled": 0, "sweep": sweep}] * 2)
    assert asyncio.run(wc.bench(root, record_it=True)) == 0
    assert cal.records(ledger)[0]["inserted"] == ["xcode"]
    assert "put into sentences that did not contain them" in capsys.readouterr().out


def test_a_bench_run_says_what_went_wrong_in_words(monkeypatch) -> None:
    from backend.audio import mac_audio_daemon as mad
    monkeypatch.setattr(mad, "daemon_env", lambda: dict(os.environ))

    def run(script: str):
        return asyncio.run(wc.run_bench(["/bin/sh", "-c", script]))
    assert run("echo '{\"sweep\": []}'") == ({"sweep": []}, "")
    assert run("echo not-json")[1] == "the bench printed no result"
    result, why = run("echo \"Failed to allocate E5 buffer object\" >&2; exit 6")
    assert result is None and "could not get the memory it needs" in why
    assert "could not get the memory" in run("kill -ABRT $$")[1]         # ended by a signal
    assert run("echo broken >&2; exit 3")[1] == "the bench failed (3): broken"
    monkeypatch.setenv("JARVIS_WAKE_CAL_BENCH_TIMEOUT_S", "10")
    monkeypatch.setattr(wc, "bench_timeout_s", lambda: 0.2)
    assert "did not finish" in run("sleep 5")[1]


def test_the_daemon_is_told_its_folders_as_this_process_resolves_them(tmp_path, monkeypatch) -> None:
    from backend.audio import mac_audio_daemon as mad
    from backend.audio.mac_audio_link import runtime_dir
    from backend.core.owned_process import PARENT_ENV
    monkeypatch.delenv("JARVIS_AUDIOD_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("JARVIS_AUDIOD_MODELS_DIR", raising=False)
    env = mad.daemon_env()
    assert env["JARVIS_AUDIOD_RUNTIME_DIR"] == str(runtime_dir())
    assert env["JARVIS_AUDIOD_MODELS_DIR"] == str(mad.models_dir())
    assert env[PARENT_ENV] == str(os.getpid())
    monkeypatch.setenv("JARVIS_AUDIOD_MODELS_DIR", str(tmp_path / "m"))
    assert mad.daemon_env()["JARVIS_AUDIOD_MODELS_DIR"] == str(tmp_path / "m")
    assert mad.models_lock_path() == tmp_path / "m" / "audiod_models.lock.json"


def test_nothing_runs_on_a_daemon_that_cannot_be_made_current(tmp_path, monkeypatch, capsys) -> None:
    from backend.core import native_build
    monkeypatch.setattr(native_build, "stale_reason", lambda art, current=None: "sources changed")

    async def failed(art):
        return native_build.BuildResult(ok=False, built=False, reason="swift is not installed")
    monkeypatch.setattr(native_build, "ensure", failed)
    assert "swift is not installed" in (asyncio.run(wc.daemon_current()) or "")
    d = tmp_path / wc.slug("P")
    d.mkdir()
    wc.write_manifest(d, {"schema": wc.MANIFEST_SCHEMA, "profile": "P", "device": "x", "clips": []})
    assert asyncio.run(wc.bench(tmp_path, record_it=False)) == 1
    assert "could not be built" in capsys.readouterr().err

    async def current(art):
        return native_build.BuildResult(ok=True, built=False, reason="current")
    monkeypatch.setattr(native_build, "ensure", current)
    assert asyncio.run(wc.daemon_current()) is None


# -- 2026-11-19, the first recording: turns ran on from the line before, and
#    another voice was kept. Every case below is a clip from it.

@pytest.mark.parametrize("expected,heard,said", [
    ("JARVIS open notes", "jar is open notes", True),                    # the name misheard: what is measured
    ("JARVIS, read my latest message", "charmers remy latest message", True),
    ("the meeting moved to Thursday", "medium moved to thursday", True),
    ("hey JARVIS open safari", "eight armies open safar", True),
    ("okay JARVIS remind me to call home", "ok jar was remind me to go home", True),
    ("JARVIS what's on my calendar today", "jarvis white", False),       # cut off
    ("hey JARVIS play some music", "what did you think of the movie hey jarvis placing music", False),
    ("customer service closed early today",
     "charges came through this morning okay jarvis what's the weather like customer service closes early today", False),
    ("take the garbage out tonight", "ok you're ready so i'm going to talk to you next five minutes", False),
    ("Marcus is coming over later", "that's the largest one they had jarvis stop", False),
])
def test_a_clip_says_its_line_or_it_is_not_that_line(expected, heard, said) -> None:
    assert wc.matches_prompt(expected, heard)[0] is said


def test_the_name_is_left_out_of_the_match_but_a_greeting_is_not() -> None:
    names = wc.name_words()
    assert "jarvis" in names and "hey" not in names


def test_a_turn_that_ran_on_from_the_last_is_never_kept() -> None:
    reason, _ = wc.judge(tone(16000, 0.1), heard="the car is parked outside", rate=16000, continues="u0")
    assert reason and "ran on" in reason


def test_a_line_without_the_name_is_not_kept_with_the_name_in_it() -> None:
    reason, _ = wc.judge(tone(16000, 0.1), heard="thanks jarvis the car is parked outside", rate=16000, negative=True)
    assert reason and "name is in it" in reason
    assert wc.judge(tone(16000, 0.1), heard="the car is parked outside", rate=16000, negative=True)[0] is None


def test_the_session_asks_for_separate_untaught_turns_and_passes_continuation_on() -> None:
    async def go() -> None:
        s = wc.Session()
        sent = s.sup.link._config()
        assert sent["JARVIS_AUDIOD_TURN_CONTINUATION"] == "false"
        assert sent["JARVIS_AUDIOD_TURN_TIMING_PERSIST"] == "false"
        s._on(frame("status", status()))
        s._on(frame("turn_end", {"utterance_id": "u3", "text": "x", "continues": "u2"}))
        assert s.utterances.get_nowait()["continues"] == "u2"
    asyncio.run(go())


def test_a_retake_sets_the_earlier_clips_aside_without_deleting_them(tmp_path) -> None:
    d = tmp_path / wc.slug("P")
    d.mkdir()
    (d / "p01.wav").write_bytes(b"RIFF")
    wc.write_manifest(d, {"schema": wc.MANIFEST_SCHEMA, "profile": "P", "device": "x",
                          "clips": [{"prompt_id": "p01", "role": wc.POSITIVE, "expected": "JARVIS open notes",
                                     "file": "p01.wav"}]})
    moved = wc.set_aside(d)
    assert moved is not None and moved.parent == d and moved.name.startswith("retaken-")
    assert (moved / "p01.wav").read_bytes() == b"RIFF" and wc.read_manifest(moved) is not None
    assert wc.read_manifest(d) is None and wc.manifests(tmp_path) == []      # bench no longer reads them
    assert wc.set_aside(d) is None                                           # nothing left to set aside


def test_the_input_is_shown_in_full_and_a_recorded_one_is_flagged(tmp_path) -> None:
    pods = wc.Input(device="EarPods", uid="UID-E", transport="usb", rate=48000.0, profile="UID-E|usb|48000")
    lines = "\n".join(wc.describe_input(pods, tmp_path))
    assert "EarPods" in lines and "UID-E" in lines and "48000 Hz" in lines and "UID-E|usb|48000" in lines
    assert "already has" not in lines                                   # a new input: nothing to warn of
    other = tmp_path / wc.slug("UID-M|built_in|48000")
    other.mkdir()
    wc.write_manifest(other, {"schema": wc.MANIFEST_SCHEMA, "profile": "UID-M|built_in|48000", "device": "MacBook",
                              "clips": [{"prompt_id": "p01", "role": wc.POSITIVE, "expected": "x", "file": "p01.wav"}]})
    lines = "\n".join(wc.describe_input(pods, tmp_path))
    assert "MacBook" in lines and "THIS input already has" not in lines   # others listed, no false alarm
    mac = wc.Input(device="MacBook", uid="UID-M", transport="built_in", rate=48000.0, profile="UID-M|built_in|48000")
    assert "THIS input already has 1 clip(s)" in "\n".join(wc.describe_input(mac, tmp_path))
    nouid = wc.Input(device="USB Mic", uid="", transport="", rate=None, profile="name:USB Mic|?|?")
    assert "filed by name" in "\n".join(wc.describe_input(nouid, tmp_path))



def test_a_resumed_session_counts_these_lines_and_says_the_earlier_clips_apart() -> None:
    """2026-12-01: "Resuming: 39 of 59 already kept" when the 39 were clips of
    the earlier lines and all 59 new ones were still to read."""
    assert wc.resume_said(0, 59, 39) == ["39 clip(s) of earlier lines are kept and measured too; these 59 are new."]
    assert wc.resume_said(44, 59, 83) == ["Resuming: 44 of these 59 lines already kept.",
                                          "39 clip(s) of earlier lines are kept and measured too; these 59 are new."]
    assert wc.resume_said(10, 59, 10) == ["Resuming: 10 of these 59 lines already kept."]
    assert wc.resume_said(0, 59, 0) == []
