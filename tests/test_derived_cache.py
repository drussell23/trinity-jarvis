"""What a session derives from unchanged files is kept between sessions, and
is never served for inputs it was not derived from (tests/derived_cache.py,
hermetic_state.scanned_state_defaults, network_guard.provider_hosts)."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from pathlib import Path

import pytest

from tests import derived_cache as dc
from tests import hermetic_state as hs
from tests import network_guard as ng

posix = pytest.mark.skipif(not hasattr(os, "getuid"), reason="ownership and modes are POSIX")


@pytest.fixture
def kept(tmp_path, monkeypatch):
    path = tmp_path / "kept"
    monkeypatch.setenv(dc.ENV, str(path))
    return path


# -- the cache itself -----------------------------------------------------------------------------

def test_a_value_is_served_under_its_own_key_only(kept):
    assert dc.store("n", ["k", 1, (3, 11)], {"a": [1, 2]})
    assert dc.load("n", ["k", 1, (3, 11)]) == {"a": [1, 2]}
    assert dc.load("n", ["k", 1, [3, 11]]) == {"a": [1, 2]}          # a key is compared as it is written
    assert dc.load("n", ["k", 2, (3, 11)]) is None
    assert dc.load("other", ["k", 1, (3, 11)]) is None


def test_nothing_kept_is_nothing_served(kept):
    assert dc.load("n", ["k"]) is None


@pytest.mark.parametrize("text", ["", "{not json", "[1, 2]", '"text"', '{"value": 1}'])
def test_a_file_that_is_not_a_kept_value_is_no_file(kept, text):
    kept.mkdir()
    (kept / "n.json").write_text(text)
    assert dc.load("n", ["k"]) is None


def test_off_keeps_and_serves_nothing(kept, monkeypatch):
    assert dc.store("n", ["k"], 1)
    monkeypatch.setenv(dc.ENV, "OFF")
    assert dc.folder() is None and dc.load("n", ["k"]) is None and dc.store("n", ["k"], 2) is False
    monkeypatch.setenv(dc.ENV, str(kept))
    assert dc.load("n", ["k"]) == 1


@posix
def test_the_folder_and_its_files_are_this_users_alone(kept):
    assert dc.store("n", ["k"], 1)
    assert stat.S_IMODE(kept.stat().st_mode) == 0o700
    assert stat.S_IMODE((kept / "n.json").stat().st_mode) == 0o600
    assert sorted(p.name for p in kept.iterdir()) == ["n.json"]            # no temporary file left


@posix
@pytest.mark.parametrize("mode", [0o777, 0o770, 0o702])
def test_a_folder_others_can_write_is_not_used(kept, mode):
    assert dc.store("n", ["k"], 1)
    kept.chmod(mode)
    try:
        assert dc.folder() is None and dc.load("n", ["k"]) is None and dc.store("n", ["k"], 2) is False
    finally:
        kept.chmod(0o700)
    assert dc.load("n", ["k"]) == 1


@posix
def test_a_folder_that_is_another_users_is_not_used(kept, monkeypatch):
    assert dc.store("n", ["k"], 1)
    mine = os.getuid()
    monkeypatch.setattr(dc.os, "getuid", lambda: mine + 1)
    assert dc.folder() is None and dc.load("n", ["k"]) is None


def test_a_link_or_a_file_in_the_folders_place_is_not_used(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    plain = tmp_path / "plain"
    plain.write_text("")
    for path in (link, plain):
        monkeypatch.setenv(dc.ENV, str(path))
        assert dc.folder() is None and dc.store("n", ["k"], 1) is False
    assert list(real.iterdir()) == []


def test_a_value_that_cannot_be_written_is_not_kept_and_leaves_nothing(kept):
    assert dc.store("n", ["k"], {1, 2}) is False
    assert dc.load("n", ["k"]) is None and list(kept.iterdir()) == []
    assert dc.store("n", ["k"], 1) and dc.store("n", ["k"], object()) is False
    assert dc.load("n", ["k"]) == 1                                         # the earlier value stands


def test_the_default_folder_is_temporary_and_outside_every_live_root(monkeypatch):
    monkeypatch.delenv(dc.ENV, raising=False)
    path = dc._default().resolve()
    assert Path(tempfile.gettempdir()).resolve() in path.parents
    repo = Path(__file__).resolve().parents[1]
    assert repo not in path.parents and (Path.home() / ".jarvis") not in path.parents


def test_a_stamp_changes_with_size_or_time_and_a_digest_with_content(tmp_path):
    f = tmp_path / "f.py"
    f.write_text("a")
    first, text = dc.stamp(f), dc.content(f)
    os.utime(f, ns=(first[1] + 1, first[1] + 1))
    assert dc.stamp(f) == [1, first[1] + 1] and dc.content(f) == text
    f.write_text("b")
    assert dc.content(f) != text
    assert dc.digest("a", ["b"]) == dc.digest("a", ["b"]) != dc.digest("a", ["c"])


# -- the state scan ------------------------------------------------------------------------------

def source(var: str, default: str) -> str:
    return f'import os\nP = os.environ.get("{var}", "{default}")\n'


def tree(root: Path, files: dict) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


def full_read(root: Path, rels, seed) -> dict:
    """The answer with nothing kept: every file read, in the scan's order."""
    found = dict(seed)
    for path in hs._scan_files(root, rels):
        for var, default in hs.state_pairs(path.read_text(encoding="utf-8", errors="ignore")):
            found.setdefault(var, default)
    return found


@pytest.fixture
def reads(monkeypatch):
    seen = []
    real = hs.state_pairs
    monkeypatch.setattr(hs, "state_pairs", lambda text: (seen.append(text), real(text))[1])
    return seen


FILES = {"pkg/a.py": source("JARVIS_A", ".jarvis/a"), "pkg/sub/b.py": source("JARVIS_B", ".jarvis/b.json"),
         "pkg/none.py": "x = 1\n", "one.py": source("JARVIS_ONE", ".jarvis/one")}
RELS = ("pkg", "one.py")
WANT = {"JARVIS_A": ".jarvis/a", "JARVIS_B": ".jarvis/b.json", "JARVIS_ONE": ".jarvis/one"}


def test_the_scan_finds_what_a_full_read_finds_and_then_reads_no_file(kept, tmp_path, reads):
    root = tree(tmp_path / "r", FILES)
    assert hs.scanned_state_defaults(root, RELS, {}) == WANT == full_read(root, RELS, {})
    assert len(reads) == 4 + 4                                 # the scan's four, the full read's four
    del reads[:]
    assert hs.scanned_state_defaults(root, RELS, {}) == WANT
    assert reads == []


def test_only_a_file_that_changed_is_read_again(kept, tmp_path, reads):
    root = tree(tmp_path / "r", FILES)
    hs.scanned_state_defaults(root, RELS, {})
    del reads[:]
    (root / "pkg/a.py").write_text(source("JARVIS_A2", ".jarvis/a-two"))
    got = hs.scanned_state_defaults(root, RELS, {})
    assert got == {"JARVIS_A2": ".jarvis/a-two", "JARVIS_B": ".jarvis/b.json", "JARVIS_ONE": ".jarvis/one"}
    assert reads == [source("JARVIS_A2", ".jarvis/a-two")]


def test_a_file_of_the_same_size_and_a_new_time_is_read_again(kept, tmp_path, reads):
    root = tree(tmp_path / "r", FILES)
    hs.scanned_state_defaults(root, RELS, {})
    f = root / "pkg/a.py"
    was = f.stat().st_mtime_ns
    f.write_text(source("JARVIS_Z", ".jarvis/z"))               # the same length as JARVIS_A / .jarvis/a
    os.utime(f, ns=(was + 1_000, was + 1_000))
    assert len(f.read_text()) == len(FILES["pkg/a.py"])
    assert "JARVIS_Z" in hs.scanned_state_defaults(root, RELS, {})


def test_a_removed_file_is_forgotten_and_a_new_one_is_found(kept, tmp_path, reads):
    root = tree(tmp_path / "r", FILES)
    hs.scanned_state_defaults(root, RELS, {})
    (root / "pkg/a.py").unlink()
    tree(root, {"pkg/new.py": source("JARVIS_NEW", ".jarvis/new")})
    del reads[:]
    got = hs.scanned_state_defaults(root, RELS, {})
    assert got == {"JARVIS_B": ".jarvis/b.json", "JARVIS_ONE": ".jarvis/one", "JARVIS_NEW": ".jarvis/new"}
    assert len(reads) == 1
    (only,) = kept.glob("state_scan-*.json")
    assert sorted(json.loads(only.read_text())["value"]) == ["one.py", "pkg/new.py", "pkg/none.py", "pkg/sub/b.py"]


def test_a_changed_reader_reads_every_file_again(kept, tmp_path, reads, monkeypatch):
    root = tree(tmp_path / "r", FILES)
    hs.scanned_state_defaults(root, RELS, {})
    del reads[:]
    monkeypatch.setattr(dc, "content", lambda path: "another reader")
    assert hs.scanned_state_defaults(root, RELS, {}) == WANT and len(reads) == 4


def test_one_checkout_is_never_served_anothers_files(kept, tmp_path):
    one = tree(tmp_path / "one", {"pkg/a.py": source("JARVIS_A", ".jarvis/a")})
    two = tree(tmp_path / "two", {"pkg/a.py": source("JARVIS_Q", ".jarvis/q")})
    stamp = (one / "pkg/a.py").stat().st_mtime_ns
    os.utime(two / "pkg/a.py", ns=(stamp, stamp))
    assert dc.stamp(one / "pkg/a.py") == dc.stamp(two / "pkg/a.py")
    assert hs.scanned_state_defaults(one, ("pkg",), {}) == {"JARVIS_A": ".jarvis/a"}
    assert hs.scanned_state_defaults(two, ("pkg",), {}) == {"JARVIS_Q": ".jarvis/q"}
    assert len(list(kept.glob("state_scan-*.json"))) == 2


@pytest.mark.parametrize("entry", [None, [], "text", [[1, 2]], [[1, 2], [["JARVIS_A"]]], [[1, 2], [["JARVIS_A", 5]]],
                                   [[1, 2], "pairs"], {"stamp": 1}])
def test_a_kept_entry_of_another_shape_is_read_again(kept, tmp_path, reads, entry):
    root = tree(tmp_path / "r", FILES)
    hs.scanned_state_defaults(root, RELS, {})
    (only,) = kept.glob("state_scan-*.json")
    doc = json.loads(only.read_text())
    stamp = doc["value"]["pkg/a.py"][0]
    doc["value"]["pkg/a.py"] = [stamp, entry[1]] if isinstance(entry, list) and len(entry) == 2 else entry
    only.write_text(json.dumps(doc))
    del reads[:]
    assert hs.scanned_state_defaults(root, RELS, {}) == WANT and reads == [FILES["pkg/a.py"]]


def test_kept_pairs_of_the_right_shape_are_believed_as_kept(kept, tmp_path, reads):
    root = tree(tmp_path / "r", FILES)
    hs.scanned_state_defaults(root, RELS, {})
    (only,) = kept.glob("state_scan-*.json")
    doc = json.loads(only.read_text())
    doc["value"]["pkg/a.py"][1] = [["JARVIS_PLANTED", ".jarvis/planted"]]
    only.write_text(json.dumps(doc))
    assert "JARVIS_PLANTED" in hs.scanned_state_defaults(root, RELS, {})     # which is why the folder is private


def test_a_files_pairs_are_its_literal_defaults_and_then_the_tied_ones():
    text = ('import os\nA = os.environ.get("JARVIS_HOME_ONE", "~/.jarvis/h")\n'
            'B = os.environ.get("JARVIS_TIED") or ".jarvis/tied"\n'
            'C = os.environ.get("JARVIS_BOTH", ".jarvis/both")\n')
    assert hs.declared_state_paths(text) == {"JARVIS_TIED": ".jarvis/tied", "JARVIS_BOTH": ".jarvis/both"}
    assert hs.state_pairs(text) == [("JARVIS_HOME_ONE", "~/.jarvis/h"), ("JARVIS_BOTH", ".jarvis/both"),
                                    ("JARVIS_TIED", ".jarvis/tied"), ("JARVIS_BOTH", ".jarvis/both")]


def test_what_is_kept_is_not_written_again_while_nothing_changes(kept, tmp_path, monkeypatch):
    root = tree(tmp_path / "r", FILES)
    stores = []
    real = dc.store
    monkeypatch.setattr(dc, "store", lambda *a: (stores.append(a[0]), real(*a))[1])
    hs.scanned_state_defaults(root, RELS, {})
    hs.scanned_state_defaults(root, RELS, {})
    assert len(stores) == 1
    (root / "pkg/a.py").write_text("x = 2\n")
    hs.scanned_state_defaults(root, RELS, {})
    assert len(stores) == 2


def test_another_python_reads_every_file_again(kept, tmp_path, reads, monkeypatch):
    root = tree(tmp_path / "r", FILES)
    hs.scanned_state_defaults(root, RELS, {})
    del reads[:]
    monkeypatch.setattr(hs.sys, "version_info", (3, 99, 0))
    assert hs.scanned_state_defaults(root, RELS, {}) == WANT and len(reads) == 4


def test_the_first_default_met_stands_and_the_seed_before_any(kept, tmp_path):
    root = tree(tmp_path / "r", {"a/x.py": source("JARVIS_V", ".jarvis/first"), "b/y.py": source("JARVIS_V", ".jarvis/second")})
    for _ in range(2):                                                        # read, then kept
        assert hs.scanned_state_defaults(root, ("a", "b"), {}) == {"JARVIS_V": ".jarvis/first"}
        assert hs.scanned_state_defaults(root, ("b", "a"), {}) == {"JARVIS_V": ".jarvis/second"}
        assert hs.scanned_state_defaults(root, ("a", "b"), {"JARVIS_V": ".jarvis/seed"}) == {"JARVIS_V": ".jarvis/seed"}


def test_the_seed_is_not_changed(kept, tmp_path):
    seed = {"JARVIS_S": ".jarvis/s"}
    got = hs.scanned_state_defaults(tree(tmp_path / "r", FILES), RELS, seed)
    assert seed == {"JARVIS_S": ".jarvis/s"} and got == {**WANT, **seed}


def test_a_sockets_path_is_left_out_read_or_kept(kept, tmp_path):
    text = 'import os\nS = os.environ.get("JARVIS_SOCK") or ".jarvis/run/d.sock"\nP = os.environ.get("JARVIS_P") or ".jarvis/p"\n'
    assert hs.declared_state_paths(text) == {"JARVIS_SOCK": ".jarvis/run/d.sock", "JARVIS_P": ".jarvis/p"}
    root = tree(tmp_path / "r", {"pkg/s.py": text})
    for _ in range(2):
        assert hs.scanned_state_defaults(root, ("pkg",), {}) == {"JARVIS_P": ".jarvis/p"}


def test_a_file_that_cannot_be_read_is_passed_over(kept, tmp_path):
    root = tree(tmp_path / "r", FILES)
    (root / "pkg/gone.py").symlink_to(root / "pkg/nowhere.py")
    for _ in range(2):
        assert hs.scanned_state_defaults(root, RELS, {}) == WANT


@pytest.mark.parametrize("where", ["off", "unwritable"])
def test_with_nowhere_to_keep_the_answer_is_still_the_full_read(tmp_path, monkeypatch, reads, where):
    blocked = tmp_path / "plain"
    blocked.write_text("")
    monkeypatch.setenv(dc.ENV, "off" if where == "off" else str(blocked))
    root = tree(tmp_path / "r", FILES)
    for _ in range(2):
        assert hs.scanned_state_defaults(root, RELS, {}) == WANT
    assert len(reads) == 8                                                    # nothing kept: read both times


def test_this_checkouts_scan_is_its_full_read(kept):
    from tests import conftest
    root = Path(conftest.__file__).resolve().parents[1]
    want = full_read(root, conftest._STATE_SCAN_ROOTS, conftest._STATE_VAR_SEED)
    assert hs.scanned_state_defaults(root, conftest._STATE_SCAN_ROOTS, conftest._STATE_VAR_SEED) == want     # read
    assert hs.scanned_state_defaults(root, conftest._STATE_SCAN_ROOTS, conftest._STATE_VAR_SEED) == want     # kept
    assert conftest._state_vars() == want and len(want) > len(conftest._STATE_VAR_SEED)


# -- the providers' hosts ------------------------------------------------------------------------

@pytest.fixture
def asked(kept, monkeypatch):
    """A guard that has not resolved its hosts, and a count of how often it asked the clients."""
    calls = []
    answer = {"hosts": frozenset({"paid.example", "other.example"})}
    monkeypatch.setattr(ng, "_hosts", None)
    monkeypatch.setattr(ng, "_read_hosts", lambda: (calls.append(1), answer["hosts"])[1])
    for name in ng._SETTINGS:
        monkeypatch.delenv(name, raising=False)

    def again():
        monkeypatch.setattr(ng, "_hosts", None)
        return ng.provider_hosts()
    return calls, answer, again


def test_the_hosts_are_asked_of_the_clients_once_and_kept(asked):
    calls, answer, again = asked
    assert again() == answer["hosts"] and calls == [1]
    assert ng.provider_hosts() == answer["hosts"] and calls == [1]            # this process
    assert again() == answer["hosts"] and calls == [1]                        # the next process


@pytest.mark.parametrize("name", ng._SETTINGS)
def test_a_changed_setting_asks_again(asked, monkeypatch, name):
    calls, answer, again = asked
    again()
    monkeypatch.setenv(name, "https://elsewhere.example/v1")
    answer["hosts"] = frozenset({"elsewhere.example"})
    assert again() == {"elsewhere.example"} and calls == [1, 1]
    assert again() == {"elsewhere.example"} and calls == [1, 1]               # kept under the new setting
    monkeypatch.delenv(name)
    answer["hosts"] = frozenset({"paid.example"})
    assert again() == {"paid.example"} and calls == [1, 1, 1]                 # never served for the old one


def test_another_sdk_another_module_or_another_reader_asks_again(asked, monkeypatch, tmp_path):
    calls, _, again = asked
    again()
    from importlib import metadata
    monkeypatch.setattr(metadata, "version", lambda name: "99.0.0")
    again()
    assert calls == [1, 1]
    monkeypatch.setattr(dc, "stamp", lambda path: [1, 2])
    again()
    assert calls == [1, 1, 1]
    monkeypatch.setattr(dc, "content", lambda path: "another reader")
    again()
    assert calls == [1, 1, 1, 1]


def test_an_sdk_that_is_not_installed_is_a_key_of_its_own(asked, monkeypatch):
    calls, _, again = asked
    again()
    from importlib import metadata

    def missing(name):
        raise metadata.PackageNotFoundError(name)
    monkeypatch.setattr(metadata, "version", missing)
    again(), again()
    assert calls == [1, 1]


def test_an_empty_answer_is_never_kept(asked):
    calls, answer, again = asked
    answer["hosts"] = frozenset()
    assert again() == frozenset() and again() == frozenset() and calls == [1, 1]
    answer["hosts"] = frozenset({"paid.example"})
    assert again() == {"paid.example"} and again() == {"paid.example"} and calls == [1, 1, 1]


@pytest.mark.parametrize("value", [[], [""], ["a.example", 5], "a.example", {"a.example": 1}, None])
def test_a_kept_answer_of_another_shape_asks_again(asked, kept, value):
    calls, answer, again = asked
    again()
    (only,) = kept.glob("provider_hosts-*.json")
    doc = json.loads(only.read_text())
    doc["value"] = value
    only.write_text(json.dumps(doc))
    assert again() == answer["hosts"] and calls == [1, 1]


def test_a_module_that_is_not_there_asks_every_time_and_keeps_nothing(asked, kept, monkeypatch):
    calls, answer, again = asked
    monkeypatch.setattr(ng, "_DW_MODULE", "backend/no_such_module.py")
    assert again() == answer["hosts"] and again() == answer["hosts"] and calls == [1, 1]
    assert list(kept.glob("provider_hosts-*.json")) == []


def test_with_nowhere_to_keep_the_clients_are_asked_once_per_process(asked, monkeypatch):
    calls, answer, again = asked
    monkeypatch.setenv(dc.ENV, "off")
    assert again() == answer["hosts"] and again() == answer["hosts"] and calls == [1, 1]       # two processes
    assert ng.provider_hosts() == answer["hosts"] and ng.provider_hosts() == answer["hosts"]
    assert calls == [1, 1]                                                                     # and not again within one


def test_the_real_hosts_kept_are_the_real_hosts_read(kept, monkeypatch):
    monkeypatch.setattr(ng, "_hosts", None)
    read = ng._read_hosts()
    assert "api.anthropic.com" in read
    assert ng.provider_hosts() == read
    monkeypatch.setattr(ng, "_hosts", None)
    monkeypatch.setattr(ng, "_read_hosts", lambda: pytest.fail("the clients were asked again"))
    assert ng.provider_hosts() == read


def test_another_python_asks_again(asked, monkeypatch):
    calls, _, again = asked
    again()
    monkeypatch.setattr(ng.sys, "version_info", (3, 99, 0))
    again(), again()
    assert calls == [1, 1]


def test_each_checkout_keeps_its_own_answer(asked, kept, tmp_path):
    calls, answer, _ = asked
    roots = []
    for name in ("one", "two"):
        root = tmp_path / name
        (root / ng._DW_MODULE).parent.mkdir(parents=True)
        (root / ng._DW_MODULE).write_text(f"# {name}\n")
        roots.append(root)
    for root in roots * 2:
        assert ng._kept_or_read(root) == answer["hosts"]
    assert calls == [1, 1] and len(list(kept.glob("provider_hosts-*.json"))) == 2


def test_the_clients_are_asked_for_remote_hosts_and_the_settings_count(monkeypatch):
    monkeypatch.setenv("DOUBLEWORD_BASE_URL", "https://Set.Example:8443/v1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://localhost:9/v1")
    read = ng._read_hosts()
    assert "set.example" in read and not read & {"localhost", "127.0.0.1", "::1", ""}
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    assert "127.0.0.1" not in ng._read_hosts()
