"""The observer's policy and its sampling cadence."""
from __future__ import annotations

import dataclasses

import pytest
import yaml

from backend.core import policy_file
from backend.core.sovereign_observer import settings as settings_mod
from backend.core.sovereign_observer.cadence import Cadence, Signals, spike
from backend.core.sovereign_observer.settings import handover, parse

from .conftest import policy_settings


def _raw() -> dict:
    return dict(policy_file.section("memory_sovereign")["observer"])


def test_the_policy_section_parses_and_survives_the_handover(tmp_path):
    s = policy_settings(tmp_path)
    assert s.backend == "python_bridge" and s.fallback_backend == "python_bridge" and "procs" in s.readings
    assert parse(handover(s)) == s
    assert parse({**_raw(), "fallback_backend": "swift_native"}).fallback_backend == "swift_native"


def test_the_consumer_profile_records_nothing_about_other_apps(tmp_path):
    raw = {**_raw(), "profile": "consumer"}
    s = parse(raw)
    assert "context" not in s.readings and "procs" in s.readings and s.discovery == "tree"
    assert parse(handover(s)) == s


@pytest.mark.parametrize("change, said", [
    ({"enabled": "yes"}, "enabled"), ({"backend": "rust"}, "backend"),
    ({"relax_factor": 1}, "relax_factor"), ({"relax_factor": 0}, "relax_factor"),
    ({"burst_interval_s": 9, "calm_interval_s": 5}, "burst_interval_s"),
    ({"calm_interval_s": True}, "calm_interval_s"), ({"postmortem_tail_s": 0}, "postmortem_tail_s"),
    ({"postmortem_tail_s": None}, "postmortem_tail_s"), ({"context_top": 0}, "context_top"),
    ({"max_capture_files": 2.5}, "max_capture_files"), ({"max_capture_files": True}, "max_capture_files"),
    ({"profile": "kiosk"}, "profile"), ({"profiles": None}, "profile"),
    ({"profiles": {"developer": ["procs"]}}, "profile"),
    ({"profiles": {"developer": {"discovery": "tree", "readings": []}}}, "readings"),
    ({"profiles": {"developer": {"discovery": "tree", "readings": ["system"]}}}, "procs"),
    ({"profiles": {"developer": {"discovery": "tree", "readings": ["procs", "keystrokes"]}}}, "keystrokes"),
    ({"profiles": {"developer": {"discovery": "tree", "readings": "procs"}}}, "readings"),
    ({"profiles": {"developer": {"discovery": "tree", "readings": {"procs": 1}}}}, "readings"),
    ({"profiles": {"developer": {"discovery": "all", "readings": ["procs"]}}}, "discovery"),
    ({"profiles": {"developer": {"discovery": "tree", "readings": ["procs", "context"]}}}, "context"),
    ({"fallback_backend": "rust"}, "fallback_backend"), ({"fallback_backend": None}, "fallback_backend"),
    ({"roles": {}}, "roles"), ({"roles": {"kernel": "("}}, "roles.kernel"),
    ({"roles": {"kernel": 7}}, "roles.kernel"), ({"library_families": None}, "library_families"),
])
def test_a_malformed_section_is_refused_saying_what(change, said):
    with pytest.raises(ValueError, match=said):
        parse({**_raw(), **change})


def test_a_missing_section_is_refused():
    with pytest.raises(ValueError, match="missing"):
        parse(None)


def test_the_bounds_may_equal_each_other(tmp_path):
    s = parse({**_raw(), "burst_interval_s": 5, "calm_interval_s": 5, "relax_factor": 1.01})
    assert s.burst_interval_s == s.calm_interval_s == 5


def test_paths_come_from_the_caller_unless_handed_over():
    s = parse(_raw(), out_dir="/a", lock_path="/b")
    assert (s.out_dir, s.lock_path) == ("/a", "/b")
    assert parse({**_raw(), "out_dir": "/c", "lock_path": "/d"}, out_dir="/a", lock_path="/b").out_dir == "/c"


def test_the_policy_reader_parses_with_the_same_result_as_the_pure_loader():
    path = policy_file.location()
    pure = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    assert policy_file.sections() == pure
    assert issubclass(policy_file._strict_loader(), getattr(yaml, "CSafeLoader", yaml.SafeLoader))


@pytest.mark.parametrize("text, key, line, first", [
    ("memory_sovereign:\n  loads: {}\nother: 1\nmemory_sovereign:\n  observer: {}\n", "memory_sovereign", 4, 1),
    ("a:\n  b:\n    c: 1\n    d: 2\n    c: 3\n", "c", 5, 3),
    ("a: {x: 1, x: 2}\n", "x", 1, 1),
    ("- {k: 1}\n- {k: 1, k: 2}\n", "k", 2, 2),
])
def test_a_key_named_twice_at_any_depth_is_refused(text, key, line, first):
    with pytest.raises(policy_file.DuplicatePolicyKeyError) as caught:
        policy_file.parse_strict(text)
    assert (caught.value.key, caught.value.line, caught.value.first_line) == (key, line, first)
    assert f"{key!r} twice" in str(caught.value)


def test_merges_and_repeated_keys_in_different_mappings_are_not_duplicates():
    text = "base: &b {x: 1, y: 2}\nuse:\n  <<: *b\n  x: 9\nother: {x: 1}\n"
    assert policy_file.parse_strict(text) == {"base": {"x": 1, "y": 2}, "use": {"x": 9, "y": 2}, "other": {"x": 1}}


def test_the_pure_loader_refuses_duplicates_too(monkeypatch):
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    monkeypatch.setattr(policy_file, "_LOADERS", {})
    assert policy_file._strict_loader().__mro__[1] is yaml.SafeLoader
    with pytest.raises(policy_file.DuplicatePolicyKeyError):
        policy_file.parse_strict("a: 1\na: 2\n")


def test_the_policy_file_itself_names_no_key_twice():
    assert policy_file.parse_strict(policy_file.location().read_text(encoding="utf-8"))


# -- cadence ---------------------------------------------------------------

def _cadence(tmp_path, **changes):
    base = dict(boot_burst_window_s=10.0, burst_interval_s=0.5, calm_interval_s=4.0, relax_factor=2.0,
                spike_hold_s=3.0, spike_pageins_per_s=100.0, spike_footprint_mb_per_s=50.0, spike_pressure_above=1)
    base.update(changes)
    s = policy_settings(tmp_path, **base)
    return s, Cadence(s, started=100.0)


def test_the_boot_window_samples_at_the_burst_interval(tmp_path):
    s, c = _cadence(tmp_path)
    assert c.next(100.0, Signals()) == (0.5, "boot")
    assert c.next(109.9, Signals()) == (0.5, "boot")


def test_after_boot_the_interval_relaxes_by_the_factor_up_to_calm(tmp_path):
    s, c = _cadence(tmp_path)
    c.next(100.0, Signals())
    assert [c.next(110.0 + i, Signals()) for i in range(4)] == [
        (1.0, "relaxing"), (2.0, "relaxing"), (4.0, "calm"), (4.0, "calm")]


@pytest.mark.parametrize("signals, why", [
    (Signals(pageins_per_s=100.0), "pageins"), (Signals(footprint_mb_per_s=50.0), "footprint"),
    (Signals(pressure_level=2), "pressure"), (Signals(pageins_per_s=500.0, pressure_level=4), "pageins"),
])
def test_a_spike_brings_the_burst_back_for_the_hold(tmp_path, signals, why):
    s, c = _cadence(tmp_path)
    c.next(120.0, Signals())
    assert c.next(130.0, signals) == (0.5, why)
    assert c.next(132.9, Signals()) == (0.5, why)
    assert c.next(133.0, Signals()) == (1.0, "relaxing")


@pytest.mark.parametrize("signals", [
    Signals(pageins_per_s=99.9), Signals(footprint_mb_per_s=49.9), Signals(pressure_level=1), Signals(),
])
def test_below_every_threshold_is_no_spike(tmp_path, signals):
    s, _ = _cadence(tmp_path)
    assert spike(s, signals) == ""


def test_known_readings_are_the_ones_the_profile_may_name():
    assert settings_mod.READINGS == ("procs", "system", "power", "libs", "context", "threads", "pauses")
