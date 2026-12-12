"""The Oracle's Rust digests must match Python's, and must never be assumed."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import sys
import types
from pathlib import Path

import pytest

from backend.core.ouroboros import native_scan
from backend.core.ouroboros import oracle as O


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv("JARVIS_ORACLE_NATIVE_SCAN_ENABLED", raising=False)
    native_scan.reset_for_tests()
    yield
    native_scan.reset_for_tests()


def _python_digest(path: Path) -> str:
    return hashlib.md5(path.read_text(encoding="utf-8").encode()).hexdigest()


def _fake_module(monkeypatch, **attrs) -> None:
    mod = types.ModuleType("jarvis_rust_core")
    for name, value in attrs.items():
        setattr(mod, name, value)
    monkeypatch.setitem(sys.modules, "jarvis_rust_core", mod)


def _honest(paths):
    out = []
    for p in paths:
        try:
            out.append(_python_digest(Path(p)))
        except Exception:  # noqa: BLE001
            out.append(None)
    return out


def test_an_importable_stub_is_refused(monkeypatch, caplog):
    _fake_module(monkeypatch)
    with caplog.at_level(logging.INFO):
        assert native_scan.get_hash_files() is None
    assert "no hash_source_files" in caplog.text
    assert "via Python" in caplog.text


def test_wrong_digests_are_refused(monkeypatch):
    _fake_module(monkeypatch, hash_source_files=lambda paths: ["0" * 32] * len(paths))
    assert native_scan.get_hash_files() is None


def test_raw_byte_digests_are_refused(monkeypatch):
    """md5 of the raw bytes would re-index every CRLF file on every sweep."""
    def raw(paths):
        out = []
        for p in paths:
            try:
                out.append(hashlib.md5(Path(p).read_bytes()).hexdigest())
            except OSError:
                out.append(None)
        return out
    _fake_module(monkeypatch, hash_source_files=raw)
    assert native_scan.get_hash_files() is None


def test_a_raising_hasher_is_refused(monkeypatch):
    def boom(_paths):
        raise RuntimeError("no")
    _fake_module(monkeypatch, hash_source_files=boom)
    assert native_scan.get_hash_files() is None


def test_the_switch_forces_python(monkeypatch, caplog):
    _fake_module(monkeypatch, hash_source_files=_honest)
    monkeypatch.setenv("JARVIS_ORACLE_NATIVE_SCAN_ENABLED", "0")
    with caplog.at_level(logging.INFO):
        assert native_scan.get_hash_files() is None
    assert "disabled" in caplog.text


def _oracle(repo: Path, files, indexed):
    """A real sweep over real files, with only the indexing recorded."""
    oracle = O.TheOracle.__new__(O.TheOracle)
    oracle._file_hashes = {}
    oracle._shutting_down = False
    # The throttle reads these on any sweep longer than one of its batches.
    oracle._memory_gate_ref = None
    oracle._mem_armor_contractions = 0
    oracle._mem_armor_yields = 0

    async def _find(_root):
        return files

    async def _index(_repo_name, _repo_path, path):
        indexed.append(path)

    oracle._find_python_files = _find
    oracle._index_file = _index
    return oracle


def _write_tree(repo: Path):
    files = []
    for i, body in enumerate((b"a = 1\n", b"b = 2\r\nc = 3\r\n", "é = 1\n".encode())):
        path = repo / f"m{i}.py"
        path.write_bytes(body)
        files.append(path)
    return files


def _sweep(oracle, repo):
    return asyncio.run(oracle._scan_for_changes("r", repo))


def test_sweep_uses_rust_and_skips_unchanged(monkeypatch, tmp_path):
    _fake_module(monkeypatch, hash_source_files=_honest)
    files = _write_tree(tmp_path)
    indexed = []
    oracle = _oracle(tmp_path, files, indexed)
    oracle._file_hashes = {f"r:{p.name}": _python_digest(p) for p in files}
    oracle._file_hashes["r:m1.py"] = "stale"

    assert _sweep(oracle, tmp_path) == [files[1]]
    assert indexed == [files[1]]
    assert native_scan.files_hashed() == len(files)


def test_python_and_rust_sweeps_agree(monkeypatch, tmp_path):
    files = _write_tree(tmp_path)
    _fake_module(monkeypatch, hash_source_files=_honest)
    with_rust = _sweep(_oracle(tmp_path, files, []), tmp_path)
    native_scan.reset_for_tests()
    monkeypatch.setenv("JARVIS_ORACLE_NATIVE_SCAN_ENABLED", "0")
    with_python = _sweep(_oracle(tmp_path, files, []), tmp_path)
    assert with_rust == with_python == files
    assert native_scan.files_hashed() == 0


def test_an_unreadable_file_still_warns_and_the_sweep_continues(monkeypatch, tmp_path, caplog):
    _fake_module(monkeypatch, hash_source_files=_honest)
    files = _write_tree(tmp_path)
    (tmp_path / "m0.py").write_bytes(b"\xff\xfe")
    indexed = []
    with caplog.at_level(logging.WARNING):
        changed = _sweep(_oracle(tmp_path, files, indexed), tmp_path)
    assert changed == files[1:]
    assert "Error scanning" in caplog.text


def test_a_failing_chunk_falls_back_to_python(monkeypatch, tmp_path, caplog):
    calls = {"n": 0}

    def flaky(paths):
        calls["n"] += 1
        if calls["n"] > 1:  # the self-test passes, then the sweep's call fails
            raise RuntimeError("worker died")
        return _honest(paths)

    _fake_module(monkeypatch, hash_source_files=flaky)
    files = _write_tree(tmp_path)
    with caplog.at_level(logging.WARNING):
        changed = _sweep(_oracle(tmp_path, files, []), tmp_path)
    assert changed == files
    assert "using Python" in caplog.text
    assert calls["n"] == 2


def test_more_files_than_one_chunk(monkeypatch, tmp_path):
    _fake_module(monkeypatch, hash_source_files=_honest)
    files = []
    for i in range(native_scan._CHUNK_FILES + 5):
        path = tmp_path / f"f{i}.py"
        path.write_text(str(i), encoding="utf-8")
        files.append(path)
    assert _sweep(_oracle(tmp_path, files, []), tmp_path) == files
    assert native_scan.files_hashed() == len(files)


def test_the_real_module_matches_python(tmp_path):
    real = pytest.importorskip("jarvis_rust_core")
    bodies = [b"", b"a\n", b"a\r\nb\rc\r\n", "é\n".encode(), b"\xef\xbb\xbfa", b"\x00\x0c\x85".replace(b"\x85", b"")]
    paths = []
    for i, body in enumerate(bodies):
        path = tmp_path / f"{i}.py"
        path.write_bytes(body)
        paths.append(path)
    assert real.hash_source_files([str(p) for p in paths]) == [_python_digest(p) for p in paths]
    native_scan.reset_for_tests()
    assert native_scan.get_hash_files() is real.hash_source_files


def test_the_memory_gate_never_spawns_a_process():
    """The sweep probes between batches, so a fork here multiplies by the sweep."""
    import ast
    from backend.core.ouroboros.governance import memory_pressure_gate as MPG

    tree = ast.parse(Path(MPG.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not {m for m in imported if "subprocess" in m}


def test_the_fallback_warns_that_guards_are_off(monkeypatch, caplog):
    from backend.core.ouroboros.governance import memory_pressure_gate as MPG

    monkeypatch.setattr(MPG, "_fallback_warned", False)
    with caplog.at_level(logging.WARNING):
        assert MPG._probe_fallback().free_pct == 100.0
        MPG._probe_fallback()
    assert caplog.text.count("no memory reading available") == 1
