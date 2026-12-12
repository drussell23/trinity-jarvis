"""Tests for Exercise 13.5. Run: pytest docs/architecture/paper_assets/exercises/part-xiii -k ex_13_5"""
from __future__ import annotations

import hashlib
import os
import random
import shutil
import subprocess
from dataclasses import asdict

import pytest

from _exlib import load

m = load("ex_13_5_heldout_miner")


def H(sha, parents="p0", at="2026-01-01T00:00:00+00:00", opid=""):
    return f"@@{sha}|{parents}|{at}|{opid}"


def test_a_human_commit_with_one_source_and_its_test_is_kept():
    log = "\n".join([H("c1"), "", "M\tbackend/core/widget.py", "A\ttests/core/test_widget.py",
                     "M\ttests/test_b.py"])
    (c,) = m.parse_log(log)
    assert c == m.Candidate("c1", "p0", "2026-01-01T00:00:00+00:00", "backend/core/widget.py",
                            ("tests/core/test_widget.py", "tests/test_b.py"))


@pytest.mark.parametrize("lines, header, kept", [
    (["M\tbackend/a.py", "A\ttests/test_a.py"], H("x", opid="op-1"), False),        # O+V touched it
    (["M\tbackend/a.py", "A\ttests/test_a.py"], H("x", opid="  "), True),           # blank trailer
    (["M\tbackend/a.py", "A\ttests/test_a.py"], H("x", parents="p1 p2"), False),    # a merge
    (["M\tbackend/a.py", "A\ttests/test_a.py"], H("x", parents=""), False),         # a root commit
    (["M\tbackend/a.py", "M\tbackend/b.py", "A\ttests/test_a.py"], H("x"), False),  # two sources
    (["M\tbackend/a.py", "A\tbackend/new.py", "A\ttests/test_a.py"], H("x"), False),
    (["M\tbackend/a.py", "D\tbackend/old.py", "A\ttests/test_a.py"], H("x"), False),
    (["R100\tbackend/a.py\tbackend/b.py", "A\ttests/test_a.py"], H("x"), False),     # renamed source
    (["M\tbackend/a.py", "M\tbackend/conf/x.yaml", "A\ttests/test_a.py"], H("x"), True),  # non-.py ignored
    (["M\tbackend/a.py", "A\ttests/helpers.py"], H("x"), False),                    # not a test_ file
    (["M\tbackend/a.py", "D\ttests/test_a.py"], H("x"), False),                     # deleted test
    (["M\tbackend/a.py", "R090\ttests/test_o.py\ttests/test_a.py"], H("x"), False), # renamed test
    (["M\tbackend/a.py", "M\tbackend/tests/test_a.py"], H("x"), False),             # a backend test is a source
    (["A\ttests/test_a.py"], H("x"), False),                                        # no source
    (["M\tbackend/a.py"], H("x"), False),                                           # no test
])
def test_filters(lines, header, kept):
    assert bool(m.parse_log("\n".join([header] + lines))) is kept


def test_several_commits_in_log_order_and_noise_before_the_first_header():
    log = "\n".join(["M\tbackend/ignored.py", H("c1"), "M\tbackend/a.py", "A\ttests/test_a.py", "",
                     H("c2", opid="op-9"), "M\tbackend/b.py", "A\ttests/test_b.py",
                     H("c3"), "M\tbackend/c.py", "M\ttests/test_c.py", "@@c4"])
    assert [c.commit for c in m.parse_log(log)] == ["c1", "c3"]


def test_selection_key():
    c = m.Candidate("abc123", "p", "t", "backend/a.py", ("tests/test_a.py",))
    assert m.selection_key(c) == hashlib.sha256(b"abc123").hexdigest()


def test_share_and_triage_order():
    S = m.TestScore
    assert S(0, 0).share == 0.0 and S(-1, 0).share == 0.0 and S(4, 1).share == 0.75
    assert S(2, 5).share == 0.0
    assert m.triage(False, S(0, 0), None) == ("target_absent_at_parent", None)
    assert m.triage(True, S(0, 0), S(3, 0)) == ("hidden_tests_do_not_run", None)
    assert m.triage(True, S(3, 0), S(3, 0)) == ("not_decisive_passes_before", None)
    assert m.triage(True, S(3, 1), None) == ("not_decisive_fails_after", None)
    assert m.triage(True, S(3, 1), S(0, 0)) == ("not_decisive_fails_after", None)
    assert m.triage(True, S(3, 1), S(3, 1)) == ("not_decisive_fails_after", None)
    assert m.triage(True, S(3, 1), S(5, 0)) == ("kept", 0.666667)
    assert m.triage(True, S(3, 3), S(3, 0)) == ("kept", 0.0)


def _task(i, **kw):
    t = dict(task_id=f"t{i:02d}", commit=f"c{i}", parent=f"p{i}", committed_at="2026-01-01",
             target=f"backend/m{i}.py", description=f"do {i}", prompt=f"prompt {i}",
             contract="diff_capable", tests={f"tests/test_m{i}.py": "def test(): pass\n"},
             before=0.5, hidden_total=2)
    t.update(kw)
    return m.Task(**t)


def test_fingerprint_covers_the_question_not_the_label():
    tasks = [_task(i) for i in range(5)]
    fp = m.fingerprint(tasks)
    assert m.fingerprint(list(reversed(tasks))) == fp                     # order-free
    assert fp != m.fingerprint(tasks[:4])
    for change in (dict(prompt="other"), dict(contract="full_content"), dict(before=0.25),
                   dict(tests={"tests/test_m0.py": "def test(): assert 0\n"}), dict(task_id="zz")):
        assert m.fingerprint([_task(0, **change)] + tasks[1:]) != fp, change
    for same in (dict(description="reworded"), dict(commit="other"), dict(target="backend/x.py"),
                 dict(hidden_total=9), dict(committed_at="1999")):
        assert m.fingerprint([_task(0, **same)] + tasks[1:]) == fp, same
    assert m.fingerprint([]) == hashlib.sha256(b"schema=1").hexdigest()
    m.verify_taskset({"fingerprint": fp}, tasks)
    with pytest.raises(ValueError):
        m.verify_taskset({"fingerprint": fp}, [_task(0, before=0.1)] + tasks[1:])


JP = {"engine": {"name": "J-Prime"}, "adapter": {"source": "registry", "version": "v7"}}
BASE = {"engine": {"name": "J-Prime"}, "adapter": {"source": "no_adapter"}}


@pytest.mark.parametrize("arm, ident, kw, want", [
    ("trial", JP, {}, "unknown_arm"),
    ("adapter", JP, dict(organism_pid=4242), "organism_running"),
    ("adapter", JP, dict(cycle_running=True), "cycle_running"),
    ("adapter", JP, dict(cycle_running=True, within_cycle=True), None),
    ("adapter", JP, dict(lease_state="training"), "not_serving"),
    ("adapter", JP, dict(lease_state=""), "not_serving"),
    ("adapter", None, {}, "engine_not_jprime"),
    ("adapter", {"engine": {"name": "ollama"}, "adapter": JP["adapter"]}, {}, "engine_not_jprime"),
    ("adapter", {"engine": {"name": "J-Prime"}}, {}, "adapter_unknown"),
    ("adapter", {"engine": {"name": "J-Prime"}, "adapter": {"source": "x", "error": "timeout"}}, {}, "adapter_unknown"),
    ("control", JP, {}, "control_serves_adapter"),
    ("control", {"engine": {"name": "J-Prime"}, "adapter": {"source": "registry"}}, {}, "control_serves_adapter"),
    ("control", BASE, {}, None),
    ("adapter", BASE, {}, "adapter_arm_no_adapter"),
    ("adapter", JP, dict(expect_version="v8"), "version_mismatch"),
    ("adapter", JP, dict(expect_version="v7"), None),
    ("control", BASE, dict(expect_version="v7"), "version_mismatch"),
])
def test_arm_refusal(arm, ident, kw, want):
    args = dict(organism_pid=None, cycle_running=False, lease_state="serving")
    args.update(kw)
    assert m.arm_refusal(arm, ident, **args) == want


STATUSES = ["M", "A", "D", "R100", "C075", "T"]
PATHS = ["backend/a.py", "backend/b/c.py", "backend/conf.yaml", "tests/test_a.py", "tests/u/test_b.py",
         "tests/conftest.py", "docs/x.md", "backend/tests/test_z.py", "scripts/test_s.py"]


def _random_log(rng, n=30):
    lines, commits = [], []
    for i in range(n):
        parents = " ".join(f"p{j}" for j in range(rng.choice([0, 1, 1, 1, 2])))
        opid = rng.choice(["", "", "", "op-1", "op-1;op-2", " "])
        lines.append(H(f"c{i}", parents=parents, opid=opid))
        changes = []
        for _ in range(rng.randint(0, 4)):
            st, p = rng.choice(STATUSES), rng.choice(PATHS)
            changes.append((st, p, rng.choice(PATHS) if st[0] in "RC" else None))
            lines.append(f"{st}\t{p}" + (f"\t{changes[-1][2]}" if changes[-1][2] else ""))
            if rng.random() < 0.2:
                lines.append("")
        commits.append((f"c{i}", parents.split(), opid.strip(), changes))
    return "\n".join(lines), commits


def test_parse_log_matches_a_model_on_random_logs():
    rng = random.Random(2025)
    for _ in range(200):
        text, commits = _random_log(rng)
        want = []
        for sha, parents, opid, changes in commits:
            src, tests, other = [], [], False
            for st, p, new in changes:
                path, name = (new or p), (new or p).rsplit("/", 1)[-1]
                if path.startswith("tests/") and name.startswith("test_") and path.endswith(".py") and st[0] in "AM":
                    tests.append(path)
                elif path.startswith("backend/") and path.endswith(".py"):
                    if st == "M" and new is None:
                        src.append(path)
                    else:
                        other = True
            if not opid and len(parents) == 1 and len(src) == 1 and not other and tests:
                want.append((sha, src[0], tuple(sorted(tests))))
        assert [(c.commit, c.target, c.tests) for c in m.parse_log(text)] == want


# ---------------------------------------------------------------------------
# Oracles
# ---------------------------------------------------------------------------

def _hb():
    return pytest.importorskip("backend.core.ouroboros.governance.observability.heldout_benchmark")


@pytest.mark.oracle
def test_constants_and_parse_log_agree_with_the_real_module():
    hb = _hb()
    assert (m.LOG_FORMAT, m.SRC_ROOT, m.TEST_ROOT, m.ARMS, m.TASKSET_SCHEMA) == \
           (hb._LOG_FORMAT, hb._SRC_ROOT, hb._TEST_ROOT, hb.ARMS, hb.TASKSET_SCHEMA)
    rng = random.Random(11)
    for _ in range(300):
        text, _ = _random_log(rng)
        assert [asdict(c) for c in m.parse_log(text)] == [asdict(c) for c in hb.parse_log(text)]
        for c in hb.parse_log(text):
            assert m.selection_key(m.Candidate(**asdict(c))) == hb.selection_key(c)


@pytest.mark.oracle
def test_scores_fingerprints_and_arms_agree_with_the_real_module():
    hb = _hb()
    rng = random.Random(3)
    for _ in range(200):
        tot, fail = rng.randint(-1, 6), rng.randint(0, 7)
        assert m.TestScore(tot, fail).share == hb.TestScore(tot, fail).share
    for _ in range(50):
        tasks = [_task(i, prompt=rng.choice(["a", "b", "ü"]), before=rng.choice([0.0, 0.5, 1 / 3]),
                       tests={f"tests/test_{k}.py": rng.choice(["x", "y"]) for k in range(rng.randint(0, 3))})
                 for i in rng.sample(range(40), rng.randint(0, 6))]
        real = [hb.Task(**asdict(t)) for t in tasks]
        assert m.fingerprint(tasks) == hb.fingerprint(real)
        assert [t.fingerprint_part() for t in tasks] == [t.fingerprint_part() for t in real]
    codes = {"unknown arm": "unknown_arm", "the organism is running": "organism_running",
             "a training cycle is running": "cycle_running", "J-Prime is not serving": "not_serving",
             "the engine answering is not J-Prime": "engine_not_jprime",
             "the served adapter is unknown": "adapter_unknown",
             "the control arm must serve no adapter": "control_serves_adapter",
             "the adapter arm serves no adapter": "adapter_arm_no_adapter", "expected adapter": "version_mismatch"}
    idents = [None, {}, JP, BASE, {"engine": {"name": "J-Prime"}}, {"engine": None, "adapter": None},
              {"engine": {"name": "J-Prime"}, "adapter": {"source": "registry"}},
              {"engine": {"name": "J-Prime"}, "adapter": {"source": "x", "error": "e", "version": "v7"}}]
    for _ in range(600):
        arm = rng.choice(["control", "adapter", "x"])
        kw = dict(organism_pid=rng.choice([None, None, 7]), cycle_running=rng.random() < 0.3,
                  lease_state=rng.choice(["serving", "serving", "held", ""]),
                  expect_version=rng.choice(["", "", "v7", "v8"]), within_cycle=rng.random() < 0.5)
        ident = rng.choice(idents)
        r = hb.arm_refusal(arm, ident, **kw)
        want = None if r is None else next(c for k, c in codes.items() if r.startswith(k))
        assert m.arm_refusal(arm, ident, **kw) == want


@pytest.mark.oracle
def test_an_autocommitter_message_reads_as_human_to_the_miner(tmp_path, monkeypatch):
    """Documents a defect (Exercise 13.6): git's trailer parser sees only the last paragraph, and
    the AutoCommitter puts Op-ID in an earlier one, so an O+V commit passes the "no Op-ID" filter."""
    hb = _hb()
    ac = pytest.importorskip("backend.core.ouroboros.governance.auto_committer")
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    monkeypatch.setenv("JARVIS_OUROBOROS_SESSION_ID", "bt-2026-10-01-120000")
    msg = ac.AutoCommitter._build_commit_message(object.__new__(ac.AutoCommitter), "op-019a-abc-cau",
                                                  "fix the widget parser",
                                                  ("backend/core/widget.py", "tests/test_widget.py"))
    assert "\nOp-ID: op-019a-abc-cau\n" in msg
    d = tmp_path / "repo"
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*a, **k):
        return subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True, env=env, check=True, **k)
    d.mkdir()
    git("init", "-q"); git("config", "user.email", "op@example.com"); git("config", "user.name", "op")
    (d / "backend/core").mkdir(parents=True); (d / "tests").mkdir()
    (d / "backend/core/widget.py").write_text("A = 1\n")
    git("add", "-A"); git("commit", "-qm", "init")
    (d / "backend/core/widget.py").write_text("A = 2\n")
    (d / "tests/test_widget.py").write_text("def test_a():\n    pass\n")
    git("add", "-A"); git("commit", "-q", "-F", "-", input=msg)
    out = git("log", "--no-merges", f"--format={m.LOG_FORMAT}", "--name-status", "HEAD").stdout
    mined = hb.parse_log(out)
    assert [c.target for c in mined] == ["backend/core/widget.py"]       # the O+V commit is "human"
    assert [asdict(c) for c in m.parse_log(out)] == [asdict(c) for c in mined]
