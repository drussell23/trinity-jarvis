"""Tests for Exercise 11.7. Run: pytest docs/architecture/paper_assets/exercises/part-xi -k ex_11_7"""
from __future__ import annotations

import random
import time
from pathlib import Path

import pytest

from _exlib import load

m = load("ex_11_7_landings")

T = m.OV_TRAILER

# The body of the AutoCommitter's Session W commit 0890a7b6f0, as §65.4 prints it.
W_BODY = """fix(sensors): Write four focused sensor-level test modules for the Test...

Signal: backlog | Urgency: normal
Op-ID: op-019d9368-654b-7d3f-bcd7-5dd72368f2d5-cau
Risk: NOTIFY_APPLY (Yellow)
Provider: claude-api ($0.0059)
Files: 4 sensor test modules
Ouroboros+Venom [O+V] — Autonomous Self-Development Engine
Co-Authored-By: Ouroboros+Venom <ouroboros@jarvis.trinity>
[integrity-verified: 57d3fd202d18]
"""
W_FILES = ["tests/governance/intake/sensors/test_test_failure_sensor_dedup.py",
           "tests/governance/intake/sensors/test_test_failure_sensor_ttl.py",
           "tests/governance/intake/sensors/test_test_failure_sensor_isolation.py",
           "tests/governance/intake/sensors/test_test_failure_sensor_marker_refresh.py"]


def rec(h, ct, body, files):
    """One record as `git log --format=GIT_FORMAT --name-only` prints it."""
    return (m.REC_SEP + "\n" + h + "\n" + str(ct) + "\n" + body.rstrip("\n") + "\n\n"
            + m.END_HDR + "\n\n" + "".join(f + "\n" for f in files))


def H(c):
    return (c * 40)[:40]


def test_git_log_args():
    assert m.git_log_args("main", 1700000000.6, 5000) == [
        "log", "main", "--since=1700000001", "--max-count=5000",
        "--format=__OV_AUTONOMY_REC__%n%H%n%ct%n%B%n__OV_AUTONOMY_ENDHDR__", "--name-only", "--no-color"]
    assert m.git_log_args("dev", -5, 0)[2:4] == ["--since=0", "--max-count=1"]


def test_session_w_commit_is_one_notify_apply_landing():
    h = "0890a7b6f0" + "1" * 30
    cs = m.parse_commits(rec(h, 1776294000, W_BODY, W_FILES))
    assert len(cs) == 1 and cs[0].commit_hash == h and cs[0].commit_time_unix == 1776294000
    assert cs[0].files == tuple(W_FILES)
    assert m.risk_tier(cs[0].body) == "notify_apply"
    got = m.count_landings(cs)
    assert (got.landed, got.reverted, got.net_positive, got.by_tier) == (1, 0, 1, {"notify_apply": 1})


def test_parser_skips_malformed_records():
    good = rec(H("a"), 10, "subject", ["x.py"])
    bad = (m.REC_SEP + "\n" + H("b") + "\nnot-a-time\nbody\n" + m.END_HDR + "\n\ny.py\n"
           + m.REC_SEP + "\n" + H("c") + "\n" + m.END_HDR + "\n"          # two header lines
           + m.REC_SEP + "\n\n\n")
    cs = m.parse_commits(bad + good)
    assert [c.commit_hash for c in cs] == [H("a")]
    assert m.parse_commits("") == []
    # a commit with no files parses, with an empty file tuple
    assert m.parse_commits(rec(H("d"), 1, "s", []))[0].files == ()


def test_what_is_not_a_landing():
    cs = [
        m.Commit(H("1"), 1, "chore(ouroboros-review): x\n" + T, ("a.py",)),    # Orange by subject
        m.Commit(H("2"), 1, "fix: x\nDO NOT AUTO-MERGE\n" + T, ("a.py",)),     # Orange by marker
        m.Commit(H("3"), 1, "fix: x\n" + T, ()),                                # no files
        m.Commit(H("4"), 1, "fix: x\nCo-Authored-By: someone else", ("a.py",)),  # no trailer
        m.Commit(H("5"), 1, "fix: x\nRisk: GREEN\n" + T, ("a.py",)),            # landed, unknown tier
    ]
    got = m.count_landings(cs)
    assert (got.landed, got.by_tier) == (1, {"unknown": 1})
    assert m.count_landings(cs, trailer="").landed == 0          # fail-closed marker
    assert m.is_orange("") is False and m.risk_tier("") == "unknown"
    assert m.risk_tier("x\nRisk: safe_auto\nRisk: BLOCKED") == "safe_auto"


def test_reverts_count_landed_commits_once():
    a, b = H("a"), "abcdef0123" + "9" * 30
    cs = [
        m.Commit(H("e"), 3, "Revert \"x\"\n\nThis reverts commit " + a[:7].upper() + ".", ("f.py",)),
        m.Commit(H("f"), 3, "Revert \"x\"\n\nThis reverts commit " + a + ".", ("f.py",)),  # same target again
        m.Commit(H("0"), 3, "This reverts commit 1234567.", ("f.py",)),                     # not a landing
        m.Commit(a, 1, "fix: a\nRisk: SAFE_AUTO\n" + T, ("f.py",)),
        m.Commit(b, 1, "fix: b\nRisk: SAFE_AUTO\n" + T, ("g.py",)),
    ]
    got = m.count_landings(cs)
    assert (got.landed, got.reverted, got.net_positive) == (2, 1, 1)


def model(commits, trailer):
    refs = [r.lower() for c in commits for r in m.REVERT_RE.findall(c.body)]
    landed = [c for c in commits if trailer and trailer in c.body and c.files and not m.is_orange(c.body)]
    rev = {c.commit_hash.lower() for c in landed
           for r in refs if c.commit_hash.lower().startswith(r) or r.startswith(c.commit_hash.lower()[:12])}
    tiers = {}
    for c in landed:
        tiers[m.risk_tier(c.body)] = tiers.get(m.risk_tier(c.body), 0) + 1
    return len(landed), len(rev), tiers


def random_log(rng, n, one_ref_per_target=False):
    hashes = ["".join(rng.choice("0123456789abcdef") for _ in range(40)) for _ in range(n)]
    commits, cited = [], set()
    for i, h in enumerate(hashes):
        body = rng.choice(["fix: thing", "chore(ouroboros-review): review", "feat: y\nDO NOT AUTO-MERGE"])
        if rng.random() < 0.6:
            body += "\nRisk: " + rng.choice(["SAFE_AUTO", "NOTIFY_APPLY (Yellow)", "BLOCKED", "red", "approval_required"])
        if rng.random() < 0.7:
            body += "\n" + T
        if i + 1 < n and rng.random() < 0.3:
            target = rng.choice(hashes[i + 1:])
            if not (one_ref_per_target and target in cited):
                cited.add(target)
                ref = target[: rng.choice([7, 10, 12, 40])]
                body += "\n\nThis reverts commit " + (ref.upper() if rng.random() < 0.2 else ref) + "."
        files = [] if rng.random() < 0.15 else ["f%d.py" % k for k in range(rng.randint(1, 3))]
        commits.append((h, 1000 + i, body, files))
    return commits


def test_random_logs_against_a_model():
    rng = random.Random(1107)
    for _ in range(300):
        rows = random_log(rng, rng.randint(0, 25))
        cs = m.parse_commits("".join(rec(*r) for r in rows))
        assert [(c.commit_hash, c.commit_time_unix, tuple(c.files)) for c in cs] == \
               [(r[0], r[1], tuple(r[3])) for r in rows]
        got = m.count_landings(cs)
        assert (got.landed, got.reverted, got.by_tier) == model(cs, T)
        assert got.net_positive == got.landed - got.reverted


# ---- oracle: the real projection and aggregator -----------------------------------------------

@pytest.mark.oracle
def test_oracle_matches_autonomy_metrics(monkeypatch, tmp_path):
    am = pytest.importorskip("backend.core.ouroboros.governance.autonomy_metrics")
    for k in ("JARVIS_AUTONOMY_METRICS_BRANCH", "JARVIS_AUTONOMY_METRICS_WINDOW_DAYS",
              "JARVIS_AUTONOMY_METRICS_COMMIT_SCAN_MAX"):
        monkeypatch.delenv(k, raising=False)
    assert am._ov_trailer() == m.OV_TRAILER
    assert am._GIT_FORMAT == m.GIT_FORMAT and am._CANONICAL_TIERS == m.CANONICAL_TIERS
    assert am._git_log_args("main", 1700000000.6, 5000) == m.git_log_args("main", 1700000000.6, 5000)
    rng = random.Random(4)
    now = time.time()

    class Result:
        returncode = 0
        stdout = ""

    for _ in range(150):
        # One ref per reverted target: the domain where counting refs and counting commits agree.
        rows = random_log(rng, rng.randint(0, 25), one_ref_per_target=True)
        raw = "".join(rec(h, int(now) - 100 - i, b, f) for i, (h, _t, b, f) in enumerate(rows))
        real = am._parse_commits(raw)
        mine = m.parse_commits(raw)
        assert [(c.commit_hash, c.commit_time_unix, c.body, c.files) for c in real] == \
               [(c.commit_hash, c.commit_time_unix, c.body, c.files) for c in mine]
        for c in mine:
            assert am._is_orange(c.body) == m.is_orange(c.body)
            assert am._risk_tier(c.body) == m.risk_tier(c.body)
        r = Result()
        r.stdout = raw
        snap = am.aggregate_autonomy_metrics(repo_root=Path(tmp_path), now=now,
                                             git_runner=lambda argv, **kw: r)
        got = m.count_landings(mine)
        assert (snap.landed_count, snap.reverted_landed, snap.net_positive_landed, snap.landed_by_risk_tier) \
            == (got.landed, got.reverted, got.net_positive, got.by_tier)
