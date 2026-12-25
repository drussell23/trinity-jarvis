"""Tests for Exercise 15.1. Run: pytest docs/architecture/paper_assets/exercises/part-xv -k ex_15_1"""
from __future__ import annotations

import asyncio
import importlib.util
import itertools
import random
import subprocess
import sys
from pathlib import Path

import pytest

from _exlib import load

m = load("ex_15_1_scan_cascade")

TB = "Traceback (most recent call last):\n  File \"x.py\", line 1\nIndexError: list index out of range"


@pytest.mark.parametrize("text, want", [
    ("", []),
    (TB, ["traceback"]),
    ("goroutine 1 [running]:\nPANIC: runtime error", ["panic"]),
    ("zsh: segmentation fault  python3 x.py", ["segfault"]),
    ("Build Failed\nThe compiler exited.\n[ Retry ]", ["modal_error"]),
    ("TypeError : 'NoneType' object is not callable", ["linter_red"]),
    ("Error alone, with no button", []),
    ("ValueError: bad\nTraceback (most recent call last)\nSIGSEGV", ["traceback", "segfault", "linter_red"]),
])
def test_run_patterns(text, want):
    assert m.run_patterns(text) == want


def test_classify_error_dominates_bug_and_empty_is_none():
    assert m.classify([]) is None
    assert m.classify(["unknown"]) is None
    assert m.classify(["linter_red"]) == ("bug_visible", "warning", "normal")
    assert m.classify(["modal_error", "panic", "modal_error"]) == ("error_visible", "error", "high")


@pytest.mark.parametrize("text, want", [
    ("key sk-" + "a" * 20, True),
    ("key sk-" + "a" * 19, False),
    ("AKIA" + "ABCDEFGHIJKLMNOP", True),
    ("AKIA" + "abcdefghijklmnop", False),
    ("ghp_" + "x" * 20, True),
    ("xo" + "xb-1234567890", True),
    ("-----BEGIN " + "RSA PRIVATE KEY-----", True),
    ("-----BEGIN PUBLIC KEY-----", False),
    ("", False),
])
def test_credential_shapes(text, want):
    assert m.has_credential_shape(text) is want


def test_denylist_and_finding_key():
    assert m.is_app_denied("  COM.Apple.Mail ")
    assert not m.is_app_denied(None) and not m.is_app_denied("")
    assert not m.is_app_denied("com.apple.Terminal")
    assert m.is_app_denied("com.example.Vault", extra=[" com.EXAMPLE.vault "])
    assert m.finding_key("bug_visible", None, ["modal_error", "linter_red"]) == "bug_visible|-|linter_red,modal_error"
    assert m.finding_key("error_visible", "com.apple.Terminal", []) == "error_visible|com.apple.Terminal|"


class Ocr:
    def __init__(self, text):
        self.text, self.calls = text, 0

    def __call__(self):
        self.calls += 1
        return self.text


def test_denied_and_deduped_frames_are_never_ocrd():
    c = m.ScanCascade()
    o = Ocr(TB)
    assert c.ingest("a" * 16, "com.bitwarden.desktop", o, now_mono=0, now_wall=0) == "app_denied"
    assert o.calls == 0 and c.tracked_hashes() == 0 and c.consecutive_unchanged == 0
    assert c.ingest("a" * 16, None, o, now_mono=0, now_wall=0, paused=True) == "paused"
    assert c.ingest("a" * 16, None, o, now_mono=1, now_wall=1) == "emit:error_visible"
    assert o.calls == 1
    assert c.ingest("a" * 16, None, o, now_mono=2, now_wall=2) == "dhash_dedup"
    assert o.calls == 1 and c.consecutive_unchanged == 1


def test_credential_beats_a_traceback_and_cooldown_is_per_key():
    c = m.ScanCascade()
    assert c.ingest("1" * 16, None, Ocr(TB + " sk-" + "Z" * 30), now_mono=0, now_wall=0) == "credential_shape"
    assert c.ingest("2" * 16, None, Ocr(TB), now_mono=1, now_wall=1) == "emit:error_visible"
    assert c.ingest("3" * 16, None, Ocr(TB), now_mono=2, now_wall=2) == "finding_cooldown"
    # A different app is a different finding.
    assert c.ingest("4" * 16, "com.apple.Terminal", Ocr(TB), now_mono=3, now_wall=3) == "emit:error_visible"
    assert c.ingest("5" * 16, None, Ocr(TB), now_mono=121, now_wall=121) == "emit:error_visible"
    off = m.ScanCascade(finding_cooldown_s=0)
    assert off.ingest("6" * 16, None, Ocr(TB), now_mono=0, now_wall=0) == "emit:error_visible"
    assert off.ingest("7" * 16, None, Ocr(TB), now_mono=0, now_wall=0) == "emit:error_visible"


def run_static(seconds, text=TB):
    """Poll one unchanging frame the way _poll_loop does; return (poll times, outcomes)."""
    c, t, out = m.ScanCascade(), 0.0, []
    while t <= seconds:
        out.append((t, c.ingest("f" * 16, None, Ocr(text), now_mono=t, now_wall=t)))
        t += c.adjust_interval()
    return out


def test_static_screen_schedule_and_reemission():
    out = run_static(300)
    assert [t for t, _ in out[:8]] == [0, 1, 2, 3, 5, 9, 17, 18]
    fresh = [t for t, o in out if o != "dhash_dedup"]
    assert fresh[:4] == [0, 17, 34, 51]
    assert [t for t, o in out if o.startswith("emit")] == [0, 136, 272]


def test_interval_caps_at_eight_and_snaps_back():
    c = m.ScanCascade(hash_cooldown_s=1000)
    c.ingest("e" * 16, None, Ocr(""), now_mono=0, now_wall=0)
    seen = []
    for i in range(1, 8):
        c.ingest("e" * 16, None, Ocr(""), now_mono=i, now_wall=i)
        seen.append(c.adjust_interval())
    assert seen == [1, 1, 2, 4, 8, 8, 8]
    c.ingest("d" * 16, None, Ocr(""), now_mono=9, now_wall=9)
    assert c.adjust_interval() == 1


def test_dedup_matches_a_simple_model_and_tables_stay_bounded():
    rng = random.Random(1501)
    c, table, t = m.ScanCascade(), {}, 0.0
    for _ in range(3000):
        t += rng.choice([0.5, 1, 2, 4, 8])
        h = f"{rng.randrange(6):016x}"
        want = "dhash_dedup" if h in table and t - table[h] < 10 else "no_match"
        assert c.ingest(h, None, Ocr("nothing to see"), now_mono=t, now_wall=t) == want
        if want == "no_match":
            # Model: a fresh frame stores its time, then entries aged 2 x cooldown or more go.
            table[h] = t
            table = {k: v for k, v in table.items() if t - v < 20}
        assert c.tracked_hashes() == len(table)


def test_finding_table_is_garbage_collected():
    c = m.ScanCascade()
    for i in range(50):
        c.ingest(f"{i:016x}", f"app{i}", Ocr(TB), now_mono=i * 100.0, now_wall=i * 100.0)
    assert c.tracked_findings() <= 3


# ----------------------------------------------------------------------------- oracle
#
# VisionSensor was retired on 2026-11-29 by 26eeb7499c ("retire legacy VisionSensor and move sight
# patterns to policy"). The cascade oracles therefore run against the module as it was at 9d0399add4,
# the commit this exercise cites, read from git history. The first oracle checks the retirement
# itself: the Tier 1 patterns now live in brain_selection_policy.yaml (vision_sense.patterns, read by
# intake/sensors/vision_sense.py) and the denylist in backend/core/protected_apps.py.

_PINNED = "9d0399add4"
_RETIRED_MODULE = "backend.core.ouroboros.governance.intake.sensors.vision_sensor"


def _retired_sensor(tmp_dir):
    """vision_sensor.py at the exercise's commit, loaded from git history as a fresh module."""
    governance = pytest.importorskip("backend.core.ouroboros.governance")
    repo = Path(governance.__file__).resolve().parents[4]
    rel = _RETIRED_MODULE.replace(".", "/") + ".py"
    try:
        src = subprocess.run(["git", "-C", str(repo), "show", f"{_PINNED}:{rel}"],
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        pytest.skip(f"VisionSensor is retired (26eeb7499c) and {_PINNED} is not in this history: {exc}")
    path = Path(tmp_dir) / "vision_sensor_at_pinned_commit.py"
    path.write_text(src, encoding="utf-8")
    name = f"ovex_retired_vision_sensor_15_1_{id(path)}"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.oracle
def test_the_retirement_moved_the_patterns_and_the_denylist():
    sense = pytest.importorskip("backend.core.ouroboros.governance.intake.sensors.vision_sense")
    apps = pytest.importorskip("backend.core.protected_apps")
    assert importlib.util.find_spec(_RETIRED_MODULE) is None, "VisionSensor is back: repoint these oracles"
    live = sense.compiled_patterns()
    assert {k: (p.pattern, p.flags) for k, p in m.INJECTION_PATTERNS.items()} == \
        {k: (p.pattern, p.flags) for k, p in live.items()}
    assert list(m.INJECTION_PATTERNS) == list(live)
    assert m.HARDCODED_APP_DENYLIST == apps.DENYLIST
    for text in ["", TB, "panic: x\nSIGSEGV", "Build Failed\n[ Retry ]", "NameError: y", "all quiet"]:
        assert m.run_patterns(text) == sense.labels_of(text, patterns=live)


@pytest.mark.oracle
def test_constants_and_classifier_match_the_real_sensor(tmp_path):
    vs = _retired_sensor(tmp_path)
    assert {k: (p.pattern, p.flags) for k, p in m.INJECTION_PATTERNS.items()} == \
        {k: (p.pattern, p.flags) for k, p in vs._INJECTION_PATTERNS.items()}
    assert list(m.INJECTION_PATTERNS) == list(vs._INJECTION_PATTERNS)
    assert [p.pattern for p in m.CREDENTIAL_PATTERNS] == [p.pattern for p in vs._CREDENTIAL_PATTERNS]
    assert m.HARDCODED_APP_DENYLIST == vs._HARDCODED_APP_DENYLIST
    assert (m.HASH_COOLDOWN_S, m.ADAPTIVE_MAX_INTERVAL_S, m.ADAPTIVE_STATIC_BEFORE_DOWNSHIFT,
            m.DEFAULT_POLL_INTERVAL_S) == (vs._HASH_COOLDOWN_S, vs._ADAPTIVE_MAX_INTERVAL_S,
                                           vs._ADAPTIVE_STATIC_BEFORE_DOWNSHIFT, vs._DEFAULT_POLL_INTERVAL_S)
    names = list(vs._INJECTION_PATTERNS)
    for r in range(len(names) + 1):
        for combo in itertools.combinations(names, r):
            real = vs._classify_from_matches(list(combo))
            mine = m.classify(combo)
            assert mine == (None if real is None else
                            (real["classifier_verdict"], real["severity"], real["urgency"]))
    assert m.finding_key("v", None, ("b", "a")) == vs.VisionSensor._finding_key("v", None, ("b", "a"))


class _FakeTime:
    def __init__(self):
        self.t = 5000.0

    def monotonic(self):
        return self.t

    def time(self):
        return self.t + 1.7e9


_COUNTERS = {
    "dropped_paused": "paused", "dropped_app_denied": "app_denied",
    "dropped_hash_dedup": "dhash_dedup", "dropped_credential_shape": "credential_shape",
    "dropped_no_match": "no_match", "dropped_finding_cooldown": "finding_cooldown",
}


@pytest.fixture
def lent_exemption(monkeypatch):
    """The retired sensor named no target files; its exemption went with it, so it is lent back here."""
    ie = pytest.importorskip("backend.core.ouroboros.governance.intake.intent_envelope")
    monkeypatch.setattr(ie, "_EMPTY_TARGET_FILES_EXEMPT_SOURCES",
                        ie._EMPTY_TARGET_FILES_EXEMPT_SOURCES | {"vision_sensor"})


@pytest.mark.oracle
@pytest.mark.usefixtures("lent_exemption")
def test_trace_replay_agrees_with_the_real_ingest_frame(tmp_path, monkeypatch):
    vs = _retired_sensor(tmp_path)
    ft = _FakeTime()
    monkeypatch.setattr(vs, "time", ft)
    monkeypatch.setattr(vs, "_is_app_on_memory_denylist", lambda app_id: False)
    frame_file = tmp_path / "latest_frame.jpg"
    frame_file.write_bytes(b"\xff\xd8 not really a jpeg")
    current = {"text": ""}
    real = vs.VisionSensor(
        router=None, ocr_fn=lambda _p: current["text"], register_shutdown_hooks=False,
        ledger_path=str(tmp_path / "fp.json"), cost_ledger_path=str(tmp_path / "cost.json"),
        retention_root=str(tmp_path / "frames"), frame_ttl_s=0, tier2_enabled=False,
        finding_cooldown_s=120.0,
    )
    mine = m.ScanCascade(finding_cooldown_s=120.0)
    texts = ["", "all quiet", TB, "panic: oh no", "Error dialog\n[OK]", "NameError: x",
             TB + "\nAKIA" + "Q" * 16]
    apps = [None, None, "com.apple.Terminal", "com.apple.Mail", "com.1password.mac"]
    rng = random.Random(15)
    for step in range(400):
        ft.t += rng.choice([0.5, 1, 2, 3, 8, 30, 130])
        current["text"] = rng.choice(texts)
        dh, app = f"{rng.randrange(5):016x}", rng.choice(apps)
        before = {k: getattr(real.stats, k) for k in _COUNTERS}
        env = asyncio.run(real._ingest_frame(vs.FrameData(
            frame_path=str(frame_file), dhash=dh, ts=1.0, app_id=app, window_id=None)))
        if env is not None:
            want = "emit:" + env.evidence["vision_signal"]["classifier_verdict"]
        else:
            moved = [o for k, o in _COUNTERS.items() if getattr(real.stats, k) != before[k]]
            assert len(moved) == 1, (step, moved)
            want = moved[0]
        got = mine.ingest(dh, app, lambda: current["text"], now_mono=ft.monotonic(), now_wall=ft.time())
        assert got == want, (step, dh, app, current["text"])
        real._adjust_adaptive_interval()
        assert mine.adjust_interval() == real._current_poll_interval_s
        assert mine.consecutive_unchanged == real._consecutive_unchanged
