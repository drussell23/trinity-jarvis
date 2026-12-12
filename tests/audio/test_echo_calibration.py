"""The contamination cut-off is derived from the calibration ledger."""
from __future__ import annotations

import json
from pathlib import Path

from backend.audio import echo_calibration as ec


def rec(device: str, null, speaking, at: str = "t") -> str:
    return json.dumps({"schema": ec.SCHEMA, "at": at, "input_device": device, "null": null, "speaking": speaking})


def test_no_ledger_is_the_configured_default_and_says_so(tmp_path: Path) -> None:
    c = ec.cutoff("MacBook Pro Microphone", path=tmp_path / "none.jsonl")
    assert c.basis == "default" and c.value == 0.1 and "probe-echo" in c.reason


def test_cutoff_sits_above_the_silent_baseline_for_this_device(tmp_path: Path) -> None:
    p = tmp_path / ec.LEDGER_NAME
    null = [0.01, 0.02, 0.015, 0.012, 0.03, 0.018]
    p.write_text("\n".join([
        rec("AirPods", [0.2, 0.25, 0.3], [0.9, 0.95, 0.92]),
        rec("MacBook Pro Microphone", null, [0.6, 0.7, 0.65, 0.8], at="first"),
        "not json",
    ]) + "\n")
    c = ec.cutoff("MacBook Pro Microphone", path=p)
    assert c.basis == "calibrated" and c.device == "MacBook Pro Microphone"
    assert c.value > max(null) * 0.9 and c.value < 0.6        # above silence, below echo
    other = ec.cutoff("AirPods", path=p)
    assert other.value != c.value                              # per device


def test_the_latest_usable_record_wins_and_an_inseparable_one_is_ignored(tmp_path: Path) -> None:
    p = tmp_path / ec.LEDGER_NAME
    p.write_text(rec("Mic", [0.01, 0.02, 0.01, 0.02], [0.5, 0.6, 0.55], at="old") + "\n"
                 + rec("Mic", [0.4, 0.5, 0.45, 0.6], [0.3, 0.35, 0.4], at="new") + "\n")
    c = ec.cutoff("Mic", path=p)
    assert c.measured_at == "old"                              # "new" cannot tell echo from silence
    p.write_text(rec("Mic", [0.4, 0.5, 0.45, 0.6], [0.3, 0.35, 0.4]) + "\n")
    assert ec.cutoff("Mic", path=p).basis == "default"


def test_quantile_and_margin_are_configuration(tmp_path: Path, monkeypatch) -> None:
    p = tmp_path / ec.LEDGER_NAME
    p.write_text(rec("Mic", [0.01, 0.02, 0.03, 0.04, 0.05], [0.8, 0.9, 0.85]) + "\n")
    monkeypatch.setenv("JARVIS_AUDIOD_CONTAMINATION_MARGIN_SIGMA", "0")
    monkeypatch.setenv("JARVIS_AUDIOD_CONTAMINATION_QUANTILE", "1.0")
    assert abs(ec.cutoff("Mic", path=p).value - 0.05) < 1e-9


# --- the echo-only processed residual: the daemon's double-talk seed --------

OPERATOR = {"schema": "echo_calibration.1", "at": "2026-11-08T22:07:58Z", "input_device": "MacBook Pro Microphone",
            "null": [0.031, 0.052, 0.118, 0.069, 0.064, 0.06, 0.056, 0.063],
            "speaking": [0.793, 0.859, 0.883, 0.866, 0.87, 0.854, 0.879, 0.858],
            "processed_residual": [0.466, 0.325, 0.246, 0.211, 0.213, 0.266, 0.197, 0.163],
            "window_samples": 32768, "sample_rate": 16000}


def test_the_residual_seed_is_the_records_processed_residual(tmp_path: Path) -> None:
    p = tmp_path / ec.LEDGER_NAME
    other = dict(OPERATOR, input_device="AirPods", processed_residual=[0.5, 0.52, 0.48, 0.5])
    p.write_text(json.dumps(OPERATOR) + "\n" + json.dumps(other) + "\n")
    c = ec.cutoff("MacBook Pro Microphone", path=p)
    r = c.echo_residual
    xs = OPERATOR["processed_residual"]
    mean = sum(xs) / len(xs)
    assert r is not None and r.device == "MacBook Pro Microphone" and r.windows == 8
    assert abs(r.mean - mean) < 1e-12
    assert abs(r.deviation - sum(abs(x - mean) for x in xs) / len(xs)) < 1e-12   # mean absolute deviation
    assert r.window_ms == 2048.0
    # The cut-off and the seed come from ONE record and are different quantities.
    assert c.value < r.mean and c.as_status()["echo_residual"]["mean"] == r.mean
    a = ec.cutoff("AirPods", path=p).echo_residual
    assert a is not None and a.device == "AirPods" and abs(a.mean - 0.5) < 1e-12   # per device


def test_no_seed_from_an_older_short_or_unusable_record(tmp_path: Path, monkeypatch) -> None:
    old = {k: v for k, v in OPERATOR.items() if k != "processed_residual"}
    assert ec.derive(old).echo_residual is None                       # recorded before the field existed
    assert ec.derive_residual(dict(OPERATOR, processed_residual=[0.2, 0.3])) is None     # < min windows
    assert ec.derive_residual({k: v for k, v in OPERATOR.items() if k != "window_samples"}) is None
    monkeypatch.setenv("JARVIS_AUDIOD_AEC_MIN_WINDOWS", "9")
    assert ec.derive_residual(OPERATOR) is None                        # the daemon's own setting
    monkeypatch.setenv("JARVIS_AUDIOD_AEC_MIN_WINDOWS", "2")
    assert ec.derive_residual(dict(OPERATOR, processed_residual=[0.2, 0.3])) is not None
    monkeypatch.setenv("JARVIS_AUDIOD_AEC_MIN_WINDOWS", "x")
    assert ec.min_windows() == 4
    # A record that cannot separate echo from silence seeds nothing either.
    p = tmp_path / ec.LEDGER_NAME
    p.write_text(json.dumps(dict(OPERATOR, null=[0.9, 0.95, 0.92])) + "\n")
    c = ec.cutoff("MacBook Pro Microphone", path=p)
    assert c.basis == "default" and c.echo_residual is None


def test_daemon_settings_carry_the_seed_or_clear_it() -> None:
    c = ec.derive(OPERATOR)
    s = ec.daemon_settings(c)
    assert s["JARVIS_AUDIOD_AEC_READY_RESIDUAL"] == f"{c.value:.6f}"
    assert s["JARVIS_AUDIOD_AEC_SEED_DEVICE"] == "MacBook Pro Microphone"
    assert s["JARVIS_AUDIOD_AEC_SEED_WINDOWS"] == "8" and s["JARVIS_AUDIOD_AEC_SEED_WINDOW_MS"] == "2048.000"
    assert float(s["JARVIS_AUDIOD_AEC_SEED_MEAN"]) == round(c.echo_residual.mean, 6)
    none = ec.daemon_settings(ec.Cutoff(0.1, "default"))
    assert set(none) == {"JARVIS_AUDIOD_AEC_READY_RESIDUAL", *ec.SEED_SETTINGS}
    assert all(none[k] == "" for k in ec.SEED_SETTINGS)              # a stale seed is cleared

    class Remote:                                                     # the Engine's relayed cut-off
        value = 0.2
    assert ec.daemon_settings(Remote())["JARVIS_AUDIOD_AEC_SEED_MEAN"] == ""
