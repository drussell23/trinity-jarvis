"""Gate 1 of the public exporter: a file's kind from its leading bytes."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.public_export import blobs, policy, tree

POLICY = {"schema": policy.SCHEMA, "blobs": {
    "max_bytes": 64,
    "refused": [{"kind": "store", "offset": 0, "hex": "53514c"}, {"kind": "late", "offset": 4, "hex": "4455"},
                {"kind": "key", "offset": 0, "hex": "2d2d", "text": True}],
    "shipped": [{"kind": "picture", "offset": 0, "hex": "8950"}]}}


def entry(path: str = "a/file", mode: str = "100644") -> tree.Entry:
    return tree.Entry(path, mode, "0" * 40)


@pytest.fixture
def gate() -> blobs.Gate:
    return blobs.Gate(POLICY)


@pytest.mark.parametrize("data, kind, leaves", [
    (b"plain words\n", blobs.TEXT, True),
    (b"", blobs.TEXT, True),
    (b"SQL\x00rest", "store", False),              # binary, of a refused kind
    (b"SQL is a language\n", blobs.TEXT, True),     # text that only opens with the same letters
    (b"\x00\x01\x02\x03DU\x00", "late", False),     # told at its offset, not at the start
    (b"--BEGIN KEY--\n", "key", False),             # a kind text can be of
    (b"\x89P\x00\x00", "picture", True),
    (b"\xff\xfe\x00\x01", "unknown_binary", False),
    (b"caf\xe9", "unknown_binary", False),          # not UTF-8, no declared kind
])
def test_a_file_is_told_by_its_bytes(gate, data, kind, leaves):
    assert gate.kind(data) == (kind, leaves)


def test_a_refused_file_is_a_finding_that_names_no_content(gate):
    kind, finding = gate.judge(entry("x.txt"), 8, b"SQL\x00rest")
    assert kind == "store" and finding.render() == "blobs/store x.txt (8 bytes)"
    assert gate.judge(entry(), 5, b"words") == (blobs.TEXT, None)


def test_a_file_over_the_limit_is_refused_unread(gate):
    kind, finding = gate.judge(entry("big"), 65, None)
    assert (kind, finding.rule, finding.note) == ("oversize", "oversize", "65 bytes, limit 64")
    assert gate.judge(entry("edge"), 64, b"w" * 64) == (blobs.TEXT, None)


@pytest.mark.parametrize("target, leaves", [
    (b"sibling", False), (b"../a/other", False), (b"../../at_the_root", False), (b"../../../outside", True),
        (b"/etc/hosts", True),
    (b"~/notes", True), (b"..\\outside", True),
])
def test_a_link_may_point_only_inside_its_tree(gate, target, leaves):
    kind, finding = gate.judge(entry("a/b/link", "120000"), len(target), target)
    assert kind == "link" and (finding is not None) == leaves
    assert finding is None or finding.rule == "link_leaves_tree"


def test_another_repository_inside_the_tree_is_refused(gate):
    kind, finding = gate.judge(entry("vendor/lib", "160000"), 0, None)
    assert (kind, finding.rule) == ("repository", "nested_repository")


@pytest.mark.parametrize("declared", [
    [{"kind": "x", "offset": 0}], [{"kind": "x", "offset": "first", "hex": "00"}], [{"kind": "x", "offset": 0, "hex": "zz"}], ["x"],
])
def test_a_signature_the_policy_misstates_stops_the_run(declared):
    with pytest.raises(policy.PolicyError):
        blobs.signatures(declared)


def test_a_policy_without_the_section_stops_the_run():
    with pytest.raises(policy.PolicyError, match="max_bytes"):
        blobs.Gate({"schema": policy.SCHEMA, "blobs": {"refused": [], "shipped": []}})
    with pytest.raises(policy.PolicyError):
        blobs.Gate({"schema": policy.SCHEMA})


def test_the_policy_file_is_refused_when_it_is_not_this_schema(tmp_path):
    other = tmp_path / "policy.yaml"
    other.write_text("schema: something.else\n")
    with pytest.raises(policy.PolicyError):
        policy.load(other)
    with pytest.raises(policy.PolicyError):
        policy.load(tmp_path / "absent.yaml")
    other.write_text("schema: public_export.v1\nschema: public_export.v1\n")
    with pytest.raises(policy.PolicyError):           # a key named twice
        policy.load(other)


def test_the_shipped_policy_declares_every_signature_readably():
    declared = policy.load()
    gate = blobs.Gate(declared)
    assert gate.max_bytes > 0 and gate.refused and gate.shipped
    assert not {kind for kind, *_ in gate.refused} & {kind for kind, *_ in gate.shipped}


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path) -> Path:
    git(tmp_path, "init", "-q")
    (tmp_path / "words.txt").write_text("words\n")
    (tmp_path / "store.bin").write_bytes(b"SQL\x00" + b"\x01" * 20)
    (tmp_path / "big.txt").write_text("w" * 100)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "first")
    return tmp_path


def test_the_tree_is_read_from_git_not_from_the_folder(gate, repo):
    (repo / "words.txt").write_bytes(b"SQL\x00changed on disk only")
    (repo / "untracked.bin").write_bytes(b"SQL\x00")
    for entries in (tree.at_commit(str(repo), "HEAD"), tree.in_index(str(repo))):
        judged = {e.path: gate.judge(e, size, data)[0] for e, size, data in blobs.read(str(repo), entries, gate.max_bytes)}
        assert judged == {"words.txt": blobs.TEXT, "store.bin": "store", "big.txt": "oversize"}


def test_the_index_shows_what_the_next_commit_would_hold(gate, repo):
    (repo / "new.bin").write_bytes(b"SQL\x00")
    git(repo, "add", "new.bin")
    assert "new.bin" in {e.path for e in tree.in_index(str(repo))}
    assert "new.bin" not in {e.path for e in tree.at_commit(str(repo), "HEAD")}


def test_an_object_git_does_not_hold_is_an_error_not_an_empty_file(repo):
    with pytest.raises(LookupError):
        list(tree.contents(str(repo), ["f" * 40]))
