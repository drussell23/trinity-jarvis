"""Tests for Exercise 15.7. Run: pytest docs/architecture/paper_assets/exercises/part-xv -k ex_15_7"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_15_7_visual_verify")


class Att:
    def __init__(self, kind, data=b"", app_id=None, hash8="00000000", fail=False):
        self.kind, self.data, self.app_id, self.hash8, self.fail = kind, data, app_id, hash8, fail

    def read_bytes(self, *, max_bytes=None):
        if self.fail:
            raise FileNotFoundError("gone")
        if max_bytes is not None and len(self.data) > max_bytes:
            raise ValueError("too big")
        return self.data


VARIED = bytes(range(256))


@pytest.mark.parametrize("path, want", [
    ("src/App.TSX", ".tsx"), ("a\\b\\style.css", ".css"), (".env", ""), ("Makefile", ""),
    ("pkg/x.tar.gz", ".gz"), ("", ""), ("dir.v2/file", ""),
])
def test_ext(path, want):
    assert m.ext(path) == want


@pytest.mark.parametrize("kw, want", [
    (dict(target_files=["api.py", "ui/Button.jsx"]), (True, "ui_files")),
    (dict(target_files=["api.py"], plan_ui_affected=True), (False, "not_ui_affected")),
    (dict(target_files=["README.md"], plan_ui_affected=True), (True, "plan_ui_affected")),
    (dict(target_files=[], test_targets_resolved=[], risk_tier=" NOTIFY_APPLY "), (True, "zero_test_coverage")),
    (dict(target_files=[], test_targets_resolved=[], risk_tier="safe_auto"), (False, "not_ui_affected")),
    (dict(target_files=[], test_targets_resolved=None, risk_tier="blocked"), (False, "not_ui_affected")),
    (dict(target_files=["main.go"], test_targets_resolved=[], risk_tier="blocked"), (False, "not_ui_affected")),
])
def test_trigger(kw, want):
    files = kw.pop("target_files")
    assert m.should_run(files, **kw) == want


def test_first_miss_wins_in_order():
    pre, post = Att("pre_apply", VARIED, app_id="com.x"), Att("post_apply", VARIED[::-1])
    R = m.Result
    assert m.run_checks([post]) == R("skipped", "no_pre_frame")
    assert m.run_checks([pre]) == R("skipped", "no_post_frame")
    dead = lambda app: False
    # A crashed app wins over an unreadable post frame and a blank one.
    assert m.run_checks([pre, Att("post_apply", fail=True)], app_alive_fn=dead) == R("fail", "app_crashed")
    assert m.run_checks([pre, Att("post_apply", fail=True)]) == R("skipped", "no_post_frame")
    assert m.run_checks([pre, Att("post_apply", b"\x00" * 64)]) == R("fail", "blank_screen")
    assert m.run_checks([pre, Att("post_apply", VARIED)]) == R("fail", "hash_unchanged")
    assert m.run_checks([pre, post]) == R("fail", "hash_scrambled")


def test_probe_failures_fail_open():
    pre, post = Att("pre_apply", VARIED), Att("post_apply", VARIED[::-1])
    def boom(*a):
        raise RuntimeError("probe down")
    assert m.run_checks([pre, post], app_alive_fn=boom, hash_distance_fn=lambda a, b: 0.5) == \
        m.Result("pass", "deterministic_pass")
    assert m.run_checks([pre, Att("post_apply", b"\x00" * 9)], variance_fn=boom,
                        hash_distance_fn=lambda a, b: 0.5).verdict == "pass"
    assert m.run_checks([pre, post], hash_fn=boom) == m.Result("pass", "deterministic_pass")
    assert m.run_checks([pre, Att("post_apply", VARIED * 2)], cfg=m.Config(max_image_bytes=300)) == \
        m.Result("skipped", "no_post_frame")


def test_the_first_frame_of_each_kind_is_used():
    pre1, pre2 = Att("pre_apply", VARIED), Att("pre_apply", b"zz" * 9)
    post = Att("post_apply", VARIED)
    assert m.run_checks([pre1, post, pre2]).check == "hash_unchanged"


def test_clamp_is_asymmetric():
    pre, post = Att("pre_apply", VARIED), Att("post_apply", VARIED[::-1])
    ui = ["web/index.html"]
    half = lambda a, b: 0.5
    assert m.run_if_triggered(target_files=ui, attachments=[pre, post], hash_distance_fn=half) == \
        m.Result("pass", "deterministic_pass")
    assert m.run_if_triggered(target_files=ui, attachments=[pre, post], hash_distance_fn=half,
                              test_runner_result=" RED ") == m.Result("fail", "deterministic_pass")
    assert m.run_if_triggered(target_files=ui, attachments=[pre, post], hash_distance_fn=half,
                              test_runner_result="error") == m.Result("pass", "deterministic_pass")
    # Red does not turn skipped into fail, nor a missing trigger into anything else.
    assert m.run_if_triggered(target_files=ui, attachments=[pre], test_runner_result="failed") == \
        m.Result("skipped", "no_post_frame")
    assert m.run_if_triggered(target_files=["x.py"], attachments=[pre, post], test_runner_result="red") == \
        m.Result("skipped", "not_ui_affected")


def test_dhash_distance():
    assert m.dhash_distance("0" * 16, "0" * 16) == 0.0
    assert m.dhash_distance("0" * 16, "f" * 16) == 1.0
    assert m.dhash_distance("0000000000000001", "0000000000000003") == 1 / 64
    for bad in ("F" * 16, "0" * 15, 7, "g" * 16):
        with pytest.raises(ValueError):
            m.dhash_distance(bad, "0" * 16)
    rng = random.Random(157)
    for _ in range(300):
        a, b, c = (f"{rng.getrandbits(64):016x}" for _ in range(3))
        assert m.dhash_distance(a, b) == m.dhash_distance(b, a)
        assert m.dhash_distance(a, c) <= m.dhash_distance(a, b) + m.dhash_distance(b, c) + 1e-12
        assert (m.dhash_distance(a, b) == 0) == (a == b)


def test_with_a_real_distance_a_small_change_passes_but_the_defaults_never_do():
    pre, post = Att("pre_apply", VARIED), Att("post_apply", VARIED[:-1] + b"\x00")
    ui = ["app.vue"]
    hashes = {VARIED: "00ff00ff00ff00ff", post.data: "00ff00ff00ff00fe"}
    r = m.run_if_triggered(target_files=ui, attachments=[pre, post], hash_fn=hashes.__getitem__,
                           hash_distance_fn=m.dhash_distance)
    assert r == m.Result("pass", "deterministic_pass")
    rng = random.Random(1570)
    for _ in range(300):
        a = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 300)))
        b = a if rng.random() < 0.3 else bytes(rng.randrange(256) for _ in range(rng.randrange(1, 300)))
        v = m.run_if_triggered(target_files=ui, attachments=[Att("pre_apply", a), Att("post_apply", b)]).verdict
        assert v == "fail"


# ----------------------------------------------------------------------------- oracle

def _random_case(rng):
    def data():
        return rng.choice([b"", b"\x01" * 40, VARIED, VARIED[::-1], bytes(range(0, 256, 3))])
    atts = []
    for _ in range(rng.randrange(0, 4)):
        atts.append(Att(rng.choice(["pre_apply", "post_apply", "user_provided"]), data(),
                        app_id=rng.choice([None, "", "com.app"]), fail=rng.random() < 0.15))
    def maybe_boom(f):
        def g(*a):
            if rng.random() < 0.1:
                raise RuntimeError("probe")
            return f(*a)
        return g
    dist = rng.choice([0.0, 0.3, 0.9, 0.95, 1.0])
    probes = dict(
        app_alive_fn=maybe_boom(lambda app: rng.random() < 0.85),
        variance_fn=maybe_boom(lambda b: rng.choice([0.0, 0.005, 0.01, 0.5])),
        hash_distance_fn=maybe_boom(lambda a, b: dist),
    )
    return atts, probes


@pytest.mark.oracle
def test_battery_and_trigger_agree_with_the_real_module():
    vv = pytest.importorskip("backend.core.ouroboros.governance.visual_verify")
    assert m.FRONTEND_EXTENSIONS == vv._FRONTEND_EXTENSIONS
    assert m.CLASSIFIABLE_EXTENSIONS == vv._CLASSIFIABLE_EXTENSIONS
    c = vv.VisualVerifyConfig()
    assert (m.Config().min_variance, m.Config().hash_distance_min, m.Config().hash_distance_max,
            m.Config().max_image_bytes) == (c.min_variance, c.hash_distance_min, c.hash_distance_max,
                                            c.max_image_bytes)
    names = ["a.tsx", "b.py", "README.md", "c.SCSS", "Dockerfile", "d.rs", ".env", "e.txt", "w\\x.html"]
    rng = random.Random(1571)
    for _ in range(500):
        files = rng.sample(names, rng.randrange(0, 4))
        kw = dict(plan_ui_affected=rng.random() < 0.5,
                  test_targets_resolved=rng.choice([None, [], ["t"]]),
                  risk_tier=rng.choice([None, "", "safe_auto", "notify_apply", " BLOCKED", "approval_required"]))
        assert m.should_run(files, **kw) == vv.should_run_visual_verify(files, **kw)
    for seed in range(600):
        atts, probes = _random_case(random.Random(seed))
        trr = random.Random(seed).choice([None, "passed", "failed", "Red", "error"])
        files = random.Random(seed + 1).choice([["ui.css"], ["x.py"], []])
        # The probes draw from the case's own generator, so each side gets an identical copy:
        # the two agree only if they call the same probes in the same order.
        mine_atts, mine_probes = _random_case(random.Random(seed))
        want = vv.run_if_triggered(target_files=files, attachments=atts, test_runner_result=trr,
                                   plan_ui_affected=True, **probes)
        got = m.run_if_triggered(target_files=files, attachments=mine_atts, test_runner_result=trr,
                                 plan_ui_affected=True, **mine_probes)
        assert (got.verdict, got.check) == (want.verdict, want.check), seed
