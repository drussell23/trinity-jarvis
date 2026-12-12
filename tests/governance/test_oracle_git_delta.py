"""The persistent code graph is kept current by asking git what changed.

Real git repositories (made in tmp_path), a real Oracle change scan on a
bare instance, a stand-in store that keeps metadata the way the SQLite
provider does. Nothing here loads the real graph.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

import backend.core.ouroboros.oracle as O
from backend.core import policy_file
from backend.core.ouroboros import oracle_git_delta as gd
from backend.core.ouroboros import oracle_persistence as op

POLICY = {"git_delta": True, "full_scan_every_s": 3600, "orphan_tmp_min_age_s": 60}


def git(root: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *args], cwd=str(root), env=env, check=True, capture_output=True, text=True).stdout


def write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    for name in ("a.py", "pkg/b.py", "pkg/c.py", "notes.txt"):
        write(root, name, f"# {name}\nX = 1\n")
    write(root, ".gitignore", "ignored/\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "first")
    return root


@pytest.fixture(autouse=True)
def cache_policy(monkeypatch):
    held = dict(POLICY)
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(held) if n == "oracle_cache" else real(n, *a, **k))
    return held


def run(coro):
    return asyncio.run(coro)


# -- the stamp ------------------------------------------------------------------------------------------------

def test_a_stamp_is_the_commit_and_what_differs_from_it_now(repo):
    clean = run(gd.stamp(repo, full_at=5.0, now=100.0))
    assert clean == gd.Stamp(git(repo, "rev-parse", "HEAD").strip(), (), 100.0, 5.0)
    write(repo, "a.py", "X = 2\n")
    write(repo, "new file.py", "N = 1\n")
    (repo / "pkg" / "c.py").unlink()
    write(repo, "ignored/gen.py", "G = 1\n")
    assert run(gd.stamp(repo, full_at=5.0, now=100.0)).dirty == ("a.py", "new file.py", "pkg/c.py")


def test_a_stamp_survives_its_own_encoding_and_anything_else_is_no_stamp():
    stamp = gd.Stamp("a" * 40, ("x.py", "dir with space/y.py"), 10.5, 3.0)
    assert gd.Stamp.decode(stamp.encode()) == stamp
    good = json.loads(stamp.encode())
    for bad in (None, "", "not json", "[]", json.dumps({**good, "v": 2}), json.dumps({**good, "v": True}),
                json.dumps({**good, "head": " "}), json.dumps({**good, "dirty": "x.py"}),
                json.dumps({k: v for k, v in good.items() if k != "full_at"}), json.dumps({**good, "at": "soon"})):
        assert gd.Stamp.decode(bad) is None
    assert gd.stamp_key("jarvis") == "git_stamp:jarvis"


def test_outside_a_git_work_tree_there_is_no_stamp_and_no_delta(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert run(gd.head(plain)) == "" and run(gd.stamp(plain, full_at=0.0)) is None
    assert run(gd.delta(plain, gd.Stamp("a" * 40, (), 0.0, 0.0))) == (None, "this is not a git work tree (or it has no commit)")
    assert run(gd.head(tmp_path / "missing")) == ""


# -- the three questions --------------------------------------------------------------------------------------

def test_nothing_changed_is_no_candidates(repo):
    since = run(gd.stamp(repo, full_at=0.0))
    assert run(gd.delta(repo, since)) == ((), "")


def test_committed_changes_since_the_stamp_are_candidates(repo):
    since = run(gd.stamp(repo, full_at=0.0))
    write(repo, "pkg/b.py", "X = 2\n")
    write(repo, "pkg/d.py", "D = 1\n")
    git(repo, "rm", "-q", "pkg/c.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "second")
    write(repo, "a.py", "X = 3\n")
    git(repo, "commit", "-q", "-am", "third")
    assert run(gd.delta(repo, since)) == (("a.py", "pkg/b.py", "pkg/c.py", "pkg/d.py"), "")


def test_the_working_tree_now_is_a_candidate_tracked_staged_or_untracked(repo):
    since = run(gd.stamp(repo, full_at=0.0))
    write(repo, "a.py", "X = 2\n")                                          # modified, not staged
    write(repo, "pkg/b.py", "X = 2\n")
    git(repo, "add", "pkg/b.py")                                            # staged
    write(repo, "fresh/new.py", "N = 1\n")                                  # untracked, in a new folder
    assert run(gd.delta(repo, since)) == (("a.py", "fresh/new.py", "pkg/b.py"), "")


def test_a_file_that_was_edited_at_the_stamp_and_then_put_back_is_still_a_candidate(repo):
    """Clean now, and unchanged between the commits: only the stamp remembers it."""
    write(repo, "a.py", "X = 99\n")
    since = run(gd.stamp(repo, full_at=0.0))
    assert since.dirty == ("a.py",)
    git(repo, "checkout", "-q", "--", "a.py")
    assert git(repo, "status", "--porcelain") == ""
    assert run(gd.delta(repo, since)) == (("a.py",), "")


def test_a_rename_is_both_names_and_odd_file_names_come_through_whole(repo):
    since = run(gd.stamp(repo, full_at=0.0))
    git(repo, "mv", "pkg/b.py", "pkg/moved.py")
    git(repo, "commit", "-q", "-m", "rename")
    write(repo, "odd name é 'q'.py", "O = 1\n")
    candidates, why = run(gd.delta(repo, since))
    assert why == "" and candidates == ("odd name é 'q'.py", "pkg/b.py", "pkg/moved.py")


def test_a_repository_git_does_not_look_inside_is_named_as_a_folder(repo):
    since = run(gd.stamp(repo, full_at=0.0))
    inner = repo / "embedded"
    inner.mkdir()
    git(inner, "init", "-q", "-b", "main")
    write(inner, "deep/x.py", "X = 1\n")
    git(inner, "add", "-A")
    git(inner, "commit", "-q", "-m", "inner")
    assert run(gd.delta(repo, since)) == (("embedded/",), "")


def test_a_stamp_from_another_history_cannot_be_narrowed(repo):
    elsewhere = gd.Stamp("d" * 40, (), 0.0, 0.0)
    candidates, why = run(gd.delta(repo, elsewhere))
    assert candidates is None and why == "the commit the graph was built at (dddddddddddd) is not in this repository"


def test_git_failing_is_said_and_never_raised(repo, monkeypatch):
    since = run(gd.stamp(repo, full_at=0.0))
    write(repo, "a.py", "X = 2\n")
    git(repo, "commit", "-q", "-am", "second")
    real = gd._git

    async def no_diff(root, *args):
        return (128, b"") if args[0] == "diff" else await real(root, *args)
    monkeypatch.setattr(gd, "_git", no_diff)
    assert run(gd.delta(repo, since)) == (None, "git could not compare the graph's commit with HEAD")

    async def no_status(root, *args):
        return (128, b"") if args[0] == "status" else await real(root, *args)
    monkeypatch.setattr(gd, "_git", no_status)
    assert run(gd.delta(repo, since)) == (None, "git could not report the working tree")
    assert run(gd.stamp(repo, full_at=0.0)) is None

    async def no_git(root, *args):
        raise FileNotFoundError("git")
    monkeypatch.setattr(gd, "_git", no_git)
    assert run(gd.delta(repo, since)) == (None, "this is not a git work tree (or it has no commit)")
    assert run(gd.dirty(repo)) is None


# -- the policy -------------------------------------------------------------------------------------------------

def test_the_shipped_policy_holds(monkeypatch):
    monkeypatch.undo()
    found = gd.policy()
    assert found is not None and found["git_delta"] is True and found["full_scan_every_s"] > 0 < found["orphan_tmp_min_age_s"]


@pytest.mark.parametrize("change, why", [({"git_delta": "yes"}, "git_delta is true or false"),
                                         ({"full_scan_every_s": 0}, "above zero"),
                                         ({"orphan_tmp_min_age_s": -1}, "above zero"),
                                         ({"full_scan_every_s": "daily"}, "ValueError")])
def test_a_policy_that_does_not_hold_scans_the_whole_tree_and_says_why(cache_policy, caplog, change, why):
    cache_policy.update(change)
    with caplog.at_level("WARNING", logger=gd.logger.name):
        assert gd.policy() is None
    assert why in caplog.text and "the whole tree is scanned" in caplog.text


def test_no_section_is_no_policy(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    assert gd.policy() is None


# -- in the Oracle's change scan --------------------------------------------------------------------------------

class Store:
    def __init__(self) -> None:
        self.meta: Dict[str, str] = {}
        self.fails = False

    async def get_meta(self, key: str) -> Optional[str]:
        return self.meta.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        if self.fails:
            raise OSError("database is locked")
        self.meta[key] = value


def digest(path: Path) -> str:
    return hashlib.md5(path.read_text(encoding="utf-8").encode()).hexdigest()


def oracle(repo: Path, monkeypatch, *, store: Any = None) -> Any:
    """A bare Oracle that can run its real change scan; indexing is a recorder."""
    from backend.core.ouroboros import native_scan
    monkeypatch.setenv("JARVIS_ORACLE_SWEEP_BACKPRESSURE_ENABLED", "0")
    monkeypatch.setattr(native_scan, "get_hash_files", lambda: None)
    inst = O.TheOracle.__new__(O.TheOracle)
    inst._shutting_down = False
    inst._file_hashes = {}
    inst._last_sweep = {}
    inst._repos = {"r": repo}
    inst.read: List[str] = []                                              # every file the scan looked at
    inst.indexed: List[str] = []
    provider = store if store is not None else Store()
    inst._persistence_provider = lambda: provider

    async def index_file(repo_name: str, repo_path: Path, file_path: Path) -> None:
        inst.indexed.append(str(file_path.relative_to(repo_path)))
        inst._file_hashes[f"{repo_name}:{file_path.relative_to(repo_path)}"] = digest(file_path)
    inst._index_file = index_file
    real_find = O.TheOracle._find_python_files

    async def find(root: Path) -> List[Path]:
        found = await real_find(inst, root)
        inst.read.append(f"walk:{Path(root).relative_to(repo) if Path(root) != repo else '.'}")
        return found
    inst._find_python_files = find
    return inst, provider


def scan(inst: Any, repo: Path) -> List[str]:
    return sorted(str(p.relative_to(repo)) for p in run(inst._scan_for_changes("r", repo)))


def test_the_first_scan_reads_the_whole_tree_and_leaves_a_stamp(repo, monkeypatch, caplog):
    inst, store = oracle(repo, monkeypatch)
    with caplog.at_level("INFO", logger=O.logger.name):
        changed = scan(inst, repo)
    assert changed == ["a.py", "pkg/b.py", "pkg/c.py"] and inst.read == ["walk:."]
    stamp = gd.Stamp.decode(store.meta["git_stamp:r"])
    assert stamp.head == git(repo, "rev-parse", "HEAD").strip() and stamp.dirty == () and stamp.full_at == stamp.at
    assert inst._last_sweep["r"]["narrowed"] is False
    assert inst._last_sweep["r"]["why_whole"] == "the graph has no stamp for this repository yet"
    assert "whole tree (the graph has no stamp for this repository yet) -- looked at 3 files, 3 changed" in caplog.text


def test_the_next_scan_asks_git_and_looks_at_nothing_when_nothing_changed(repo, monkeypatch, caplog):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    first = gd.Stamp.decode(store.meta["git_stamp:r"])
    inst.read.clear(), inst.indexed.clear()
    with caplog.at_level("INFO", logger=O.logger.name):
        assert scan(inst, repo) == []
    assert inst.read == [] and inst.indexed == []                          # no walk, no file read
    assert inst._last_sweep["r"] == {"narrowed": True, "why_whole": "", "looked_at": 0, "changed": 0,
                                     "refresh_ms": inst._last_sweep["r"]["refresh_ms"], "cache_hit_ratio": 1.0,
                                     "completed": True}
    assert "git delta -- looked at 0 of 3 known files, 0 changed" in caplog.text
    assert gd.Stamp.decode(store.meta["git_stamp:r"]).full_at == first.full_at   # a delta does not renew the authority


def test_only_what_git_names_is_looked_at_and_the_hash_still_decides(repo, monkeypatch):
    inst, _store = oracle(repo, monkeypatch)
    scan(inst, repo)
    write(repo, "pkg/b.py", "X = 2\n")                                      # really changed
    write(repo, "a.py", "# a.py\nX = 1\n")                                  # touched: same content
    os.utime(repo / "a.py", (time.time() + 5, time.time() + 5))
    write(repo, "pkg/new.py", "N = 1\n")                                    # untracked
    write(repo, "docs.txt", "not source\n")
    write(repo, "__pycache__/x.py", "EXCLUDED\n")
    inst.indexed.clear()
    assert scan(inst, repo) == ["pkg/b.py", "pkg/new.py"] and inst.indexed == ["pkg/b.py", "pkg/new.py"]
    assert inst._last_sweep["r"]["looked_at"] == 2 and inst.read == ["walk:."]   # no second walk


def test_a_committed_change_a_deletion_and_a_file_put_back_are_all_handled(repo, monkeypatch):
    inst, _store = oracle(repo, monkeypatch)
    write(repo, "a.py", "X = 99\n")                                         # edited when the graph is built
    scan(inst, repo)
    git(repo, "checkout", "-q", "--", "a.py")                               # put back: clean, and no commit names it
    write(repo, "pkg/b.py", "X = 5\n")
    git(repo, "rm", "-q", "pkg/c.py")
    git(repo, "commit", "-q", "-am", "second")
    inst.indexed.clear()
    assert scan(inst, repo) == ["a.py", "pkg/b.py"]                         # the deleted file is gone: not read
    assert inst._file_hashes["r:a.py"] == digest(repo / "a.py")
    inst.indexed.clear()
    assert scan(inst, repo) == []                                           # and the new stamp remembers none of it


def test_a_folder_git_does_not_look_inside_is_walked_and_only_that_folder(repo, monkeypatch):
    inst, _store = oracle(repo, monkeypatch)
    scan(inst, repo)
    inner = repo / "embedded"
    inner.mkdir()
    git(inner, "init", "-q", "-b", "main")
    write(inner, "deep/x.py", "X = 1\n")
    write(inner, "y.py", "Y = 1\n")
    inst.read.clear()
    assert scan(inst, repo) == ["embedded/deep/x.py", "embedded/y.py"] and inst.read == ["walk:embedded"]


@pytest.mark.parametrize("arrange, why", [
    (lambda inst, store, policy: policy.update(git_delta=False), "switched off (oracle_cache.git_delta)"),
    (lambda inst, store, policy: store.meta.update({"git_stamp:r": "garbage"}), "the graph has no stamp for this repository yet"),
    (lambda inst, store, policy: inst._file_hashes.clear(), "the graph holds no file of this repository"),
    (lambda inst, store, policy: store.meta.update({"git_stamp:r": gd.Stamp("d" * 40, (), 1.0, time.time()).encode()}),
     "the commit the graph was built at (dddddddddddd) is not in this repository"),
])
def test_when_git_cannot_narrow_it_the_whole_tree_is_scanned_and_the_reason_is_said(repo, monkeypatch, cache_policy,
                                                                                    arrange, why):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    arrange(inst, store, cache_policy)
    inst.read.clear()
    scan(inst, repo)
    assert inst.read == ["walk:."] and inst._last_sweep["r"]["why_whole"] == why


def test_the_whole_tree_is_read_again_on_the_policys_cadence_and_that_renews_it(repo, monkeypatch, cache_policy):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    old = gd.Stamp.decode(store.meta["git_stamp:r"])
    aged = gd.Stamp(old.head, old.dirty, old.at, time.time() - 3601)
    store.meta["git_stamp:r"] = aged.encode()
    write(repo, "ignored/gen.py", "G = 1\n")                                # git ignores it: only a full scan sees it
    inst.read.clear()
    assert scan(inst, repo) == ["ignored/gen.py"] and inst.read == ["walk:."]
    assert inst._last_sweep["r"]["why_whole"].startswith("the last full scan was 360")
    renewed = gd.Stamp.decode(store.meta["git_stamp:r"])
    assert renewed.full_at == renewed.at and time.time() - renewed.full_at < 60
    inst.read.clear()
    assert scan(inst, repo) == [] and inst.read == []                       # narrowed again


def test_a_store_that_keeps_no_metadata_or_no_policy_scans_the_whole_tree_every_time(repo, monkeypatch):
    inst, _ = oracle(repo, monkeypatch, store=object())
    scan(inst, repo)
    inst.read.clear()
    scan(inst, repo)
    assert inst.read == ["walk:."]
    inst2, store2 = oracle(repo, monkeypatch)
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    scan(inst2, repo)
    assert store2.meta == {} and inst2._last_sweep["r"]["why_whole"] == "oracle_cache is not in the policy"


def test_a_scan_that_was_cut_short_leaves_the_old_stamp(repo, monkeypatch):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    before = store.meta["git_stamp:r"]
    write(repo, "a.py", "X = 2\n")
    write(repo, "pkg/b.py", "X = 2\n")
    git(repo, "commit", "-q", "-am", "second")
    inst._shutting_down = True
    assert scan(inst, repo) == [] and store.meta["git_stamp:r"] == before and inst._last_sweep["r"]["completed"] is False
    inst._shutting_down = False
    assert scan(inst, repo) == ["a.py", "pkg/b.py"] and store.meta["git_stamp:r"] != before


def test_a_stamp_that_cannot_be_written_is_said_and_the_scan_still_returns(repo, monkeypatch, caplog):
    inst, store = oracle(repo, monkeypatch)
    store.fails = True
    with caplog.at_level("WARNING", logger=O.logger.name):
        assert scan(inst, repo) == ["a.py", "pkg/b.py", "pkg/c.py"]
    assert "the git stamp was not written" in caplog.text and store.meta == {}


def test_a_change_made_while_the_scan_runs_is_seen_by_the_next_one(repo, monkeypatch):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    write(repo, "pkg/b.py", "X = 2\n")
    real_index = inst._index_file

    async def index_then_edit(repo_name, repo_path, file_path):
        await real_index(repo_name, repo_path, file_path)
        write(repo, "pkg/c.py", "X = 77\n")                                # edited after the stamp was taken
    inst._index_file = index_then_edit
    assert scan(inst, repo) == ["pkg/b.py"]
    inst._index_file = real_index
    assert scan(inst, repo) == ["pkg/c.py"]


def test_outside_git_the_scan_is_whole_and_writes_no_stamp(tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    write(plain, "a.py", "X = 1\n")
    inst, store = oracle(plain, monkeypatch)
    assert scan(inst, plain) == ["a.py"] and store.meta == {}
    assert scan(inst, plain) == [] and inst.read == ["walk:.", "walk:."]


# -- the store is private, and a killed writer's leftovers are removed -----------------------------------------------

def test_the_store_and_its_journal_files_are_closed_to_other_users(tmp_path):
    folder = tmp_path / "oracle"
    folder.mkdir(mode=0o755)
    db = folder / "oracle.db"
    for each in (db, folder / "oracle.db-wal", folder / "oracle.db-shm", folder / "other.txt"):
        each.write_text("x")
        os.chmod(each, 0o644)
    op.make_private(db)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert [stat.S_IMODE((folder / n).stat().st_mode) for n in ("oracle.db", "oracle.db-wal", "oracle.db-shm")] == [0o600] * 3
    assert stat.S_IMODE((folder / "other.txt").stat().st_mode) == 0o644   # not the store's: not touched
    op.make_private(tmp_path / "nowhere" / "oracle.db")                    # never raises


def test_opening_the_real_store_makes_it_private(tmp_path):
    if not op.AIOSQLITE_AVAILABLE:
        pytest.skip("aiosqlite is not installed")
    db = tmp_path / "state" / "oracle.db"

    async def go():
        provider = op.AioSqliteProvider(db)
        await provider.set_meta("k", "v")
        value = await provider.get_meta("k")
        await provider.close()
        return value
    os.umask(old := os.umask(0o022))
    assert old is not None and run(go()) == "v"
    assert stat.S_IMODE(db.stat().st_mode) == 0o600 and stat.S_IMODE(db.parent.stat().st_mode) == 0o700


def test_only_old_temporary_files_of_the_cache_are_removed(tmp_path, caplog):
    cache = tmp_path / "codebase_graph.pkl"
    now = 10_000.0

    def made(name: str, age: float, size: int = 10) -> Path:
        path = tmp_path / name
        path.write_bytes(b"x" * size)
        os.utime(path, (now - age, now - age))
        return path
    old_a, old_b = made("codebase_graph.pkl.abc123.tmp", 4000, 1000), made("codebase_graph.pkl.zzz.tmp", 61, 24)
    young = made("codebase_graph.pkl.live.tmp", 59)                         # a writer may still hold it
    kept = [made("codebase_graph.pkl", 9000), made("codebase_graph.pkl.deprecated-20260616", 9000),
            made("oracle.db", 9000), made("oracle.db.corrupt.1784746099", 9000), made("other.tmp", 9000),
            made("codebase_graph.pkl.tmp", 9000)]
    (tmp_path / "codebase_graph.pkl.dir.tmp").mkdir()
    link = tmp_path / "codebase_graph.pkl.link.tmp"
    link.symlink_to(kept[2])
    with caplog.at_level("INFO", logger=op.logger.name):
        assert op.sweep_orphans(cache, min_age_s=60, now=now) == (2, 1024)
    assert not old_a.exists() and not old_b.exists() and young.exists() and all(p.exists() for p in kept)
    assert link.is_symlink() and (tmp_path / "codebase_graph.pkl.dir.tmp").is_dir()
    assert "removed 2 orphaned temporary cache file(s)" in caplog.text
    assert op.sweep_orphans(cache, min_age_s=60, now=now) == (0, 0)
    assert op.sweep_orphans(tmp_path / "no-such-folder" / "codebase_graph.pkl", min_age_s=60) == (0, 0)


def test_the_load_sweeps_with_the_policys_age_and_never_fails_on_it(tmp_path, monkeypatch, cache_policy):
    seen: List[Any] = []
    monkeypatch.setattr(op, "sweep_orphans", lambda path, *, min_age_s: seen.append((path, min_age_s)) or (0, 0))
    inst = O.TheOracle.__new__(O.TheOracle)
    inst._resolved_graph_cache_path = lambda: tmp_path / "codebase_graph.pkl"
    run(inst._sweep_orphaned_cache_files())
    assert seen == [(tmp_path / "codebase_graph.pkl", 60.0)]

    def broken(path, *, min_age_s):
        raise OSError("disk")
    monkeypatch.setattr(op, "sweep_orphans", broken)
    run(inst._sweep_orphaned_cache_files())                                # never raises
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    seen.clear()
    run(inst._sweep_orphaned_cache_files())
    assert seen == []                                                      # no policy: nothing is removed


# -- what mutation testing showed was unpinned -----------------------------------------------------------------------

def test_git_that_cannot_be_run_part_way_is_said_as_a_pair_never_as_nothing(repo, monkeypatch):
    since = run(gd.stamp(repo, full_at=0.0))
    write(repo, "a.py", "X = 2\n")
    git(repo, "commit", "-q", "-am", "second")
    real = gd._git

    async def gone_at_diff(root, *args):
        if args[0] == "diff":
            raise FileNotFoundError("git")
        return await real(root, *args)
    monkeypatch.setattr(gd, "_git", gone_at_diff)
    assert run(gd.delta(repo, since)) == (None, "git could not be run (FileNotFoundError)")


def test_a_one_letter_file_name_is_not_lost_and_a_malformed_status_entry_is(repo):
    since = run(gd.stamp(repo, full_at=0.0))
    write(repo, "z", "one letter\n")
    assert run(gd.delta(repo, since)) == (("z",), "")
    assert gd._names(b"?? z\0", status=True) == ["z"]
    assert gd._names(b"??\0M  \0XYZ\0\0 M a.py\0", status=True) == ["a.py"]
    assert gd._names(b"a.py\0b c.py\0\0", status=False) == ["a.py", "b c.py"]


def test_the_smallest_positive_ages_hold_in_the_policy(cache_policy):
    cache_policy.update(full_scan_every_s=0.001, orphan_tmp_min_age_s=0.001)
    assert gd.policy() == {"git_delta": True, "full_scan_every_s": 0.001, "orphan_tmp_min_age_s": 0.001}


def test_a_temporary_file_exactly_at_the_age_is_an_orphan(tmp_path):
    cache = tmp_path / "codebase_graph.pkl"
    path = tmp_path / "codebase_graph.pkl.edge.tmp"
    path.write_bytes(b"x")
    os.utime(path, (1000.0, 1000.0))
    assert op.sweep_orphans(cache, min_age_s=60, now=1059.0) == (0, 0) and path.exists()
    assert op.sweep_orphans(cache, min_age_s=60, now=1060.0) == (1, 1) and not path.exists()


def test_a_file_named_twice_is_looked_at_once(repo, monkeypatch):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    inner = repo / "embedded"
    inner.mkdir()
    git(inner, "init", "-q", "-b", "main")
    write(inner, "x.py", "X = 1\n")
    since = gd.Stamp.decode(store.meta["git_stamp:r"])
    twice = gd.Stamp(since.head, ("embedded/", "embedded/x.py", "a.py", "a.py"), since.at, since.full_at)
    files, why = run(inst._git_narrowed("r", repo, twice))
    assert why == "" and sorted(str(p.relative_to(repo)) for p in files) == ["a.py", "embedded/x.py"]


def test_a_full_scan_exactly_at_the_cadence_is_still_narrowed(repo, monkeypatch, cache_policy):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    since = gd.Stamp.decode(store.meta["git_stamp:r"])
    monkeypatch.setattr(O.time, "time", lambda: since.full_at + 3600)
    assert run(inst._git_narrowed("r", repo, since)) == ([], "")
    monkeypatch.setattr(O.time, "time", lambda: since.full_at + 3600.5)
    assert run(inst._git_narrowed("r", repo, since))[0] is None


def test_an_answer_from_git_that_cannot_be_used_falls_back_to_the_whole_tree(repo, monkeypatch):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)

    async def nonsense(root, since):
        raise RuntimeError("unparsable")
    monkeypatch.setattr(gd, "delta", nonsense)
    inst.read.clear()
    assert scan(inst, repo) == [] and inst.read == ["walk:."]
    assert inst._last_sweep["r"]["why_whole"] == "git's answer could not be used (RuntimeError: unparsable)"


def test_a_store_whose_metadata_cannot_be_read_scans_the_whole_tree(repo, monkeypatch):
    class Broken(Store):
        async def get_meta(self, key):
            raise OSError("database is locked")
    inst, _store = oracle(repo, monkeypatch, store=Broken())
    assert scan(inst, repo) == ["a.py", "pkg/b.py", "pkg/c.py"]
    assert inst._last_sweep["r"]["why_whole"] == "the graph has no stamp for this repository yet"
    assert run(inst._git_stamp_now("r", repo)) == (None, None)


@pytest.mark.parametrize("where", ["stamp", "narrowed", "done", "sweep"])
def test_a_cancellation_always_passes_through(repo, tmp_path, monkeypatch, where):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    since = gd.Stamp.decode(store.meta["git_stamp:r"])

    async def cancelled(*_a, **_k):
        raise asyncio.CancelledError()

    async def go():
        if where == "stamp":
            store.get_meta = cancelled
            await inst._git_stamp_now("r", repo)
        elif where == "narrowed":
            monkeypatch.setattr(gd, "delta", cancelled)
            await inst._git_narrowed("r", repo, since)
        elif where == "done":
            store.set_meta = cancelled
            await inst._git_scan_done("r", stamp=since, since=since, completed=True, narrowed=True, why_whole="",
                                      looked_at=0, changed=0, elapsed_ms=1.0)
        else:
            inst._resolved_graph_cache_path = lambda: tmp_path / "codebase_graph.pkl"
            monkeypatch.setattr(O.asyncio, "to_thread", cancelled)
            await inst._sweep_orphaned_cache_files()
    with pytest.raises(asyncio.CancelledError):
        run(go())


def test_nothing_is_stamped_when_git_gave_none_and_the_hit_ratio_counts_what_changed(repo, monkeypatch):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    before = dict(store.meta)
    run(inst._git_scan_done("r", stamp=None, since=None, completed=True, narrowed=False, why_whole="x",
                            looked_at=3, changed=1, elapsed_ms=12.34))
    assert store.meta == before
    assert inst._last_sweep["r"] == {"narrowed": False, "why_whole": "x", "looked_at": 3, "changed": 1,
                                     "refresh_ms": 12.3, "cache_hit_ratio": round(1 - 1 / 3, 4), "completed": True}
    inst._file_hashes.clear()
    run(inst._git_scan_done("r", stamp=None, since=None, completed=True, narrowed=False, why_whole="x",
                            looked_at=0, changed=0, elapsed_ms=0.0))
    assert inst._last_sweep["r"]["cache_hit_ratio"] == 0.0                 # nothing known: nothing was a hit


def test_where_it_is_wired_into_the_oracle():
    source = Path(O.__file__).read_text()
    load = source[source.index("    async def initialize(self) -> bool:"):source.index("    async def full_index(self)")]
    assert load.count("await self._sweep_orphaned_cache_files()") == 1
    assert load.index("await self._load_cache()") < load.index("await self._sweep_orphaned_cache_files()")
    built = source[source.index("    def __init__(self"):]
    assert "self._last_sweep: Dict[str, Dict[str, Any]] = {}" in built
    scan_body = source[source.index("    async def _scan_for_changes"):source.index("    def _known_files")]
    assert scan_body.count("_scan_completed = False") == 3                 # shutdown, critical memory, the pass's allowance
    assert scan_body.index("await self._git_stamp_now(") < scan_body.index("await self._find_python_files(repo_path)")


def test_an_oracle_that_was_only_allocated_can_still_scan_and_gets_its_record(repo, monkeypatch):
    """Found by the comparison: callers and a dozen tests build an Oracle
    with ``__new__`` and set only what the scan reads. The scan's summary must
    never be what fails the scan."""
    from backend.core.ouroboros import native_scan
    monkeypatch.setenv("JARVIS_ORACLE_SWEEP_BACKPRESSURE_ENABLED", "0")
    monkeypatch.setattr(native_scan, "get_hash_files", lambda: None)
    bare = O.TheOracle.__new__(O.TheOracle)
    bare._shutting_down = False
    bare._file_hashes = {}
    indexed: List[str] = []

    async def index_file(repo_name, repo_path, file_path):
        indexed.append(file_path.name)
    bare._index_file = index_file
    assert not hasattr(bare, "_last_sweep") and not hasattr(bare, "_persistence_built")
    changed = run(bare._scan_for_changes("r", repo))
    assert sorted(p.name for p in changed) == ["a.py", "b.py", "c.py"] == sorted(indexed)
    assert bare._last_sweep["r"]["narrowed"] is False and bare._last_sweep["r"]["looked_at"] == 3
    del bare._file_hashes                                                  # nor may a missing index fail the summary
    run(bare._git_scan_done("r", stamp=None, since=None, completed=True, narrowed=False, why_whole="x",
                            looked_at=0, changed=0, elapsed_ms=0.0))
    assert bare._last_sweep["r"]["cache_hit_ratio"] == 0.0


def test_a_summary_that_cannot_be_recorded_does_not_stop_the_stamp_from_being_written(repo, monkeypatch):
    inst, store = oracle(repo, monkeypatch)
    scan(inst, repo)
    since = gd.Stamp.decode(store.meta["git_stamp:r"])
    store.meta.clear()

    def broken(repo_name):
        raise RuntimeError("index")
    inst._known_files = broken
    run(inst._git_scan_done("r", stamp=since, since=since, completed=True, narrowed=True, why_whole="",
                            looked_at=0, changed=0, elapsed_ms=1.0))
    assert gd.Stamp.decode(store.meta["git_stamp:r"]) == since
