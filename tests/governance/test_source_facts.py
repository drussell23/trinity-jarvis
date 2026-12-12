"""source_facts: a governance file is parsed once per content, and an old record is never served."""
from __future__ import annotations

import ast
import asyncio
import json
import os
import random
import sqlite3
import stat
import threading
from pathlib import Path
from typing import List, Optional, Tuple

import pytest

from backend.core.ouroboros.governance.meta import cross_kingdom_boundary as ckb
from backend.core.ouroboros.governance.meta import source_facts as sf

REPO = Path(__file__).resolve().parents[2]
GOVERNANCE = REPO / "backend/core/ouroboros/governance"
WINDOW_NS = 2_000_000_000


def _bounds(**over) -> sf.Bounds:
    base = dict(stat_trust_window_ns=WINDOW_NS, memory_max_files=64, ast_max_files=8, disk_enabled=True,
                disk_busy_timeout_ms=500, disk_max_rows=1000)
    return sf.Bounds(**{**base, **over})


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    """A cache folder and bounds of this test's own; nothing kept from another test."""
    folder = tmp_path / "facts-cache"
    monkeypatch.setenv(sf.CACHE_DIR_ENV, str(folder))
    held = {"b": _bounds()}
    monkeypatch.setattr(sf, "bounds", lambda: held["b"])
    sf.reset_for_tests()
    yield held
    sf.reset_for_tests()


def _new_process():
    """What a fresh process starts with: nothing in memory, the disk tier as it is."""
    sf.reset_for_tests()


def _aged(path: Path, seconds: float = 60.0) -> Path:
    old = path.stat().st_mtime_ns - int(seconds * 1e9)
    os.utime(path, ns=(old, old))
    return path


def _write(path: Path, text: str, *, aged: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return _aged(path) if aged else path


# -- the legacy walkers, verbatim from main 2aef006201, as the parity oracle ------------------------------
def _legacy_imports(source: str, prefix: str) -> Tuple[Tuple[int, str], ...]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ()
    violations: List[Tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == prefix or module.startswith(prefix + "."):
                violations.append((int(node.lineno), str(module)))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name or ""
                if name == prefix or name.startswith(prefix + "."):
                    violations.append((int(node.lineno), str(name)))
    return tuple(violations)


def _legacy_calls(source: str, names: Tuple[str, ...]) -> Tuple[Tuple[int, str], ...]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ()
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if func.attr not in names:
            continue
        found.append((node.lineno, func.attr))
    return tuple(found)


def _by_facts(source: str, prefix: str, names: Tuple[str, ...]):
    facts = sf.extract(source)
    return (ckb._forbidden(facts, prefix),
            tuple((line, attr) for line, attr in getattr(facts, "attr_calls", ()) if attr in names))


SAMPLE = '''
import os, a.b
from a.b.c import d as e
from . import sibling
from .. import up
def f(x):
    import a.b.lazy
    from a.b import late
    x.model_for_route(1).other(2)
    g(3)
    return x.y.z.dw_allowed_for_route()
class K:
    def m(self):
        self.block_mode_for_route(lambda: self.q.model_for_route())
'''


# -- the extractor ----------------------------------------------------------------------------------------
def test_one_walk_yields_every_import_and_attribute_call_in_walk_order():
    facts = sf.extract(SAMPLE)
    assert ("from", "") in {(kind, module) for _, kind, module in facts.imports}     # a relative import
    assert [m for _, k, m in facts.imports if k == "import"] == ["os", "a.b", "a.b.lazy"]
    assert [m for _, k, m in facts.imports if k == "from"] == ["a.b.c", "", "", "a.b"]
    assert [attr for _, attr in facts.attr_calls] == [
        "other", "dw_allowed_for_route", "block_mode_for_route", "model_for_route", "model_for_route"]
    assert sf.counts["parse"] == 1


def test_the_sample_matches_both_legacy_walkers_exactly():
    names = ("dw_allowed_for_route", "block_mode_for_route", "model_for_route")
    assert _by_facts(SAMPLE, "a.b", names) == (_legacy_imports(SAMPLE, "a.b"), _legacy_calls(SAMPLE, names))
    assert _legacy_imports(SAMPLE, "a.b") and _legacy_calls(SAMPLE, names)


@pytest.mark.parametrize("source", ["def broken(:\n", "x = (\n", ""])
def test_a_file_that_does_not_parse_has_no_facts_and_one_that_is_empty_has_empty_ones(source):
    facts = sf.extract(source)
    assert (facts is None) == bool(source)
    if not source:
        assert facts == sf.FileFacts((), ())


def test_every_real_governance_file_matches_both_legacy_walkers():
    """Exact parity over a seeded third of the live tree (the whole tree is ~1,420 parses twice)."""
    files = sorted(p for p in GOVERNANCE.rglob("*.py") if "__pycache__" not in p.parts)
    names = ("dw_allowed_for_route", "block_mode_for_route", "model_for_route", "get", "append")
    prefixes = ("backend.core.coding_council", "backend.core", "os", "typing")
    checked = 0
    for path in random.Random(1210).sample(files, len(files) // 3):
        source = path.read_text(encoding="utf-8")
        for prefix in prefixes:
            assert _by_facts(source, prefix, names) == (_legacy_imports(source, prefix),
                                                        _legacy_calls(source, names)), path
        checked += 1
    assert checked > 400


def test_a_record_round_trips_through_its_json_and_junk_is_refused():
    facts = sf.extract(SAMPLE)
    assert sf._decode(sf._encode(facts)) == facts
    assert sf._decode(sf._encode(None)) is None
    for junk in ("", "[]", '{"i": [[1, "weird", "m"]], "c": []}', '{"i": []}', '{"i": [[1, 2]], "c": []}'):
        with pytest.raises((ValueError, KeyError, TypeError)):
            sf._decode(junk)


# -- counted work -----------------------------------------------------------------------------------------
def test_a_second_reading_of_unchanged_settled_files_reads_and_parses_nothing(tmp_path):
    files = [_write(tmp_path / f"m{i}.py", f"import mod{i}\n") for i in range(5)]
    first = sf.facts_for(files)
    assert (sf.counts["read"], sf.counts["parse"]) == (5, 5)
    again = sf.facts_for(files)
    assert again == first and all(again[p].imports == ((1, "import", f"mod{i}"),) for i, p in enumerate(files))
    assert (sf.counts["read"], sf.counts["parse"], sf.counts["stat_hit"], sf.counts["memory_hit"]) == (5, 5, 5, 5)


def test_two_files_with_the_same_content_are_parsed_once(tmp_path):
    files = [_write(tmp_path / f"copy{i}.py", "import same\n") for i in range(4)]
    got = sf.facts_for(files)
    assert sf.counts["parse"] == 1 and len({id(f) for f in got.values()}) == 1


def test_a_fresh_process_takes_facts_from_the_disk_tier_and_parses_nothing(tmp_path):
    files = [_write(tmp_path / f"m{i}.py", f"x.call{i}()\n") for i in range(6)]
    first = sf.facts_for(files)
    _new_process()
    assert sf.facts_for(files) == first
    assert (sf.counts["parse"], sf.counts["disk_hit"], sf.counts["read"]) == (0, 6, 6)


def test_a_file_that_does_not_parse_is_remembered_as_such_across_processes(tmp_path):
    bad = _write(tmp_path / "bad.py", "def broken(:\n")
    assert sf.facts_for([bad]) == {bad: None}
    _new_process()
    assert sf.facts_for([bad]) == {bad: None} and sf.counts["parse"] == 0 and sf.counts["disk_hit"] == 1


def test_unreadable_and_undecodable_files_have_no_facts(tmp_path):
    missing = tmp_path / "missing.py"
    latin = tmp_path / "latin.py"
    latin.write_bytes(b"x = '\xe9'\n")
    folder = tmp_path / "folder.py"
    folder.mkdir()
    assert sf.facts_for([missing, latin, folder]) == {missing: None, latin: None, folder: None}


# -- an old record is never served ------------------------------------------------------------------------
def _same_size_edit(path: Path, text: str) -> None:
    """Rewrite *path* with text of the same size, leaving its stat (mtime, size) exactly as it was."""
    before = path.stat()
    assert len(text.encode()) == before.st_size
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_mtime_ns, after.st_size, after.st_ino) == (before.st_mtime_ns, before.st_size, before.st_ino)


def test_a_same_size_edit_inside_one_timestamp_tick_is_seen(tmp_path):
    """The mutant trap: ``==`` to ``!=`` keeps the size, and the tick can keep the mtime."""
    path = _write(tmp_path / "m.py", "if a == b: x.one()\n", aged=False)
    assert sf.facts_for([path])[path].attr_calls == ((1, "one"),)
    _same_size_edit(path, "if a != b: x.two()\n")
    assert sf.facts_for([path])[path].attr_calls == ((1, "two"),)
    assert sf.counts["stat_hit"] == 0 and sf.counts["read"] == 2


def test_a_record_made_while_the_file_was_young_is_not_trusted_once_it_is_old(tmp_path, monkeypatch):
    """The racy case: recorded young, edited in the same tick, then looked at after the window."""
    path = _write(tmp_path / "m.py", "x.one()\n", aged=False)
    assert sf.facts_for([path])[path].attr_calls == ((1, "one"),)
    _same_size_edit(path, "x.two()\n")
    real = sf.time.time_ns
    monkeypatch.setattr(sf.time, "time_ns", lambda: real() + 10 * WINDOW_NS)
    assert sf.facts_for([path])[path].attr_calls == ((1, "two"),)
    assert sf.counts["stat_hit"] == 0
    assert sf.facts_for([path])[path].attr_calls == ((1, "two"),) and sf.counts["stat_hit"] == 1   # now settled


@pytest.mark.parametrize("age_ns, trusted", [(WINDOW_NS + 1_000_000_000, True), (WINDOW_NS - 1_000_000_000, False)])
def test_a_stat_is_trusted_only_past_the_policys_window(tmp_path, age_ns, trusted):
    path = _write(tmp_path / "m.py", "x.one()\n", aged=False)
    old = path.stat().st_mtime_ns - age_ns
    os.utime(path, ns=(old, old))
    sf.facts_for([path])
    sf.facts_for([path])
    assert sf.counts["stat_hit"] == int(trusted) and sf.counts["read"] == 2 - int(trusted)


def test_the_window_comes_from_the_bounds_read_at_each_call(tmp_path, cache):
    path = _write(tmp_path / "m.py", "x.one()\n", aged=False)
    cache["b"] = _bounds(stat_trust_window_ns=0)
    sf.facts_for([path])
    sf.facts_for([path])
    assert sf.counts["stat_hit"] == 1


def test_a_changed_file_is_read_again_and_its_new_facts_served(tmp_path):
    path = _write(tmp_path / "m.py", "x.one()\n")
    sf.facts_for([path])
    _write(path, "x.one()\nx.two()\n")
    assert sf.facts_for([path])[path].attr_calls == ((1, "one"), (2, "two"))


def test_a_file_replaced_by_another_of_the_same_size_and_mtime_is_seen(tmp_path):
    """A rename over the path changes the inode: the stat no longer matches."""
    path = _write(tmp_path / "m.py", "x.one()\n")
    sf.facts_for([path])
    other = tmp_path / "n.py"
    other.write_text("x.two()\n", encoding="utf-8")
    kept = path.stat()
    os.utime(other, ns=(kept.st_atime_ns, kept.st_mtime_ns))
    os.replace(other, path)
    assert sf.facts_for([path])[path].attr_calls == ((1, "two"),)


def test_a_changed_analyzer_never_reads_the_old_records(tmp_path, monkeypatch):
    path = _write(tmp_path / "m.py", "x.one()\n")
    sf.facts_for([path])
    _new_process()
    monkeypatch.setattr(sf, "_analyzer", "another-analyzer")
    sf.facts_for([path])
    assert sf.counts["disk_hit"] == 0 and sf.counts["parse"] == 1


def test_the_analyzer_names_this_modules_source_and_the_interpreter(monkeypatch, tmp_path):
    first = sf.analyzer()
    assert first == sf.analyzer() and first.endswith(f"-py{os.sys.version_info[0]}.{os.sys.version_info[1]}")
    assert first.startswith(sf.digest(Path(sf.__file__).read_bytes())[:16])
    changed = tmp_path / "source_facts.py"
    changed.write_bytes(Path(sf.__file__).read_bytes() + b"\n# changed\n")
    monkeypatch.setattr(sf, "__file__", str(changed))
    monkeypatch.setattr(sf, "_analyzer", None)
    assert sf.analyzer() != first


# -- the disk tier fails safe -----------------------------------------------------------------------------
def _db(tmp_path) -> Path:
    return tmp_path / "facts-cache" / sf.DB_NAME


def test_the_cache_file_is_private_and_holds_json_never_pickle(tmp_path):
    path = _write(tmp_path / "m.py", SAMPLE)
    sf.facts_for([path])
    db = _db(tmp_path)
    if os.name != "nt":
        assert stat.S_IMODE(db.stat().st_mode) == 0o600 and stat.S_IMODE(db.parent.stat().st_mode) == 0o700
    rows = sqlite3.connect(str(db)).execute("SELECT digest, analyzer, body FROM facts").fetchall()
    assert [(d, a) for d, a, _ in rows] == [(sf.digest(path.read_bytes()), sf.analyzer())]
    assert set(json.loads(rows[0][2])) == {"i", "c"}


@pytest.mark.parametrize("damage", ["garbage", "folder", "no_folder"])
def test_an_unusable_cache_costs_time_never_an_answer_and_is_said_once(tmp_path, caplog, monkeypatch, damage):
    path = _write(tmp_path / "m.py", "x.one()\n")
    db = _db(tmp_path)
    db.parent.mkdir(parents=True)
    if damage == "garbage":
        db.write_bytes(b"this is not a database" * 100)
    elif damage == "folder":
        db.mkdir()
    else:                                    # the cache folder cannot be made: its parent is a file
        (tmp_path / "a-file").write_text("not a folder")
        monkeypatch.setenv(sf.CACHE_DIR_ENV, str(tmp_path / "a-file" / "cache"))
    with caplog.at_level("WARNING"):
        for _ in range(3):
            assert sf.facts_for([path])[path].attr_calls == ((1, "one"),)
            sf._memory.clear()
    assert sf.counts["disk_fault"] == 1 and sf.counts["parse"] == 3
    assert len([r for r in caplog.records if "cross-process cache is unusable" in r.getMessage()]) == 1


def test_a_row_that_is_not_a_record_is_computed_again_and_rewritten(tmp_path):
    path = _write(tmp_path / "m.py", "x.one()\n")
    sf.facts_for([path])
    conn = sqlite3.connect(str(_db(tmp_path)))
    conn.execute("UPDATE facts SET body = ?", ['{"i": "poisoned"}'])
    conn.commit()
    conn.close()
    _new_process()
    assert sf.facts_for([path])[path].attr_calls == ((1, "one"),)
    assert sf.counts["disk_hit"] == 0 and sf.counts["parse"] == 1 and sf.counts["disk_fault"] == 0
    _new_process()
    sf.facts_for([path])
    assert sf.counts["disk_hit"] == 1


def test_the_disk_tier_can_be_switched_off(tmp_path, cache):
    cache["b"] = _bounds(disk_enabled=False)
    path = _write(tmp_path / "m.py", "x.one()\n")
    sf.facts_for([path])
    assert not _db(tmp_path).exists()


def test_the_disk_tier_keeps_only_the_newest_rows(tmp_path, cache, monkeypatch):
    cache["b"] = _bounds(disk_max_rows=3)
    tick = iter(range(1, 100))
    monkeypatch.setattr(sf.time, "time_ns", lambda: next(tick) * 10**15)
    for i in range(6):
        sf.facts_for([_write(tmp_path / f"m{i}.py", f"x.call{i}()\n")])
    bodies = [b for (b,) in sqlite3.connect(str(_db(tmp_path))).execute("SELECT body FROM facts ORDER BY kept_ns")]
    assert [json.loads(b)["c"][0][1] for b in bodies] == ["call3", "call4", "call5"]


def test_many_files_are_asked_of_the_disk_in_bounded_queries(tmp_path, monkeypatch):
    monkeypatch.setattr(sf, "_QUERY_CHUNK", 4)
    files = [_write(tmp_path / f"m{i}.py", f"x.call{i}()\n") for i in range(11)]
    first = sf.facts_for(files)
    _new_process()
    assert sf.facts_for(files) == first and sf.counts["disk_hit"] == 11


# -- the memory tier is bounded ---------------------------------------------------------------------------
def test_memory_holds_no_more_than_the_bound_and_every_answer_is_still_right(tmp_path, cache):
    cache["b"] = _bounds(memory_max_files=3, disk_enabled=False)
    files = [_write(tmp_path / f"m{i}.py", f"x.call{i}()\n") for i in range(9)]
    for _ in range(2):
        got = sf.facts_for(files)
        assert [got[p].attr_calls for p in files] == [((1, f"call{i}"),) for i in range(9)]
        assert len(sf._memory) == 3


def test_the_least_recently_used_record_is_the_one_dropped(tmp_path, cache):
    cache["b"] = _bounds(memory_max_files=2, disk_enabled=False)
    a, b, c = (_write(tmp_path / f"{n}.py", f"x.{n}()\n") for n in "abc")
    sf.facts_for([a])
    sf.facts_for([b])
    sf.facts_for([a])                       # a is now the most recently used
    sf.facts_for([c])
    assert set(sf._memory) == {sf.digest(a.read_bytes()), sf.digest(c.read_bytes())}


# -- policy -----------------------------------------------------------------------------------------------
def test_the_shipped_policy_section_holds():
    from backend.core import policy_file
    got = sf._parse_bounds(policy_file.section(sf.SECTION))
    assert isinstance(got, sf.Bounds) and got.stat_trust_window_ns >= 1_000_000_000 and got.disk_enabled


GOOD = {"enabled": True, "stat_trust_window_ns": 5, "memory_max_files": 2, "ast_max_files": 3,
        "disk": {"enabled": False, "busy_timeout_ms": 0, "max_rows": 1}}


def test_bounds_are_exactly_what_the_section_says():
    assert sf._parse_bounds(GOOD) == sf.Bounds(5, 2, 3, False, 0, 1)
    assert sf._parse_bounds({**GOOD, "enabled": False}) is None


@pytest.mark.parametrize("bad", [
    {}, {**GOOD, "enabled": "yes"}, {**GOOD, "stat_trust_window_ns": -1}, {**GOOD, "stat_trust_window_ns": 1.5},
    {**GOOD, "stat_trust_window_ns": True}, {**GOOD, "memory_max_files": 0}, {**GOOD, "ast_max_files": 0},
    {**GOOD, "disk": None}, {**GOOD, "disk": {**GOOD["disk"], "enabled": 1}},
    {**GOOD, "disk": {**GOOD["disk"], "busy_timeout_ms": -1}}, {**GOOD, "disk": {**GOOD["disk"], "max_rows": 0}},
    {k: v for k, v in GOOD.items() if k != "ast_max_files"},
])
def test_a_section_that_does_not_hold_is_refused(bad):
    with pytest.raises(ValueError):
        sf._parse_bounds(bad)


@pytest.mark.parametrize("section", [{}, {**GOOD, "memory_max_files": 0}, {**GOOD, "enabled": False}])
def test_without_bounds_nothing_is_kept_and_every_answer_is_right(tmp_path, monkeypatch, caplog, section):
    monkeypatch.undo()
    monkeypatch.setenv(sf.CACHE_DIR_ENV, str(tmp_path / "facts-cache"))
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: dict(section))
    sf.reset_for_tests()
    path = _write(tmp_path / "m.py", "x.one()\n")
    with caplog.at_level("WARNING"):
        for _ in range(3):
            assert sf.facts_for([path])[path].attr_calls == ((1, "one"),)
            assert sf.parsed(path)[1] == "x.one()\n"
    assert sf.counts["parse"] == 6 and not sf._memory and not sf._trees and not _db(tmp_path).exists()
    said = [r for r in caplog.records if "does not hold" in r.getMessage()]
    assert len(said) == (0 if section.get("enabled") is False else 1)


# -- parsed trees -----------------------------------------------------------------------------------------
def test_a_target_file_is_parsed_once_per_content(tmp_path):
    path = _write(tmp_path / "m.py", "x = 1\n")
    tree, source = sf.parsed(path)
    assert isinstance(tree, ast.Module) and source == "x = 1\n"
    assert sf.parsed(path)[0] is tree and sf.counts["parse"] == 1
    _write(path, "x = 22\n")
    again, source = sf.parsed(path)
    assert again is not tree and source == "x = 22\n" and sf.counts["parse"] == 2


def test_a_same_size_edit_of_a_target_file_is_parsed_again(tmp_path):
    path = _write(tmp_path / "m.py", "ok = a == b\n", aged=False)
    first = sf.parsed(path)
    _same_size_edit(path, "ok = a != b\n")
    again = sf.parsed(path)
    assert again[0] is not first[0] and again[1] == "ok = a != b\n"


def test_parsed_source_is_what_read_text_gives(tmp_path):
    path = tmp_path / "m.py"
    path.write_bytes(b"a = 1\r\nb = '\xff'\rc = 3\n")
    _aged(path)
    assert sf.parsed(path)[1] == path.read_text(encoding="utf-8", errors="replace")


def test_parsed_raises_what_reading_and_parsing_raise(tmp_path):
    with pytest.raises(OSError):
        sf.parsed(tmp_path / "missing.py")
    with pytest.raises(SyntaxError):
        sf.parsed(_write(tmp_path / "bad.py", "def broken(:\n"))


def test_no_more_trees_are_kept_than_the_bound(tmp_path, cache):
    cache["b"] = _bounds(ast_max_files=2)
    files = [_write(tmp_path / f"m{i}.py", f"x = {i}\n") for i in range(5)]
    for path in files:
        sf.parsed(path)
    assert len(sf._trees) == 2
    sf.parsed(files[0])
    assert sf.counts["parse"] == 6           # dropped, so parsed again: bounded, never wrong


# -- off the loop -----------------------------------------------------------------------------------------
def test_the_async_reading_runs_off_the_event_loop(tmp_path, monkeypatch):
    path = _write(tmp_path / "m.py", "x.one()\n")
    ran_on: List[Optional[int]] = []
    real = sf.facts_for
    monkeypatch.setattr(sf, "facts_for", lambda paths: (ran_on.append(threading.get_ident()), real(paths))[1])

    async def go():
        return threading.get_ident(), await sf.facts_for_async(iter([path]))
    loop_thread, got = asyncio.run(go())
    assert got[path].attr_calls == ((1, "one"),) and ran_on and ran_on[0] != loop_thread


# -- the checks that read the facts -----------------------------------------------------------------------
def _tree(root: Path) -> Path:
    _write(root / "clean.py", "import os\n")
    _write(root / "top.py", "from backend.core.coding_council import x\nimport backend.core.coding_council.y\n")
    _write(root / "pkg/lazy.py", "def f():\n    import backend.core.coding_council\n")
    _write(root / "pkg/lookalike.py", "import backend.core.coding_council_other\n")
    _write(root / "pkg/broken.py", "def broken(:\n")
    (root / "pkg/latin.py").write_bytes(b"import backend.core.coding_council  # \xe9\n")
    _write(root / "__pycache__/cached.py", "import backend.core.coding_council\n")
    return root


def _legacy_scan(root: Path, prefix: str) -> Tuple[str, ...]:
    out = []
    for path in root.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        out.extend(f"{path.relative_to(root).as_posix()}:{line} forbidden import of {module!r}"
                   for line, module in _legacy_imports(source, prefix))
    return tuple(out)


def test_the_boundary_scan_matches_the_legacy_scan_sync_and_async(tmp_path):
    root = _tree(tmp_path / "gov")
    prefix = "backend.core.coding_council"
    want = _legacy_scan(root, prefix)
    assert len(want) == 3
    assert ckb.scan_governance_tree(governance_root_override=root) == want
    got = asyncio.run(ckb.scan_governance_tree_async(governance_root_override=root))
    assert sorted(got) == sorted(want)
    assert ckb._scan_one_file(root / "top.py") == _legacy_imports((root / "top.py").read_text(), prefix)
    assert ckb._scan_one_file_from_source("import backend.core.coding_council\n", prefix) == (
        (1, "backend.core.coding_council"),)


def test_a_second_boundary_scan_parses_nothing(tmp_path):
    root = _tree(tmp_path / "gov")
    first = ckb.scan_governance_tree(governance_root_override=root)
    parses = sf.counts["parse"]
    assert parses == 5                       # every file but the undecodable one and the cached one
    assert ckb.scan_governance_tree(governance_root_override=root) == first and sf.counts["parse"] == parses
    asyncio.run(ckb.scan_governance_tree_async(governance_root_override=root))
    assert sf.counts["parse"] == parses


def test_the_boundary_scan_sees_an_import_added_by_a_same_size_edit(tmp_path):
    root = tmp_path / "gov"
    path = _write(root / "m.py", "import backend.core.coding_councim\n", aged=False)
    assert ckb.scan_governance_tree(governance_root_override=root) == ()
    _same_size_edit(path, "import backend.core.coding_council\n")
    assert len(ckb.scan_governance_tree(governance_root_override=root)) == 1


def _topology_validator():
    from backend.core.ouroboros.governance import provider_topology
    (pin,) = [p for p in provider_topology.register_shipped_invariants()
              if p.invariant_name == "phase10_v1_topology_methods_routed_through_helper"]
    return provider_topology, pin.validate


def test_the_topology_check_reports_exactly_what_the_legacy_walk_reports(tmp_path, monkeypatch):
    module, validate = _topology_validator()
    root = tmp_path / "gov"
    _write(root / "provider_topology.py", "self.model_for_route()\n")                 # the module itself: exempt
    _write(root / "caller.py", "t.model_for_route('x')\n\nt.dw_allowed_for_route()\nmodel_for_route()\n")
    _write(root / "sub/deep.py", "def f():\n    return a.b.block_mode_for_route()\n")
    _write(root / "tests/t.py", "t.model_for_route()\n")                              # a tests folder: exempt
    _write(root / "broken.py", "t.model_for_route(\n")
    monkeypatch.setattr(module, "__file__", str(root / "provider_topology.py"))
    got = validate(ast.parse(""), "")
    want = []
    for path in root.rglob("*.py"):
        if path.name == "provider_topology.py" or "tests" in path.parts:
            continue
        want.extend(f"{path.relative_to(root).as_posix()}:{line} forbidden v1 method call .{attr}() — use "
                    "is_dw_blocked_for_route() or model_for_route_unified() instead "
                    "(Phase 10 Slice 5a deletion-side)"
                    for line, attr in _legacy_calls(_readable(path), (
                        "dw_allowed_for_route", "block_mode_for_route", "model_for_route")))
    assert got == tuple(want) and len(got) == 3


def _readable(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_live_tree_is_read_once_for_both_checks_and_not_again(cache):
    """Counted work on the real tree: each file's content parsed at most once, then nothing."""
    files = [p for p in GOVERNANCE.rglob("*.py") if "__pycache__" not in p.parts]
    cache["b"] = _bounds(memory_max_files=len(files) * 2, disk_max_rows=len(files) * 2)
    _module, validate = _topology_validator()
    boundary = ckb.scan_governance_tree()
    topology = validate(ast.parse(""), "")
    parses = sf.counts["parse"]
    assert 0 < parses <= len(files)
    assert ckb.scan_governance_tree() == boundary and validate(ast.parse(""), "") == topology
    assert sf.counts["parse"] == parses
    _new_process()
    assert ckb.scan_governance_tree() == boundary and validate(ast.parse(""), "") == topology
    assert sf.counts["parse"] == 0 and sf.counts["disk_hit"] == parses


@pytest.mark.parametrize("module", ["meta/cross_kingdom_boundary.py", "provider_topology.py"])
def test_neither_check_parses_or_walks_source_itself(module):
    """One extractor: a check that parsed or walked for itself would be the duplicate work back."""
    tree = ast.parse((GOVERNANCE / module).read_text(encoding="utf-8"))
    own = [f"{n.func.value.id}.{n.func.attr}:{n.lineno}" for n in ast.walk(tree)
           if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
           and isinstance(n.func.value, ast.Name) and n.func.value.id == "ast" and n.func.attr in ("parse", "walk")]
    allowed = 0 if module.startswith("meta/") else None
    if allowed == 0:
        assert own == []
    else:                                    # provider_topology has other, single-file validators
        source = (GOVERNANCE / module).read_text(encoding="utf-8")
        start = source.index("def _validate_v1_methods_routed_through_helper")
        body = source[start:source.index("return tuple(violations)", start)]
        start = source.index("def _governance_callers")
        body += source[start:source.index("def register_shipped_invariants", start)]
        assert "ast.parse(" not in body and "ast.walk(" not in body and "source_facts.facts_for(" in body


def test_the_invariant_runner_takes_its_trees_from_the_one_parser():
    from backend.core.ouroboros.governance.meta import shipped_code_invariants as sci
    target = "backend/core/ouroboros/governance/meta/source_facts.py"
    first = sci._parse_target_file_once(target)
    again = sci._parse_target_file_once(target)
    assert first is not None and again[0] is first[0] and sf.counts["parse"] == 1
    assert first[1] == (REPO / target).read_text(encoding="utf-8", errors="replace")
    assert sci._parse_target_file_once("backend/no/such/file.py") is None


# -- added for the mutants the first run left alive -------------------------------------------------------
def test_a_window_of_zero_is_a_valid_policy():
    """Zero means "trust any stat that is unchanged": allowed, not refused."""
    assert sf._parse_bounds({**GOOD, "stat_trust_window_ns": 0}).stat_trust_window_ns == 0


def test_an_edit_that_changes_only_the_size_is_seen(tmp_path):
    """Same inode, same mtime, different size: the size alone must make it read again."""
    path = _write(tmp_path / "m.py", "x.one()\n")
    sf.facts_for([path])
    kept = path.stat()
    with open(path, "w", encoding="utf-8") as fh:      # in place: the inode stays
        fh.write("x.one()\nx.two()\n")
    os.utime(path, ns=(kept.st_atime_ns, kept.st_mtime_ns))
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (kept.st_ino, kept.st_mtime_ns) and after.st_size != kept.st_size
    assert sf.facts_for([path])[path].attr_calls == ((1, "one"), (2, "two"))


def test_a_fact_cache_that_fails_costs_the_boundary_scan_nothing(tmp_path, monkeypatch):
    root = _tree(tmp_path / "gov")

    def broken(paths):
        raise RuntimeError("the fact cache is broken")
    monkeypatch.setattr(sf, "facts_for", broken)
    assert ckb.scan_governance_tree(governance_root_override=root) == ()
    assert ckb._scan_one_file(root / "top.py") == ()
    assert asyncio.run(ckb.scan_governance_tree_async(governance_root_override=root)) == ()


def test_a_root_inside_a_pycache_folder_is_skipped_alike_sync_and_async(tmp_path):
    """Both scans read ``__pycache__`` in a path's parts, the root's own ancestors included."""
    root = _tree(tmp_path / "__pycache__" / "gov")
    assert ckb.scan_governance_tree(governance_root_override=root) == ()
    assert asyncio.run(ckb.scan_governance_tree_async(governance_root_override=root)) == ()
