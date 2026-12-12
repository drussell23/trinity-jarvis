"""Tests for Exercise 13.7. Run: pytest docs/architecture/paper_assets/exercises/part-xiii -k ex_13_7"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import os
import random
import shutil
import subprocess
from dataclasses import asdict

import pytest

from _exlib import load

m = load("ex_13_7_landing_provenance")

OPA = "op-01a1b2b2-9b7d-77ca-8f6b-6adfe8f4bb1b-jarvis"
OPB = "op-01a1b2b2-a037-7973-bae8-b5645452f723-jarvis"     # same first 12 characters as OPA
OPC = "op-01a1c9d0-0000-7000-8000-000000000000-jarvis"


def sig(op, reason="fix it", style="#"):
    return [f"{style} [Ouroboros] Modified by Ouroboros (op={op[:12]}) at 2026-10-01 12:00 UTC",
            f"{style} Reason: {reason}", ""]


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


@pytest.mark.parametrize("body, want", [
    ("fix: x\n\nOp-ID: op-1\nRisk: SAFE\n", "op-1"),
    ("fix: x\n\nOp-ID:   op-2   \n", "op-2"),
    ("fix: x\n\nClaude-Op-ID: op-3\n", ""),                 # line-anchored
    ("fix: x\n\nOp-ID: two words\n", ""),                    # one token, then end of line
    ("fix: x\n\nOp-ID:\nnext-line\n", "next-line"),          # \s* crosses the newline
    ("", ""),
    (None, ""),
])
def test_op_of(body, want):
    assert m.op_of(body) == want


def test_strip_is_the_inverse_for_one_op():
    code = ["import os", "", "def f():", "    return 1", ""]
    signed = "\n".join(sig(OPC) + code)
    assert m.strip_signature(signed, OPC) == "\n".join(code)
    assert m.strip_signature("\n".join(code), OPC) == "\n".join(code)        # no block: unchanged
    assert m.strip_signature(signed, "") == signed
    js = "\n".join(sig(OPC, style="//") + ["let a = 1;"])
    assert m.strip_signature(js, OPC) == "let a = 1;"


def test_stacked_blocks_keep_the_older_op():
    # How the injector stacks a second signature: after the old header, before the old Reason line.
    a_out = sig(OPC, "first") + ["x = 1"]
    stacked = [a_out[0]] + sig(OPA, "second") + a_out[1:]
    assert m.strip_signature("\n".join(stacked), OPA) == "\n".join(a_out)
    # Two intact blocks for the same op tag are ambiguous, and OPB shares OPA's 12-char tag.
    twice = sig(OPA) + ["x = 1"] + sig(OPB) + ["y = 2"]
    assert m.strip_signature("\n".join(twice), OPA) is None
    assert m.strip_signature("\n".join(twice), OPB) is None


@pytest.mark.parametrize("lines", [
    sig(OPC)[:1] + ["x = 1"],                     # header with no Reason line
    sig(OPC)[:2],                                 # Reason but no blank line after (end of file)
    sig(OPC)[:2] + ["x = 1"],                     # Reason followed by code, not a blank line
    ["  " + sig(OPC)[0]] + sig(OPC)[1:] + ["x"],  # indented header
])
def test_near_misses_are_not_blocks(lines):
    text = "\n".join(lines)
    assert m.strip_signature(text, OPC) == text


def test_surviving():
    assert m.surviving(None, "b0\n") is False         # file gone at the target
    assert m.surviving("b1\n", None) is True          # the commit added it
    assert m.surviving("b1\n", "b0\n") is True
    assert m.surviving("b0\n", "b0") is False         # back to its pre-commit content


def test_prove_commit():
    assert m.prove_commit("c" * 40, "no trailer here", 1.0, []) is None
    content = "\n".join(sig(OPC) + ["x = 1", ""])
    files = [m.GitFile("a.py", content, "b1", "b0"), m.GitFile("gone.py", None, "b1", "b0"),
             m.GitFile("amb.py", "\n".join(sig(OPC) + ["x"] + sig(OPC) + ["y"]), "b2", None)]
    c = m.prove_commit("c" * 40, f"t\n\nOp-ID: {OPC}\n", "1760000000", files)
    assert c.op_id == OPC and c.committed_at == 1760000000.0
    assert c.files == (m.LandedFile("a.py", sha("x = 1\n"), True),) and c.ambiguous == ("amb.py",)


def commit(sha_, op, files, at=100.0, amb=()):
    return m.LandedCommit(sha_, op, tuple(m.LandedFile(p, h, s) for p, h, s in files), tuple(amb), at)


def test_a_pass_labels_once_and_a_revert_appends():
    h = sha("x = 1\n")
    c1 = commit("a" * 40, OPC, [("backend/a.py", h, True)])
    index = {(OPC, h): ["ev1", "ev2"]}
    latest = {}
    written, rep = m.label_pass([c1], index, latest, "main")
    assert [p["subject_event_id"] for p in written] == ["ev1", "ev2"]
    assert written[0] == {"schema_version": "landing_provenance.1", "event_type": "landing_provenance",
                          "subject_event_id": "ev1", "op_id": OPC, "candidate_hash": h,
                          "commit_sha": "a" * 40, "file_path": "backend/a.py", "landing_ref": "main",
                          "landed": True, "surviving": True, "committed_at": 100.0}
    assert (rep.commits, rep.proven, rep.labels_written, rep.unchanged) == (1, 1, 2, 0)
    again, rep2 = m.label_pass([c1], index, latest, "main")            # idempotent
    assert again == [] and rep2.unchanged == 2
    reverted = commit("a" * 40, OPC, [("backend/a.py", h, False)])
    w3, _ = m.label_pass([reverted], index, latest, "main")
    assert [p["surviving"] for p in w3] == [False, False] and latest["ev1"]["surviving"] is False


def test_unproven_reasons():
    h = sha("x")
    cs = [commit("1" * 40, "op-norows", [("a.py", h, True)]),
          commit("2" * 40, "op-other", [("a.py", h, True)]),
          commit("3" * 40, "op-amb", [], amb=("b.py",)),
          commit("4" * 40, "op-amb2", [("a.py", h, True)], amb=("b.py",))]
    index = {("op-other", sha("y")): ["ev"], ("op-amb", sha("z")): ["ev3"]}
    written, rep = m.label_pass(cs, index, {}, "main")
    assert written == [] and rep.proven == 0 and rep.commits == 4
    assert rep.unproven == {"1" * 12: "no_rows", "2" * 12: "no_hash_match",
                            "3" * 12: "ambiguous_signature", "4" * 12: "no_rows"}


def test_one_row_matching_two_files_is_relabelled_on_every_pass():
    # Two files with byte-identical stripped content (two empty __init__.py), one reverted.
    h = sha("")
    c = commit("b" * 40, OPC, [("pkg/__init__.py", h, True), ("pkg/sub/__init__.py", h, False)])
    index, latest = {(OPC, h): ["ev"]}, {}
    for _ in range(3):
        written, rep = m.label_pass([c], index, latest, "main")
        assert [p["file_path"] for p in written] == ["pkg/__init__.py", "pkg/sub/__init__.py"]
        assert rep.unchanged == 0
    assert latest["ev"]["surviving"] is False             # decided by file order, not by git


def test_idempotent_on_random_inputs_with_unique_matches():
    rng = random.Random(1307)
    for _ in range(200):
        commits, index, n = [], {}, 0
        for i in range(rng.randint(1, 6)):
            op = f"op-{i}"
            files = []
            for j in range(rng.randint(0, 3)):
                h = sha(f"{i}-{j}")
                files.append((f"f{j}.py", h, rng.random() < 0.7))
                if rng.random() < 0.8:
                    index[(op, h)] = [f"ev{n}"]
                    n += 1
            commits.append(commit(f"{i:040d}", op, files))
        latest = {}
        first, _ = m.label_pass(commits, index, latest, "main")
        assert len(first) == sum(1 for c in commits for f in c.files if (c.op_id, f.blob_sha256) in index)
        second, rep = m.label_pass(commits, index, latest, "main")
        assert second == [] and rep.unchanged == len(first)


# ---------------------------------------------------------------------------
# Oracles
# ---------------------------------------------------------------------------

@pytest.mark.oracle
def test_strip_and_op_of_agree_with_the_real_code():
    ce = pytest.importorskip("backend.core.ouroboros.governance.change_engine")
    lp = pytest.importorskip("backend.core.ouroboros.governance.observability.landing_provenance")
    rng = random.Random(4)
    pieces = ["x = 1", "", "#!/usr/bin/env python", "# -*- coding: utf-8 -*-", '"""doc"""', "def f():",
              "    return 2", "# Reason: stray", "// [Ouroboros] Modified by Ouroboros (op=op-01a1b2b2-) at t"]
    for _ in range(400):
        lines = [rng.choice(pieces) for _ in range(rng.randint(0, 6))]
        text = "\n".join(lines)
        for _ in range(rng.randint(0, 3)):
            text = ce._inject_ouroboros_signature(text, rng.choice([OPA, OPB, OPC]), "goal", rng.choice(["a.py", "a.ts"]))
        for op in (OPA, OPB, OPC, ""):
            assert m.strip_signature(text, op) == ce.strip_ouroboros_signature(text, op)
        body = rng.choice(["t\n\nOp-ID: x\n", "Op-ID:\n y", "a\nOp-ID: p q\nOp-ID: r", "", "Op-ID:  z  "])
        assert m.op_of(body) == lp._op_of(body)


@pytest.mark.oracle
def test_label_pass_agrees_with_label_landings(monkeypatch, tmp_path):
    lp = pytest.importorskip("backend.core.ouroboros.governance.observability.landing_provenance")
    tr = pytest.importorskip("backend.core.ouroboros.governance.observability.trajectory_recorder")
    rng = random.Random(8)
    for trial in range(60):
        commits, index, latest = [], {}, {}
        for i in range(rng.randint(0, 5)):
            op = rng.choice(["op-1", "op-2", "op-3"])
            files = [(rng.choice(["a.py", "b.py", "c/__init__.py"]), sha(rng.choice("pqr")), rng.random() < 0.6)
                     for _ in range(rng.randint(0, 3))]
            amb = ("z.py",) if rng.random() < 0.3 else ()
            commits.append(commit(f"{trial:020d}{i:020d}", op, files, at=float(i), amb=amb))
        for op in ("op-1", "op-2", "op-4"):
            for h in rng.sample([sha(c) for c in "pqrs"], rng.randint(0, 3)):
                index[(op, h)] = [f"ev{op}{h[:4]}{k}" for k in range(rng.randint(1, 2))]
        for (op, h), eids in index.items():
            for e in eids:
                if rng.random() < 0.4 and commits:
                    c = rng.choice(commits)
                    latest[e] = {"commit_sha": c.sha, "surviving": rng.random() < 0.5, "subject_event_id": e}
        real_commits = [lp.LandedCommit(sha=c.sha, op_id=c.op_id,
                                        files=tuple(lp.LandedFile(**asdict(f)) for f in c.files),
                                        ambiguous=c.ambiguous, committed_at=c.committed_at) for c in commits]
        appended = []

        async def fake_landed(root, ref, *, depth=None, only=None):
            return real_commits

        async def fake_resolve():
            return tmp_path, "main"

        def fake_append(path, payload, tip):
            appended.append(payload)
            return tip + "+"

        monkeypatch.setattr(lp, "landed_commits", fake_landed)
        monkeypatch.setattr(lp, "resolve_repo_and_ref", fake_resolve)
        monkeypatch.setattr(lp, "_corpus_index", lambda events, ops: index)
        monkeypatch.setattr(lp, "read_labels", lambda path=None: (copy.deepcopy(latest), "tip", 0))
        monkeypatch.setattr(lp, "_append", fake_append)
        monkeypatch.setattr(lp, "_secret", lambda: "not-a-real-secret")
        monkeypatch.setattr(lp, "ledger_path", lambda: tmp_path / "labels.jsonl")
        monkeypatch.setattr(tr, "events_dir", lambda: tmp_path)
        monkeypatch.setenv("JARVIS_LANDING_PROVENANCE_ENABLED", "true")
        rep = asyncio.run(lp.label_landings())
        mine, mrep = m.label_pass(commits, index, copy.deepcopy(latest), "main")
        assert rep.error == "", rep.error
        assert [{k: v for k, v in p.items() if k not in ("label_id", "labeled_at")} for p in appended] == mine
        assert (rep.commits, rep.proven, rep.labels_written, rep.unchanged, rep.unproven) == \
               (mrep.commits, mrep.proven, mrep.labels_written, mrep.unchanged, mrep.unproven)


@pytest.mark.oracle
def test_prove_commit_agrees_with_landed_commits_on_a_real_repository(tmp_path, monkeypatch):
    lp = pytest.importorskip("backend.core.ouroboros.governance.observability.landing_provenance")
    ce = pytest.importorskip("backend.core.ouroboros.governance.change_engine")
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    d = tmp_path / "repo"
    d.mkdir()
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*a, **k):
        return subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True, env=env,
                              check=True, **k).stdout
    git("init", "-q", "-b", "main"); git("config", "user.email", "op@example.com"); git("config", "user.name", "op")
    (d / "a.py").write_text("x = 1\n"); (d / "keep.py").write_text("k = 0\n")
    git("add", "-A"); git("commit", "-qm", "base")
    (d / "a.py").write_text(ce._inject_ouroboros_signature("x = 2\n", OPC, "bump", "a.py"))
    (d / "new.py").write_text(ce._inject_ouroboros_signature("n = 1\n", OPC, "add", "new.py"))
    git("add", "-A"); git("commit", "-q", "-F", "-", input=f"feat: bump\n\nOp-ID: {OPC}\nFiles: a.py\n")
    landed = git("rev-parse", "HEAD").strip()
    (d / "a.py").write_text("x = 1\n")                                      # a later revert of a.py
    git("add", "-A"); git("commit", "-qm", "revert a.py by hand")
    monkeypatch.setenv("JARVIS_LANDING_PROVENANCE_DEPTH", "10")
    real = asyncio.run(lp.landed_commits(d, "main"))
    assert [c.sha for c in real] == [landed]
    files = []
    for p in git("diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "--diff-filter=AM", landed).split():
        at_ref = subprocess.run(["git", "-C", str(d), "rev-parse", f"main:{p}"], capture_output=True, text=True, env=env)
        before = subprocess.run(["git", "-C", str(d), "rev-parse", f"{landed}^:{p}"], capture_output=True, text=True, env=env)
        files.append(m.GitFile(p, git("show", f"{landed}:{p}"),
                               at_ref.stdout if at_ref.returncode == 0 else None,
                               before.stdout if before.returncode == 0 else None))
    ct = git("log", "-1", "--format=%ct", landed).strip()
    mine = m.prove_commit(landed, git("log", "-1", "--format=%B", landed), ct, files)
    assert asdict(mine) == asdict(real[0])
    assert {f.path: f.surviving for f in mine.files} == {"a.py": False, "new.py": True}
    assert {f.path: f.blob_sha256 for f in mine.files} == {"a.py": sha("x = 2\n"), "new.py": sha("n = 1\n")}
