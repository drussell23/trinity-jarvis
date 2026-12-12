"""Tests for Exercise 11.8. Run: pytest docs/architecture/paper_assets/exercises/part-xi -k ex_11_8"""
from __future__ import annotations

import asyncio
import random
from pathlib import Path

import pytest

from _exlib import load

m = load("ex_11_8_batch_apply")

EXEC = "/ws/exec"          # the isolation worktree the engine writes
PROJ = "/ws/proj"          # the operator's checkout, which a batch must never touch


def engine_for(fs, fail=(), raise_on=(), err="verify failed", calls=None):
    def engine(target, content):
        if calls is not None:
            calls.append(target)
        name = target.rsplit("/", 1)[-1]
        if name in raise_on:
            raise RuntimeError("boom")
        if name in fail:
            return err                     # the engine undid its own file: it never wrote it
        fs[target] = content.encode()
        return None
    return engine


def test_iter_candidate_files():
    cand = {"file_path": "p.py", "full_content": "x", "files": [
        {"file_path": "a.py", "full_content": "1"}, {"file_path": "./a.py", "full_content": "2"},
        {"file_path": "a.py", "full_content": "3"}, "junk", {"file_path": "", "full_content": "z"},
        {"file_path": "b.py", "full_content": 5}, {"file_path": "c.py", "full_content": None}]}
    assert m.iter_candidate_files(cand) == [("a.py", "1"), ("./a.py", "2"), ("c.py", "")]
    assert m.iter_candidate_files(cand, multi_enabled=False) == [("p.py", "x")]
    assert m.iter_candidate_files({"file_path": "p.py", "full_content": None, "files": []}) == [("p.py", "")]
    assert m.iter_candidate_files({"files": [{"file_path": "", "full_content": "z"}]}) == [("", "")]
    assert m.resolve("/r", "./a.py") == m.resolve("/r", "a.py") == "/r/a.py"
    assert m.resolve("/r", "/abs/b.py") == "/abs/b.py"


def test_session_w_four_new_files_land():
    fs = {}
    files = [("tests/s/test_%s.py" % k, "def test_%s():\n    assert True\n" % k)
             for k in ("dedup", "ttl", "isolation", "marker_refresh")]
    snaps = m.capture_snapshots(fs, EXEC, [], files)
    assert snaps == {}
    res = m.apply_batch(fs, files, snaps, engine_for(fs), EXEC)
    assert (res.success, res.rolled_back, res.failed_index, res.error) == (True, False, None, None)
    assert sorted(fs) == sorted(EXEC + "/" + fp for fp, _ in files)


def test_failure_restores_bytes_exactly_and_only_in_the_execution_tree():
    pre = {
        EXEC + "/crlf.py": b"x = 1\r\ny = 2\r\n",
        EXEC + "/latin.py": b"s = '\xe9t\xe9'\n",          # not valid UTF-8
        PROJ + "/crlf.py": b"operator's own edit\n",
        PROJ + "/new.py": b"operator-only file\n",
    }
    fs = dict(pre)
    files = [("crlf.py", "x = 10\n"), ("latin.py", "s = 'ete'\n"), ("new.py", "brand new\n"), ("bad.py", "!")]
    snaps = m.capture_snapshots(fs, EXEC, ["crlf.py"], files)
    assert snaps == {"crlf.py": pre[EXEC + "/crlf.py"], "latin.py": pre[EXEC + "/latin.py"]}
    res = m.apply_batch(fs, files, snaps, engine_for(fs, fail={"bad.py"}), EXEC)
    assert fs == pre                                    # byte-exact, and the operator tree untouched
    assert (res.success, res.rolled_back, res.failed_index) == (False, True, 3)
    assert res.restored == ["crlf.py", "latin.py"] and res.removed == ["new.py"]
    assert res.error == "multi_file_apply failed on bad.py (file 4/4): verify failed"


def test_engine_raise_and_empty_error():
    fs = {}
    res = m.apply_batch(fs, [("a.py", "1"), ("b.py", "2")], {}, engine_for(fs, raise_on={"a.py"}), EXEC)
    assert (res.success, res.rolled_back, res.failed_index) == (False, False, 0)   # nothing to undo
    assert res.error == "multi_file_apply failed on a.py (file 1/2): change_engine_raise: boom"
    res = m.apply_batch(fs, [("a.py", "1"), ("b.py", "2")], {}, engine_for(fs, fail={"b.py"}, err=""), EXEC)
    assert res.error.endswith("(file 2/2): unknown") and res.removed == ["a.py"] and fs == {}


def test_two_spellings_of_one_new_file():
    fs = {}
    files = m.iter_candidate_files({"files": [{"file_path": "n.py", "full_content": "1"},
                                              {"file_path": "./n.py", "full_content": "2"},
                                              {"file_path": "z.py", "full_content": "3"}]})
    res = m.apply_batch(fs, files, m.capture_snapshots(fs, EXEC, [], files), engine_for(fs, fail={"z.py"}), EXEC)
    assert fs == {} and res.removed == ["n.py"] and res.rolled_back is True


def test_fanout_guard_rejects_before_any_write():
    fs, calls = {}, []
    files = [("f%d.py" % i, "x") for i in range(6)]
    res = m.apply_batch(fs, files, {}, engine_for(fs, calls=calls), EXEC, max_files=m.DEFAULT_MAX_FILES_PER_OP)
    assert (res.success, res.rolled_back, res.error) == (False, False, m.FANOUT_DENIAL_REASON)
    assert calls == [] and fs == {}
    res = m.apply_batch(fs, files[:5], {}, engine_for(fs, calls=calls), EXEC, max_files=5)
    assert res.success and len(calls) == 5


def test_random_batches_are_all_or_nothing():
    rng = random.Random(1108)
    for _ in range(400):
        names = ["m%d.py" % i for i in range(8)]
        pre = {EXEC + "/" + n: bytes(rng.randrange(256) for _ in range(rng.randint(0, 12)))
               for n in names if rng.random() < 0.5}
        pre.update({PROJ + "/" + n: b"operator" for n in names if rng.random() < 0.3})
        fs = dict(pre)
        picked = rng.sample(names, rng.randint(1, 6))
        files = [(rng.choice(["", "./"]) + n, "v%d" % i) for i, n in enumerate(picked)]
        fail = {rng.choice(picked)} if rng.random() < 0.6 else set()
        res = m.apply_batch(fs, files, m.capture_snapshots(fs, EXEC, [], files), engine_for(fs, fail=fail), EXEC)
        if fail:
            assert fs == pre and not res.success
        else:
            want = dict(pre)
            want.update({EXEC + "/" + fp.lstrip("./"): c.encode() for fp, c in files})
            assert fs == want and res.success


# ---- oracle: the real helpers ------------------------------------------------------------------

def random_candidate(rng):
    def entry():
        r = rng.random()
        if r < 0.1:
            return "junk"
        return {"file_path": rng.choice(["a.py", "./a.py", "b.py", "", "c/d.py", None]),
                "full_content": rng.choice(["x", "", None, 3, "y\n"])}
    c = {"file_path": rng.choice(["p.py", "", None]), "full_content": rng.choice(["P", None, ""])}
    if rng.random() < 0.8:
        c["files"] = rng.choice([[], [entry() for _ in range(rng.randint(1, 6))], "notalist"])
    return c


@pytest.mark.oracle
def test_oracle_iter_candidate_files(monkeypatch):
    orch = pytest.importorskip("backend.core.ouroboros.governance.orchestrator")
    rng = random.Random(8)
    for i in range(500):
        cand = random_candidate(rng)
        on = i % 4 != 0
        monkeypatch.setenv("JARVIS_MULTI_FILE_GEN_ENABLED", "true" if on else "false")
        assert orch.GovernedOrchestrator._iter_candidate_files(cand) == m.iter_candidate_files(cand, on)


@pytest.mark.oracle
def test_oracle_apply_multi_file_candidate_when_roots_coincide(monkeypatch, tmp_path):
    orch = pytest.importorskip("backend.core.ouroboros.governance.orchestrator")
    ce = pytest.importorskip("backend.core.ouroboros.governance.change_engine")
    monkeypatch.setenv("JARVIS_LESSON_MEMORY_ENABLED", "false")
    monkeypatch.delenv("JARVIS_APPLY_FLUSH_FREEZE_ENABLED", raising=False)
    rng = random.Random(9)
    for trial in range(40):
        root = tmp_path / ("t%d" % trial)
        root.mkdir()
        names = ["m%d.py" % i for i in range(5)]
        pre = {n: "old %d\nline\n" % i for i, n in enumerate(names) if rng.random() < 0.5}
        for n, text in pre.items():
            (root / n).write_text(text)
        picked = rng.sample(names, rng.randint(2, 5))
        files = [(n, "new %s\n" % n) for n in picked]
        fail = rng.choice(picked) if rng.random() < 0.7 else None

        class Engine:
            async def execute(self, req):
                tgt = Path(req.target_file)
                if tgt.name == fail:
                    return ce.ChangeResult(op_id=req.op_id, success=False, phase_reached=ce.ChangePhase.APPLY,
                                           rolled_back=True, error="verify failed")
                tgt.write_text(req.proposed_content)
                return ce.ChangeResult(op_id=req.op_id, success=True, phase_reached=ce.ChangePhase.APPLY,
                                       rolled_back=False)

        class Fake:
            class _config:
                project_root = root

            class _stack:
                change_engine = Engine()

            def _build_profile(self, ctx):
                return None

            def _swe_bench_write_root(self, ctx):
                return None

            async def _record_ledger(self, *a, **k):
                return None

        class Ctx:
            op_id = "op-oracle"
            description = "oracle"
            target_files = ()

        snaps_text = {n: (root / n).read_text(errors="replace") for n in picked if (root / n).exists()}
        real = asyncio.run(orch.GovernedOrchestrator._apply_multi_file_candidate(
            Fake(), Ctx(), {}, files, snaps_text))
        real_disk = {p.name: p.read_bytes() for p in root.iterdir()}

        fs = {"/r/" + n: t.encode() for n, t in pre.items()}

        def engine(target, content):
            if target.rsplit("/", 1)[-1] == fail:
                return "verify failed"
            fs[target] = content.encode()
            return None

        mine = m.apply_batch(fs, files, m.capture_snapshots(fs, "/r", [], files), engine, "/r")
        assert {k.rsplit("/", 1)[-1]: v for k, v in fs.items()} == real_disk
        assert (mine.success, mine.error) == (real.success, real.error)
        # The real flag also ORs in the failing file's own rollback flag, which this stub sets.
        assert real.rolled_back == (mine.rolled_back or fail is not None)
