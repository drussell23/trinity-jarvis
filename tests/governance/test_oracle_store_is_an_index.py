"""The code graph's store is believed only when it is an index, is never rewritten whole, and its indexer keeps to an allowance.

2026-12-06 (session ``bt-2026-12-07-030940``): the operator's store held ONE
node -- a test's sentinel, written three days earlier by a whole-store
snapshot. It was loaded as "the cached graph: 1 nodes", so the change scan
re-indexed 3,760 files with no allowance, kept nothing as it went, and was
killed after seven minutes; every session repeated it. The walk also entered
whatever a link pointed at.

Real git repositories and the real SQLite store, both in tmp_path; a real
Oracle (its semantic index a stand-in). Nothing here loads the real graph.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

import backend.core.ouroboros.oracle as O
from backend.core import policy_file
from backend.core.ouroboros import oracle_git_delta as gd
from backend.core.ouroboros import oracle_index_budget as ob
from backend.core.ouroboros import oracle_integrity as oi
from backend.core.ouroboros import oracle_persistence as op

INDEX = {"cpu_share_idle": 1.0, "cpu_share_busy": 1.0, "slice_s": 0.25, "max_files_per_pass": 1000,
         "pause_at_pressure": "critical"}
POLICY = {"git_delta": True, "full_scan_every_s": 3600, "orphan_tmp_min_age_s": 60, "min_valid_nodes": 3, "index": INDEX}
FILES = [f"m{i}.py" for i in range(5)]


def git(root: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *args], cwd=str(root), env=env, check=True, capture_output=True, text=True).stdout


def source(i: Any) -> str:
    return f"def f{i}():\n    return {i!r}\n\n\nclass C{i}:\n    def m(self):\n        return f{i}()\n"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    for i, name in enumerate(FILES):
        (root / name).write_text(source(i))
    (root / "pkg" / "deep.py").write_text(source("deep"))
    (root / "empty.py").write_text("")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "first")
    return root


@pytest.fixture(autouse=True)
def policy(monkeypatch, tmp_path):
    held = {**POLICY, "index": dict(INDEX)}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: held if n == "oracle_cache" else real(n, *a, **k))
    db = tmp_path / "store" / "oracle.db"
    monkeypatch.setattr(O.TheOracle, "_resolved_sqlite_path", staticmethod(lambda: db))
    monkeypatch.setattr(O.TheOracle, "_resolved_graph_cache_path", staticmethod(lambda: tmp_path / "store" / "graph.pkl"))
    monkeypatch.setenv("JARVIS_ORACLE_SQLITE_PERSISTENCE_ENABLED", "1")
    monkeypatch.delenv("JARVIS_ORACLE_CHECKPOINT_EVERY_N_BATCHES", raising=False)
    monkeypatch.delenv("JARVIS_ORACLE_COOP_SCAN_ENABLED", raising=False)
    from backend.core.ouroboros import native_scan
    monkeypatch.setattr(native_scan, "get_hash_files", lambda: None)
    return held


class Semantic:
    async def embed_nodes(self, nodes):
        return None


def oracle(root: Path, **repos: Path) -> Any:
    inst = O.TheOracle()
    inst._repos = {"r": root, **repos}
    inst._ensure_semantic_index = lambda: Semantic()
    return inst


async def held(inst: Any) -> Dict[str, Any]:
    """What the store itself holds, read by a second connection."""
    reader = op.AioSqliteProvider(O.TheOracle._resolved_sqlite_path())
    try:
        nodes, edges = await reader.count_nodes_edges()
        state = await reader.load()
        return {"nodes": nodes, "edges": edges, "files": sorted(state.file_hashes) if state is not None else [],
                "record": oi.Record.decode(await reader.get_meta(oi.RECORD_KEY)),
                "stamp": await reader.get_meta(gd.stamp_key("r")), "schema": await reader.get_meta("schema_version")}
    finally:
        await reader.close()


async def built(root: Path) -> Dict[str, Any]:
    """A whole index of *root*, closed; what its store then holds."""
    inst = oracle(root)
    await inst.full_index()
    await inst.shutdown()
    return await held(inst)


def said(caplog, text: str) -> bool:
    return any(text in r.getMessage() for r in caplog.records)


# -- the policy --------------------------------------------------------------------------------------------------

def test_the_shipped_policy_holds(monkeypatch):
    monkeypatch.undo()
    s = oi.settings()
    assert s is not None and s.min_valid_nodes >= 1 and 0 < s.cpu_share_busy <= s.cpu_share_idle <= 1
    assert s.slice_s > 0 and s.max_files_per_pass >= 1 and s.pause_at_pressure in oi.PRESSURE[1:]


def test_the_test_policy_parses_to_its_own_values():
    assert oi.parse(POLICY) == oi.Settings(3, 1.0, 1.0, 0.25, 1000, "critical")


@pytest.mark.parametrize("where, key, value", [
    ("top", "min_valid_nodes", 0), ("top", "min_valid_nodes", -1), ("top", "min_valid_nodes", 2.5),
    ("top", "min_valid_nodes", True), ("top", "min_valid_nodes", "many"),
    ("index", "cpu_share_idle", 0), ("index", "cpu_share_idle", 1.01), ("index", "cpu_share_idle", True),
    ("index", "cpu_share_busy", 0), ("index", "cpu_share_busy", -0.1), ("index", "cpu_share_busy", 2),
    ("index", "slice_s", 0), ("index", "slice_s", float("inf")), ("index", "slice_s", True), ("index", "slice_s", -1),
    ("index", "max_files_per_pass", 0), ("index", "max_files_per_pass", 1.5), ("index", "max_files_per_pass", True),
    ("index", "pause_at_pressure", "ok"), ("index", "pause_at_pressure", "HIGH"), ("index", "pause_at_pressure", 2),
])
def test_a_policy_that_does_not_hold_is_said_and_gives_no_settings(policy, caplog, where, key, value):
    (policy if where == "top" else policy["index"])[key] = value
    with caplog.at_level(logging.WARNING, logger=oi.logger.name):
        assert oi.settings() is None
    assert said(caplog, "oracle_cache in the policy does not hold")


@pytest.mark.parametrize("where, key", [("top", "min_valid_nodes"), ("top", "index"), ("index", "slice_s"),
                                        ("index", "cpu_share_idle"), ("index", "cpu_share_busy"),
                                        ("index", "max_files_per_pass"), ("index", "pause_at_pressure")])
def test_a_policy_with_a_key_missing_gives_no_settings(policy, where, key):
    del (policy if where == "top" else policy["index"])[key]
    assert oi.settings() is None


@pytest.mark.parametrize("key, value", [("min_valid_nodes", 1), ("cpu_share_idle", 1), ("cpu_share_busy", 0.001),
                                        ("max_files_per_pass", 1), ("pause_at_pressure", "warn")])
def test_the_smallest_values_hold(policy, key, value):
    (policy if key == "min_valid_nodes" else policy["index"])[key] = value
    assert oi.settings() is not None


# -- the record and the verdict ---------------------------------------------------------------------------------

RECORD = oi.Record(v=oi.VERSION, roots={"r": "/real/r", "p": "/real/p"}, heads={"r": "abc"}, nodes=40, at=5.0)
S = oi.parse(POLICY)


def judge(record=RECORD, **changed) -> str:
    given = {"raw": record.encode() if record is not None else None, "roots": {"r": "/real/r"}, "git_roots": ["r"],
             "nodes": 40, "settings": S, "store_schema": "1", "code_schema": 1}
    given.update(changed)
    return oi.verdict(record, **given)


def test_a_record_survives_its_own_encoding_and_anything_else_is_no_record():
    assert oi.Record.decode(RECORD.encode()) == RECORD
    for raw in (None, "", "{", "[]", '{"v": 1}', '{"v":1,"roots":[],"heads":{},"nodes":1,"at":1}',
                '{"v":1,"roots":{"r":1},"heads":{},"nodes":1,"at":1}', '{"v":1,"roots":{},"heads":{"r":null},"nodes":1,"at":1}',
                '{"v":"x","roots":{},"heads":{},"nodes":1,"at":1}'):
        assert oi.Record.decode(raw) is None


def test_the_roots_are_those_of_the_repositories_that_are_there(tmp_path):
    there, link = tmp_path / "there", tmp_path / "link"
    there.mkdir()
    link.symlink_to(there)
    (tmp_path / "a-file").write_text("")
    roots = oi.roots_now({"r": link, "gone": tmp_path / "gone", "file": tmp_path / "a-file"})
    assert roots == {"r": os.path.realpath(there)}                    # an absent repository is not a moved one


def test_an_index_of_these_repositories_is_believed():
    assert judge() == ""
    assert judge(roots={"r": "/real/r", "new": "/real/new"}, git_roots=["r", "new"]) == ""   # a repository it never indexed
    assert judge(nodes=3) == ""                                                             # exactly the least
    assert judge(store_schema=1, code_schema="1") == ""


def test_a_store_with_another_schema_is_not():
    assert "its schema is version 2; this code writes version 1" in judge(store_schema="2")
    assert "its schema is version None" in judge(store_schema=None)


def test_a_record_that_cannot_be_read_is_not():
    assert judge(record=None, raw="{") == "its record cannot be read"


def test_a_record_of_another_version_is_not():
    other = oi.Record(v=oi.VERSION + 1, roots=RECORD.roots, heads=RECORD.heads, nodes=40, at=5.0)
    assert "its record is version 2; this code reads version 1" in judge(record=other)


def test_a_store_built_where_the_repository_is_not_is_not():
    assert judge(roots={"r": "/elsewhere/r"}) == "it indexed r at /real/r; r is at /elsewhere/r"


def test_a_record_that_names_no_commit_for_a_git_repository_is_not():
    nameless = oi.Record(v=oi.VERSION, roots=RECORD.roots, heads={}, nodes=40, at=5.0)
    assert judge(record=nameless) == "its record names no commit for r"
    assert judge(record=nameless, git_roots=[]) == ""                      # not a git work tree: there is none to name
    assert judge(record=RECORD, git_roots=["r", "new"], roots={"r": "/real/r", "new": "/n"}) == ""


def test_a_store_that_holds_too_little_is_not():
    assert judge(nodes=2) == "it holds 2 node(s); an index holds at least 3 (oracle_cache.min_valid_nodes)"
    assert judge(nodes=0) != ""


def test_a_store_from_before_there_was_a_record_is_judged_on_its_size():
    assert judge(record=None) == "" and "it holds 1 node(s)" in judge(record=None, nodes=1)


def test_with_no_settings_the_record_alone_decides():
    assert judge(settings=None, nodes=0) == "" and judge(settings=None, roots={"r": "/elsewhere"}) != ""


def test_the_schema_is_asked_before_the_record_and_the_record_before_the_size():
    assert "schema" in judge(store_schema="9", roots={"r": "/elsewhere"}, nodes=0)
    assert "it indexed r" in judge(roots={"r": "/elsewhere"}, nodes=0)


# -- what an index may read -------------------------------------------------------------------------------------

@pytest.fixture
def linked(repo, tmp_path) -> Dict[str, Path]:
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "secret.py").write_text(source("secret"))
    (outside / "sub" / "more.py").write_text(source("more"))
    links = {"dir_out": repo / "vendored", "dir_in": repo / "alias", "loop": repo / "pkg" / "up",
             "file_out": repo / "leak.py", "file_in": repo / "again.py", "dangling": repo / "gone.py"}
    links["dir_out"].symlink_to(outside, target_is_directory=True)
    links["dir_in"].symlink_to(repo / "pkg", target_is_directory=True)
    links["loop"].symlink_to(repo, target_is_directory=True)
    links["file_out"].symlink_to(outside / "secret.py")
    links["file_in"].symlink_to(repo / "m0.py")
    links["dangling"].symlink_to(repo / "never.py")
    return links


def test_what_each_kind_of_path_is(repo, linked):
    root = oi.real(repo)
    assert oi.kind(repo / "pkg", root) == "dir" and oi.kind(repo / "m0.py", root) == "file"
    assert oi.kind(linked["dir_out"], root) == "" and oi.kind(linked["dir_in"], root) == "" and oi.kind(linked["loop"], root) == ""
    assert oi.kind(linked["file_out"], root) == "" and oi.kind(linked["file_in"], root) == "file"
    assert oi.kind(linked["dangling"], root) == "" and oi.kind(repo / "never.py", root) == ""
    assert oi.kind(linked["file_in"], "") == ""                             # a root that is not known holds nothing


def test_inside_is_by_real_location(repo, tmp_path):
    root = oi.real(repo)
    assert oi.inside(repo, root) and oi.inside(repo / "pkg" / "deep.py", root)
    assert not oi.inside(tmp_path, root) and not oi.inside(str(repo) + "-other", root)
    beside = tmp_path / "repository"                                        # shares the root's first letters only
    beside.mkdir()
    assert not oi.inside(beside, root)


def walked(inst: Any, root: Path) -> List[str]:
    return sorted(str(p.relative_to(root)) for p in run(inst._find_python_files(root)))


@pytest.mark.parametrize("coop", ["1", "0"])
def test_the_walk_stays_in_the_repository_and_ends(repo, linked, monkeypatch, coop):
    monkeypatch.setenv("JARVIS_ORACLE_COOP_SCAN_ENABLED", coop)
    assert walked(oracle(repo), repo) == sorted([*FILES, "again.py", "empty.py", "pkg/deep.py"])


def test_a_repository_reached_by_a_link_is_walked_as_itself(repo, tmp_path):
    via = tmp_path / "via"
    via.symlink_to(repo, target_is_directory=True)
    assert walked(oracle(via), via) == sorted([*FILES, "empty.py", "pkg/deep.py"])


def test_the_worker_given_no_root_enters_no_link(repo, linked):
    subdirs, files = O._scan_dir_chunk_worker([str(repo)])
    assert sorted(Path(d).name for d in subdirs) == ["pkg"]
    assert "leak.py" not in {Path(f).name for f in files} and "again.py" not in {Path(f).name for f in files}


def test_what_git_names_is_held_to_the_same_rule(repo, linked):
    async def go():
        inst = oracle(repo)
        await inst.full_index()
        await inst.incremental_update([])                                    # the stamp
        (repo / "m0.py").write_text(source("changed"))
        found, why = await inst._git_narrowed("r", repo, (await inst._git_stamp_now("r", repo))[1])
        await inst.shutdown()
        return sorted(str(p.relative_to(repo)) for p in found), why
    found, why = run(go())
    assert why == "" and found == ["again.py", "m0.py"]                     # the links out, the loop and the alias: not read


def test_a_named_file_that_is_a_link_out_is_not_read(repo, linked, caplog):
    async def go():
        inst = oracle(repo)
        with caplog.at_level(logging.WARNING, logger=O.logger.name):
            await inst.incremental_update([linked["file_out"], linked["file_in"]])
        hashes = sorted(inst._file_hashes)
        await inst.shutdown()
        return hashes
    assert run(go()) == ["r:again.py"]
    assert said(caplog, "is a link that leaves r")


# -- the store is believed only when it is an index ------------------------------------------------------------

async def sentinel_store() -> None:
    """The store as the operator's was found: one node, one file hash, no record."""
    import networkx as nx
    graph = nx.DiGraph()
    graph.add_node("sentinel::node", kind="file")
    prov = op.AioSqliteProvider(O.TheOracle._resolved_sqlite_path())
    await prov.save(op.GraphState(graph=graph, node_index={}, file_index={}, repo_index={}, type_index={},
                                  metrics={"total_nodes": 1, "total_edges": 0}, file_hashes={"sentinel/key.py": "deadbeef"}))
    await prov.close()


def test_a_store_that_holds_one_node_is_not_loaded_it_is_emptied_and_the_index_is_built(repo, caplog):
    async def go():
        await sentinel_store()
        assert (await held(None))["nodes"] == 1
        inst = oracle(repo)
        with caplog.at_level(logging.WARNING, logger=O.logger.name):
            loaded = await inst._load_cache()
        after_refusal = await held(inst)
        await inst.initialize()
        nodes = inst._graph._metrics["total_nodes"]
        await inst.shutdown()
        return loaded, after_refusal, nodes, await held(inst)
    loaded, emptied, nodes, rebuilt = run(go())
    assert loaded is False and emptied["nodes"] == 0 and emptied["files"] == [] and emptied["schema"] == "1"
    assert said(caplog, "the store is not an index of these repositories: it holds 1 node(s)")
    assert nodes > 20 and rebuilt["nodes"] > 20 and "sentinel/key.py" not in rebuilt["files"]
    assert rebuilt["record"] is not None and rebuilt["record"].nodes == rebuilt["nodes"]


def test_a_whole_index_writes_its_record_and_is_loaded_next_time(repo):
    async def go():
        first = await built(repo)
        again = oracle(repo)
        loaded = await again._load_cache()
        nodes, files = again._graph._metrics["total_nodes"], sorted(again._file_hashes)
        await again.shutdown()
        return first, loaded, nodes, files
    first, loaded, nodes, files = run(go())
    record = first["record"]
    assert record.v == oi.VERSION and record.roots == {"r": oi.real(repo)} and record.nodes == first["nodes"]
    assert record.heads == {"r": git(repo, "rev-parse", "HEAD").strip()}
    assert loaded is True and nodes >= first["nodes"]
    assert files == sorted(f"r:{n}" for n in [*FILES, "empty.py", "pkg/deep.py"])       # the file with no nodes too


def test_a_store_built_at_another_checkout_is_refused(repo, tmp_path, caplog):
    async def go():
        await built(repo)
        moved = tmp_path / "moved"
        shutil.copytree(repo, moved, symlinks=True)
        inst = oracle(moved)
        with caplog.at_level(logging.WARNING, logger=O.logger.name):
            loaded = await inst._load_cache()
        await inst.shutdown()
        return loaded, await held(inst)
    loaded, after = run(go())
    assert loaded is False and after["nodes"] == 0 and after["record"] is None and after["stamp"] is None
    assert said(caplog, f"it indexed r at {oi.real(repo)}; r is at {oi.real(tmp_path / 'moved')}")


def test_the_same_checkout_reached_by_a_link_is_the_same_index(repo, tmp_path):
    async def go():
        await built(repo)
        via = tmp_path / "via"
        via.symlink_to(repo, target_is_directory=True)
        inst = oracle(via)
        loaded = await inst._load_cache()
        await inst.shutdown()
        return loaded
    assert run(go()) is True


@pytest.mark.parametrize("key, value, why", [
    ("schema_version", "7", "its schema is version 7"), (oi.RECORD_KEY, "{", "its record cannot be read"),
    (oi.RECORD_KEY, oi.Record(v=9, roots={}, heads={}, nodes=1, at=1.0).encode(), "its record is version 9"),
    (oi.RECORD_KEY, oi.Record(v=1, roots={"r": "REAL"}, heads={}, nodes=1, at=1.0).encode(), "its record names no commit for r"),
])
def test_what_the_store_says_of_itself_is_checked_before_it_is_loaded(repo, caplog, key, value, why):
    async def go():
        await built(repo)
        writer = op.AioSqliteProvider(O.TheOracle._resolved_sqlite_path())
        await writer.set_meta(key, value.replace("REAL", oi.real(repo)))
        await writer.close()
        inst = oracle(repo)
        inst._adopt = lambda state: pytest.fail("a refused store was loaded")
        with caplog.at_level(logging.WARNING, logger=O.logger.name):
            loaded = await inst._load_cache()
        await inst.shutdown()
        return loaded, await held(inst)
    loaded, after = run(go())
    assert loaded is False and after["nodes"] == 0 and said(caplog, why)
    assert after["schema"] == ("7" if key == "schema_version" else "1")     # emptied; its schema row is the store's own


def test_a_store_from_before_the_record_loads_and_gets_its_record_from_the_next_whole_scan(repo):
    async def go():
        await built(repo)
        writer = op.AioSqliteProvider(O.TheOracle._resolved_sqlite_path())
        async with writer._write_txn(await writer._conn_or_open()) as conn:
            await conn.execute("DELETE FROM meta WHERE key = ?", (oi.RECORD_KEY,))
        await writer.close()
        inst = oracle(repo)
        loaded = await inst._load_cache()
        before = await held(inst)
        await inst.incremental_update([])
        await inst.shutdown()
        return loaded, before["record"], (await held(inst))["record"]
    loaded, before, after = run(go())
    assert loaded is True and before is None and after is not None and after.roots == {"r": oi.real(repo)}


def test_a_store_that_cannot_be_asked_is_not_believed(repo, caplog):
    async def go():
        await built(repo)
        inst = oracle(repo)
        prov = inst._persistence_provider()

        async def broken(key):
            raise OSError("disk I/O error")
        prov.get_meta = broken
        with caplog.at_level(logging.WARNING, logger=O.logger.name):
            fault = await inst._store_fault(prov)
            loaded = await inst._load_cache()
        await inst.shutdown()
        return fault, loaded
    fault, loaded = run(go())
    assert fault == "it could not be asked (OSError: disk I/O error)" and loaded is False


def test_a_store_that_cannot_be_emptied_is_left_to_its_own_check_and_still_not_loaded(repo, caplog):
    async def go():
        await sentinel_store()
        inst = oracle(repo)
        prov = inst._persistence_provider()
        asked = []

        async def no_clear():
            raise OSError("database is locked")

        async def load():
            asked.append("load")
            return None
        prov.clear, prov.load = no_clear, load
        with caplog.at_level(logging.WARNING, logger=O.logger.name):
            loaded = await inst._load_cache()
        await inst.shutdown()
        return loaded, asked
    loaded, asked = run(go())
    assert loaded is False and asked == ["load"] and said(caplog, "could not be emptied (OSError: database is locked)")


def test_emptying_keeps_the_schema_row_and_nothing_else(repo):
    async def go():
        await built(repo)
        prov = op.AioSqliteProvider(O.TheOracle._resolved_sqlite_path())
        await prov.clear()
        await prov.close()
        return await held(None)
    after = run(go())
    assert after == {"nodes": 0, "edges": 0, "files": [], "record": None, "stamp": None, "schema": "1"}


# -- the store is never rewritten whole; what is indexed is kept as it is indexed ------------------------------

def test_closing_with_a_partial_graph_in_memory_leaves_the_store_whole(repo):
    async def go():
        inst = oracle(repo)
        await inst.full_index()
        before = await held(inst)
        evicted = inst._evict_partition([repo / n for n in FILES], repo, "r")
        await inst.shutdown()
        return before, evicted, await held(inst)
    before, evicted, after = run(go())
    assert evicted > 10 and after["nodes"] == before["nodes"] and after["edges"] == before["edges"]
    assert after["files"] == before["files"] and after["record"] == before["record"]


def test_closing_writes_the_stores_own_counts_not_the_partial_ones_in_memory(repo):
    async def go():
        inst = oracle(repo)
        await inst.full_index()
        inst._evict_partition([repo / n for n in FILES], repo, "r")
        inst._graph._metrics["total_nodes"] = 1
        await inst.shutdown()
        reader = op.AioSqliteProvider(O.TheOracle._resolved_sqlite_path())
        metrics = __import__("json").loads(await reader.get_meta("metrics"))
        await reader.close()
        return metrics["total_nodes"], (await held(None))["nodes"]
    said_nodes, stored = run(go())
    assert said_nodes == stored > 20


def test_a_change_scan_keeps_what_it_indexed_without_waiting_for_a_close(repo):
    async def go():
        await built(repo)
        inst = oracle(repo)
        await inst._load_cache()
        (repo / "m1.py").write_text(source(1) + "\n\ndef added_later():\n    return 1\n")
        (repo / "fresh.py").write_text(source("fresh"))
        await inst.incremental_update([])
        mid = await held(inst)                                               # no close yet: the process could die here
        reader = op.AioSqliteProvider(O.TheOracle._resolved_sqlite_path())
        state = await reader.load()
        await reader.close()
        await inst.release_resources()
        return mid, sorted(k for k in state.graph.nodes if "added_later" in k or "fresh.py" in k)
    mid, nodes = run(go())
    assert "r:fresh.py" in mid["files"] and mid["stamp"] is not None
    assert any("added_later" in n for n in nodes) and any("fresh.py" in n for n in nodes)


def test_closing_keeps_what_no_scan_had_kept_yet(repo):
    """A commit that failed is tried again at the close: the file is not lost with the process."""
    async def go():
        await built(repo)
        inst = oracle(repo)
        await inst._load_cache()
        prov = inst._persistence_provider()
        real_upsert, fails = prov.upsert_files, [True]

        async def upsert(files, **kw):
            if fails[0]:
                raise OSError("database is locked")
            return await real_upsert(files, **kw)
        prov.upsert_files = upsert
        (repo / "fresh.py").write_text(source("fresh"))
        await inst.incremental_update([])
        waiting = (inst._unkept(), (await held(inst))["files"])
        fails[0] = False
        await inst.shutdown()
        return waiting, await held(inst)
    waiting, after = run(go())
    assert waiting[0] == {"r": ["fresh.py"]} and "r:fresh.py" not in waiting[1]
    assert "r:fresh.py" in after["files"]


def test_no_record_is_written_while_a_file_is_not_kept(repo):
    """The record says "this store is a whole index": never while the store lacks a file that was indexed."""
    async def go():
        first = await built(repo)
        inst = oracle(repo)
        await inst._load_cache()
        inst._file_hashes["r:m1.py"] = "another hash than the store holds"
        await inst._record_index(True)
        unkept, lacking = inst._unkept(), await held(inst)
        inst._file_hashes["r:m1.py"] = inst._kept_hashes["r:m1.py"]
        await inst._record_index(True)
        whole = await held(inst)
        await inst.release_resources()
        return first, unkept, lacking, whole
    first, unkept, lacking, whole = run(go())
    assert unkept == {"r": ["m1.py"]} and lacking["record"] == first["record"]         # the earlier record, untouched
    assert whole["record"].at > first["record"].at                                     # and written once all is kept


def test_an_index_that_was_suspended_writes_no_record(repo):
    """Shutdown or critical memory suspends a build (the batch loop says so): what is there is not a whole index."""
    async def go():
        inst = oracle(repo)

        async def suspended(*a, **k):
            return True
        inst._run_index_batches = suspended
        await inst.full_index()
        cut, after = inst._index_cut, await held(inst)
        await inst.release_resources()
        return cut, after
    cut, after = run(go())
    assert cut is True and after["record"] is None


def test_a_repository_that_is_not_git_has_a_record_with_no_commit_and_is_believed(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()
    for i in range(3):
        (root / f"m{i}.py").write_text(source(i))

    async def go():
        first = await built(root)
        again = oracle(root)
        loaded = await again._load_cache()
        await again.shutdown()
        return first, loaded
    first, loaded = run(go())
    assert first["record"].heads == {"r": ""} and first["record"].roots == {"r": oi.real(root)} and loaded is True


def test_named_files_are_kept_too(repo):
    async def go():
        await built(repo)
        inst = oracle(repo)
        await inst._load_cache()
        (repo / "named.py").write_text(source("named"))
        await inst.incremental_update([repo / "named.py"])
        mid = await held(inst)
        await inst.release_resources()
        return mid
    assert "r:named.py" in run(go())["files"]


def test_a_file_is_marked_kept_only_once_its_commit_succeeded(repo, caplog):
    async def go():
        await built(repo)
        inst = oracle(repo)
        await inst._load_cache()
        prov = inst._persistence_provider()
        real_upsert, fails = prov.upsert_files, [True]

        async def upsert(files, **kw):
            if fails[0]:
                raise OSError("database is locked")
            return await real_upsert(files, **kw)
        prov.upsert_files = upsert
        (repo / "fresh.py").write_text(source("fresh"))
        with caplog.at_level(logging.WARNING, logger=O.logger.name):
            await inst.incremental_update([])
        failed = (await held(inst), dict(inst._last_sweep["r"]), inst._unkept())
        fails[0] = False
        await inst.incremental_update([])
        kept = (await held(inst), dict(inst._last_sweep["r"]), inst._unkept())
        await inst.release_resources()
        return failed, kept
    failed, kept = run(go())
    assert "r:fresh.py" not in failed[0]["files"] and failed[2] == {"r": ["fresh.py"]}
    assert failed[0]["stamp"] is None and failed[1]["completed"] is False       # git is not told "up to date"
    assert said(caplog, "sqlite incremental checkpoint failed")
    assert "r:fresh.py" in kept[0]["files"] and kept[2] == {} and kept[0]["stamp"] is not None and kept[1]["completed"] is True


def test_nothing_is_evicted_from_memory_that_the_store_does_not_hold(repo, monkeypatch):
    """With the per-batch commit switched off, a subtree is still kept before it is evicted."""
    src = __import__("inspect").getsource(O.TheOracle._index_repository)
    assert src.index("await self._keep()") < src.index("await prov.checkpoint_wal()") < src.index("self._evict_partition(")


def test_a_cold_index_starts_from_an_empty_store(repo):
    async def go():
        await built(repo)
        (repo / "m4.py").unlink()
        inst = oracle(repo)
        await inst.full_index()
        await inst.shutdown()
        return await held(inst)
    after = run(go())
    assert "r:m4.py" not in after["files"] and after["record"].nodes == after["nodes"]


def test_keys_of_no_known_repository_are_left_alone(repo):
    async def go():
        inst = oracle(repo)
        await inst.full_index()
        inst._file_hashes["sentinel/key.py"] = "deadbeef"
        inst._file_hashes["other:x.py"] = "cafe"
        unkept, kept = inst._unkept(), await inst._keep()
        await inst.shutdown()
        return unkept, kept
    assert run(go()) == ({}, 0)


def test_an_oracle_that_was_only_allocated_keeps_nothing_and_says_all_is_kept():
    bare = O.TheOracle.__new__(O.TheOracle)
    bare._file_hashes = {"r:a.py": "1"}
    bare._repos = {"r": Path("/nowhere")}
    assert bare._keeping_store() is None and bare._all_kept() is True and run(bare._keep()) == 0
    assert run(bare._pass_ends(3)) is False and run(bare._scan_step(1)) is False


# -- the indexer keeps to its allowance --------------------------------------------------------------------------

def test_a_cold_index_ends_at_its_file_allowance_and_later_passes_go_on_from_there(repo, policy, monkeypatch, caplog):
    monkeypatch.setattr(O.OracleConfig, "MAX_PARALLEL_FILES", 1)
    policy["index"]["max_files_per_pass"] = 3

    async def go():
        inst = oracle(repo)
        with caplog.at_level(logging.INFO, logger=O.logger.name):
            await inst.full_index()
        cold = (await held(inst), inst._index_pass.files, inst._index_cut)
        await inst.incremental_update([])
        second = (await held(inst), inst._index_pass.files)
        policy["index"]["max_files_per_pass"] = 1000
        await inst.incremental_update([])
        third = await held(inst)
        await inst.shutdown()
        return cold, second, third
    cold, second, third = run(go())
    assert cold[1] == 3 and cold[2] is True and len(cold[0]["files"]) == 3 and cold[0]["record"] is None
    assert said(caplog, "this pass ends here: this pass's 3 files are indexed")
    assert second[1] == 3 and len(second[0]["files"]) == 6 and second[0]["record"] is None and second[0]["stamp"] is None
    assert len(third["files"]) == 7 and third["record"] is not None and third["stamp"] is not None


def test_a_scan_ends_at_once_under_memory_pressure_and_the_next_one_goes_on(repo, policy):
    policy["index"].update(slice_s=1e-9, pause_at_pressure="high")

    async def go():
        await built(repo)
        inst = oracle(repo)
        await inst._load_cache()
        level = ["high"]
        inst._pressure_level = lambda: level[0]
        (repo / "m0.py").write_text(source("changed"))
        await inst.incremental_update([])
        pressed = (dict(inst._last_sweep["r"]), inst._index_pass.stopped, (await held(inst))["stamp"])
        level[0] = "warn"
        await inst.incremental_update([])
        calm = (dict(inst._last_sweep["r"]), inst._index_pass.stopped, (await held(inst))["stamp"])
        await inst.shutdown()
        return pressed, calm
    pressed, calm = run(go())
    assert pressed[0]["completed"] is False and pressed[2] is None
    assert pressed[1] == "memory pressure is high (oracle_cache.index.pause_at_pressure: high)"
    assert calm[0]["completed"] is True and calm[1] == "" and calm[2] is not None and calm[0]["changed"] == 1


def test_the_pressure_reading_is_the_shared_gates(repo):
    inst = oracle(repo)
    inst._memory_gate = lambda: None
    assert inst._pressure_level() == "ok"
    from backend.core.ouroboros.governance.memory_pressure_gate import PressureLevel

    class Gate:
        def pressure(self):
            return PressureLevel.HIGH
    inst._memory_gate = lambda: Gate()
    assert inst._pressure_level() == "high"
    run(inst.release_resources())


class Clock:
    def __init__(self):
        self.now, self.slept = 100.0, []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def a_pass(clock, *, busy=lambda: False, pressure=lambda: "ok", **index):
    settings = oi.parse({**POLICY, "index": {**INDEX, "cpu_share_idle": 0.5, "cpu_share_busy": 0.1, **index}})
    return ob.Pass(settings, busy=busy, pressure=pressure, clock=clock, sleep=clock.sleep)


@pytest.mark.parametrize("worked, share, rest", [(1.0, 0.5, 1.0), (1.0, 0.1, 9.0), (2.0, 0.25, 6.0), (1.0, 1.0, 0.0),
                                                 (0.0, 0.5, 0.0), (-1.0, 0.5, 0.0), (1.0, 0.0, 0.0), (1.0, 1.5, 0.0)])
def test_the_rest_that_keeps_work_to_its_share(worked, share, rest):
    assert ob.rest_for(worked, share) == pytest.approx(rest)


def test_a_pass_works_a_slice_then_rests_to_its_idle_share():
    clock = Clock()
    p = a_pass(clock)
    clock.now += 0.2
    assert run(p.after(1)) == "" and clock.slept == []                     # the slice is not done
    clock.now += 0.05
    assert run(p.after(1)) == "" and clock.slept == [pytest.approx(0.25)]  # 0.25 s worked at a half share
    clock.now += 0.25
    assert run(p.after(0)) == "" and clock.slept == [pytest.approx(0.25), pytest.approx(0.25)]   # the next slice counts from the rest's end
    assert p.files == 2 and p.rested_s == pytest.approx(0.5)


def test_while_an_operation_runs_the_share_is_the_busy_one_asked_at_every_slice():
    clock, busy = Clock(), [True]
    p = a_pass(clock, busy=lambda: busy[0])
    clock.now += 1.0
    run(p.after(1))
    busy[0] = False
    clock.now += 1.0
    run(p.after(1))
    assert clock.slept == [pytest.approx(9.0), pytest.approx(1.0)]


def test_a_busy_reading_that_fails_is_the_smaller_share():
    clock = Clock()

    def broken():
        raise RuntimeError("advisor")
    p = a_pass(clock, busy=broken)
    clock.now += 1.0
    assert run(p.after(1)) == "" and clock.slept == [pytest.approx(9.0)]


def test_a_pass_ends_exactly_at_its_file_allowance_and_stays_ended():
    clock = Clock()
    p = a_pass(clock, max_files_per_pass=3)
    assert run(p.after(2)) == "" and run(p.after(0)) == ""
    why = run(p.after(1))
    assert why == "this pass's 3 files are indexed (oracle_cache.index.max_files_per_pass)" == p.stopped
    assert run(p.after(5)) == why and p.files == 3 and clock.slept == []


@pytest.mark.parametrize("level, pause_at, ends", [("ok", "warn", False), ("warn", "warn", True), ("high", "warn", True),
                                                   ("warn", "high", False), ("high", "high", True), ("critical", "high", True),
                                                   ("high", "critical", False), ("critical", "critical", True),
                                                   ("unknown", "warn", False)])
def test_a_pass_ends_at_the_pause_level_or_above(level, pause_at, ends):
    clock = Clock()
    p = a_pass(clock, pressure=lambda: level, pause_at_pressure=pause_at)
    clock.now += 1.0
    why = run(p.after(1))
    assert bool(why) is ends and (clock.slept == []) is ends               # a pass that ends does not rest first
    if ends:
        assert why == f"memory pressure is {level} (oracle_cache.index.pause_at_pressure: {pause_at})"


def test_pressure_is_looked_at_once_a_slice_not_at_every_file():
    clock, asked = Clock(), []
    p = a_pass(clock, pressure=lambda: asked.append(1) or "ok")
    for _ in range(50):
        run(p.after(1))
    assert asked == []
    clock.now += 0.25
    run(p.after(1))
    assert asked == [1]


def test_a_pressure_reading_that_fails_or_is_absent_does_not_end_the_pass():
    clock = Clock()

    def broken():
        raise RuntimeError("gate")
    for pressure in (broken, None):
        p = ob.Pass(oi.parse(POLICY), busy=lambda: False, pressure=pressure, clock=clock, sleep=clock.sleep)
        clock.now += 1.0
        assert run(p.after(1)) == ""


def test_with_no_settings_a_pass_has_no_allowance_of_its_own():
    clock = Clock()
    p = ob.Pass(None, clock=clock, sleep=clock.sleep)
    clock.now += 100.0
    assert run(p.after(10 ** 6)) == "" and clock.slept == [] and p.files == 0 and p.stopped == ""


def test_the_busy_signal_is_the_advisors_and_never_raises(monkeypatch):
    from backend.core.ouroboros.governance import operation_advisor
    monkeypatch.setattr(operation_advisor, "get_advisor_busy_count", lambda: 2)
    assert ob.advisor_busy() is True
    monkeypatch.setattr(operation_advisor, "get_advisor_busy_count", lambda: 0)
    assert ob.advisor_busy() is False

    def broken():
        raise RuntimeError("advisor")
    monkeypatch.setattr(operation_advisor, "get_advisor_busy_count", broken)
    assert ob.advisor_busy() is False


def test_a_pass_begun_by_the_oracle_reads_the_policy_and_the_shared_pressure(repo, policy):
    policy["index"].update(cpu_share_idle=0.5, max_files_per_pass=7)

    async def go():
        inst = oracle(repo)
        await inst._begin_pass(cold=False)
        made = inst._index_pass
        await inst.release_resources()
        return made, inst
    made, inst = run(go())
    assert made._s.max_files_per_pass == 7 and made._s.cpu_share_idle == 0.5 and made._busy is ob.advisor_busy
    assert made._pressure == inst._pressure_level and inst._index_cut is False
