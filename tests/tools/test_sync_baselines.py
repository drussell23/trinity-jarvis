"""tools/dead_code/sync_baselines: orphan paths in consumed configs."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tools.dead_code import sync_baselines as sb

POLICY = sb.SyncPolicy(
    config_suffixes=(".json", ".yaml", ".yml", ".toml"),
    consumer_suffixes=(".py",),
    path_suffixes=(".py", ".sh"),
    lock_files=frozenset({"gov/protected.yaml"}),
    exempt_globs=("fixtures/corpus/*",),
)


def _repo(tmp_path: Path, files: dict) -> Path:
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    return tmp_path


# -- path recognition ---------------------------------------------------

@pytest.mark.parametrize("s, want", [
    ("backend/a.py", True), ("a.py", True), ("run.sh", True),
    ("backend/a.txt", False), ("*.py", False), ("tests/*test_*.py", False),
    ("/abs/a.py", False), ("~/a.py", False), ("http://x/a.py", False),
    ("a b.py", False), ("", False), ("x" * 298 + ".py", False),
    ("x" * 297 + ".py", True), ("a[1].py", False), ("{a}.py", False),
])
def test_is_path_like(s, want):
    assert sb.is_path_like(s, POLICY) is want


def test_path_part_splits_on_double_colon_once():
    assert sb.path_part("a/b.py::C.f::x") == "a/b.py"
    assert sb.path_part("a/b.py") == "a/b.py"


# -- JSON ----------------------------------------------------------------

def test_prune_json_drops_dead_keys_items_and_recomputes_sum():
    obj = {"per_file": {"a.py": 2, "dead.py": 3, "b.py": 1}, "total": 6,
           "limit": 30, "funcs": {"dead.py::f": 40, "a.py::g": 31},
           "list": ["dead.py", "a.py", 5]}
    out = sb.prune_json(obj, {"dead.py"})
    assert out == {"per_file": {"a.py": 2, "b.py": 1}, "total": 3, "limit": 30,
                   "funcs": {"a.py::g": 31}, "list": ["a.py", 5]}
    assert list(out) == list(obj)  # key order kept


def test_prune_json_leaves_unrelated_numbers():
    obj = {"m": {"a.py": 1, "dead.py": 1}, "limit": 7}
    assert sb.prune_json(obj, {"dead.py"})["limit"] == 7


def test_sum_fields_needs_exact_int_sum():
    assert sb._sum_fields({"m": {"a": 1, "b": 2}, "t": 3}) == [("t", "m")]
    assert sb._sum_fields({"m": {"a": 1, "b": 2}, "t": 4}) == []
    assert sb._sum_fields({"m": {}, "t": 0}) == []
    assert sb._sum_fields({"m": {"a": True}, "t": 1}) == []
    assert sb._sum_fields({"m": {"a": 1}, "t": True}) == []
    assert sb._sum_fields({"m": {"a": 1.0}, "t": 1}) == []


def test_prune_json_recurses_into_nested_maps():
    obj = {"outer": {"m": {"a.py": 1, "dead.py": 2}, "t": 3}}
    assert sb.prune_json(obj, {"dead.py"}) == {"outer": {"m": {"a.py": 1}, "t": 1}}


@pytest.mark.parametrize("indent", [0, 1, 2])
def test_json_format_reproduces_layout(indent):
    text = json.dumps({"a": [1, {"b": "é"}]}, indent=indent) + "\n"
    fmt = sb.json_format(text)
    assert fmt == {"indent": indent, "ensure_ascii": True, "tail": "\n"}
    raw = json.dumps({"a": "é"}, indent=2, ensure_ascii=False)
    assert sb.json_format(raw) == {"indent": 2, "ensure_ascii": False, "tail": ""}


def test_json_format_refuses_unreproducible_text():
    assert sb.json_format('{"a": 1, "b": 2}\n') is None


# -- text ----------------------------------------------------------------

@pytest.mark.parametrize("line, want", [
    ("  - a.py  # note\n", "  - a.py  "),
    ("# whole comment\n", ""),
    ("k: 'x # y'  # c\n", "k: 'x # y'  "),
    ('k: "a#b"\n', 'k: "a#b"\n'),
    ("k: v#not-a-comment\n", "k: v#not-a-comment\n"),
])
def test_code_part(line, want):
    assert sb._code_part(line) == want


def test_text_tokens_finds_embedded_and_whole_paths():
    assert sb.text_tokens("  - 'backend/a.py',", POLICY) == {"backend/a.py"}
    assert sb.text_tokens("x see backend/a.py:12 and c/d.sh", POLICY) == {
        "backend/a.py", "c/d.sh"}
    assert sb.text_tokens("  - solo.py", POLICY) == {"solo.py"}
    assert sb.text_tokens("  - Xa.py", POLICY) == {"Xa.py"}
    assert sb.text_tokens("$DIR/x/main.py ${A}/y.py", POLICY) == set()
    assert sb.text_tokens("glob: tests/*test_*.py", POLICY) == set()


def _tree(tmp_path, files=("live/a.py", "pkg/governance/plan.py")):
    for f in files:
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("")
    return sb.Tree.of(tmp_path, POLICY, files)


def test_tree_resolves_tails_disk_and_exemptions(tmp_path):
    tree = _tree(tmp_path)
    assert not tree.is_dead("live/a.py", "c.yaml")
    assert not tree.is_dead("governance/plan.py", "c.yaml")  # package-relative
    assert not tree.is_dead("plan.py", "c.yaml")
    assert tree.is_dead("gone/x.py", "c.yaml")
    assert not tree.is_dead("gone/x.py", "fixtures/corpus/op.json")
    (tmp_path / "untracked.py").write_text("")
    assert not tree.is_dead("untracked.py", "c.yaml")


def test_scan_text_prunes_bare_lines_and_reports_the_rest(tmp_path):
    tree = _tree(tmp_path)
    text = ("files:\n  - live/a.py\n  - 'gone/x.py',\n"
            "# gone/old.py was here\nnote: gone/y.py stays\n")
    rep = sb.scan_text("c.yaml", text, tree)
    assert rep.orphans == {"gone/x.py", "gone/y.py"}
    assert rep.comment_only == {"gone/old.py"}
    assert rep.manual == ["line 5: note: gone/y.py stays"]
    assert rep.new_text is None


def test_scan_text_keeps_a_dead_line_that_carries_a_comment(tmp_path):
    rep = sb.scan_text("c.yaml", "a:\n  - gone/x.py  # why\n", _tree(tmp_path))
    assert rep.manual and rep.new_text is None


def test_scan_text_writes_when_every_mention_is_a_bare_line(tmp_path):
    rep = sb.scan_text("c.yaml", "a:\n  - gone/x.py\n  - live/a.py\n", _tree(tmp_path))
    assert rep.manual == [] and rep.new_text == "a:\n  - live/a.py\n"


def test_scan_json_reports_unreproducible_layout(tmp_path):
    rep = sb.scan_json("b.json", '{"gone/x.py": 1, "k": 2}', _tree(tmp_path))
    assert rep.orphans == {"gone/x.py"} and rep.new_text is None and rep.manual


def test_scan_json_clean_file_has_no_report_text(tmp_path):
    rep = sb.scan_json("b.json", '{\n "live/a.py": 1\n}', _tree(tmp_path))
    assert rep.orphans == set() and rep.new_text is None and rep.manual == []


@pytest.mark.parametrize("rel, text, ok", [
    ("a.toml", "x = 1\n", True), ("a.toml", "x = \n", False),
    ("a.yaml", "a: [1\n", False), ("a.yml", "a: 1\n---\nb: 2\n", True),
    ("a.json", "{", False), ("a.json", "{}", True),
])
def test_parses(rel, text, ok):
    assert sb._parses(rel, text) is ok


def test_scan_file_refuses_a_prune_that_breaks_parsing(tmp_path, monkeypatch):
    tree = _tree(tmp_path)
    (tmp_path / "c.yaml").write_text("a:\n  - gone/x.py\n")
    monkeypatch.setattr(sb, "scan_text", lambda rel, text, tree: sb.FileReport(
        rel, orphans={"gone/x.py"}, new_text="a: [\n"))
    rep = sb.scan_file("c.yaml", tree)
    assert rep.new_text is None and rep.manual


def test_scan_file_skips_a_config_that_does_not_parse(tmp_path):
    (tmp_path / "c.yaml").write_text("a: [gone/x.py\n")
    rep = sb.scan_file("c.yaml", _tree(tmp_path))
    assert rep.orphans == set()


# -- end to end in a real git repo -----------------------------------------

BASE = {
    "app/main.py": "load('base.json'); load('rules.yml'); load('protected.yaml')\n",
    "app/live.py": "",
    "base.json": json.dumps({"per": {"app/live.py": 1, "app/gone.py": 2},
                             "total": 3}, indent=2) + "\n",
    "rules.yml": "keep:\n  - app/live.py\n  - app/gone.py\n",
    "unread.json": json.dumps({"app/gone.py": 1}) + "\n",
    "gov/protected.yaml": "zones:\n  - app/live.py\n",
}


def test_run_prunes_consumed_configs_only(tmp_path, capsys):
    repo = _repo(tmp_path, BASE)
    assert sb.run(repo, check=True, policy=POLICY) == 1
    assert sb.run(repo, check=False, policy=POLICY) == 0
    assert json.loads((repo / "base.json").read_text()) == {
        "per": {"app/live.py": 1}, "total": 1}
    assert (repo / "rules.yml").read_text() == "keep:\n  - app/live.py\n"
    assert (repo / "unread.json").read_text() == BASE["unread.json"]
    assert sb.run(repo, check=True, policy=POLICY) == 0
    assert "pruned base.json" in capsys.readouterr().out


def test_run_stops_on_a_lock_file_and_writes_nothing(tmp_path, capsys):
    files = dict(BASE, **{"gov/protected.yaml": "zones:\n  - app/gone.py\n"})
    repo = _repo(tmp_path, files)
    assert sb.run(repo, check=False, policy=POLICY) == 3
    assert (repo / "base.json").read_text() == BASE["base.json"]
    assert (repo / "rules.yml").read_text() == BASE["rules.yml"]
    assert "STOP" in capsys.readouterr().out


def test_lock_file_comment_does_not_stop(tmp_path):
    files = dict(BASE, **{"gov/protected.yaml": "# app/gone.py was here\nz: []\n"})
    repo = _repo(tmp_path, files)
    assert sb.run(repo, check=False, policy=POLICY) == 0


def test_run_returns_2_when_a_hand_edit_is_needed(tmp_path):
    files = dict(BASE, **{"rules.yml": "keep: app/gone.py\n"})
    repo = _repo(tmp_path, files)
    assert sb.run(repo, check=False, policy=POLICY) == 2
    assert (repo / "rules.yml").read_text() == "keep: app/gone.py\n"
    assert json.loads((repo / "base.json").read_text())["total"] == 1


def test_main_reads_policy_file(tmp_path):
    repo = _repo(tmp_path, BASE)
    pol = tmp_path / "pol.yaml"
    pol.write_text("sync:\n  config_suffixes: ['.json']\n  consumer_suffixes: ['.py']\n"
                   "  path_suffixes: ['.py']\n  lock_files: []\n")
    assert sb.main(["--check", "--repo", str(repo), "--policy", str(pol)]) == 1
    assert sb.load_policy(pol).exempt_globs == ()


def test_consumed_configs_accepts_a_one_shot_iterator(tmp_path):
    """The lock file is named by no consumer: only the lock rule brings it in."""
    files = dict(BASE, **{"app/main.py": "load('base.json')\n"})
    repo = _repo(tmp_path, files)
    got = sb.consumed_configs(repo, iter(sorted(sb.tracked_files(repo))), POLICY)
    assert got == ["base.json", "gov/protected.yaml"]


def test_named_config_names_raises_on_git_error(tmp_path):
    with pytest.raises(RuntimeError):
        sb.named_config_names(tmp_path / "not-a-repo", POLICY)


def test_describe_lists_everything():
    rep = sb.FileReport("c.yaml", orphans={"b.py", "a.py"}, comment_only={"c.py"},
                        manual=["line 2: x"])
    assert sb.describe(rep) == ["c.yaml: 2 dead path(s)", "    dead: a.py",
                                "    dead: b.py", "    comment names dead c.py",
                                "    hand edit: line 2: x"]


# -- the repository itself ---------------------------------------------------

def test_repository_configs_name_no_dead_paths():
    """Zero orphans: every consumed baseline/policy names only live files.

    A deletion PR fixes this with ``python3 -m tools.dead_code.sync_baselines``."""
    reports = [r for r in sb.scan() if r.orphans]
    assert reports == [], "\n".join(l for r in reports for l in sb.describe(r))


# -- mutation gaps: CLI, output, error and boundary cases -----------------

def test_policy_and_tree_are_immutable(tmp_path):
    import dataclasses
    with pytest.raises(dataclasses.FrozenInstanceError):
        POLICY.lock_files = frozenset()
    with pytest.raises(dataclasses.FrozenInstanceError):
        sb.Tree.of(tmp_path, POLICY, []).tails = frozenset()


def test_module_constants_point_at_the_repo():
    assert (sb.REPO / "tools/dead_code/sync_baselines.py").is_file()
    assert sb.POLICY_FILE.name == "dead_code_policy.yaml"


def test_a_capital_x_is_not_a_glob_character():
    assert sb.is_path_like("X.py", POLICY) and sb.text_tokens("X/a.py", POLICY) == {"X/a.py"}


def test_tracked_files_fails_outside_a_repository(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        sb.tracked_files(tmp_path)


def test_named_config_names_finds_makefile_mentions_and_no_match(tmp_path):
    repo = _repo(tmp_path, {"Makefile": "x:\n\tcat cfg.yaml\n", "a.py": ""})
    assert sb.named_config_names(repo, POLICY) == {"cfg.yaml"}
    (repo / "Makefile").write_text("x:\n")
    assert sb.named_config_names(repo, POLICY) == set()


def test_read_tolerates_bad_bytes_and_missing_files(tmp_path):
    (tmp_path / "bad.yml").write_bytes(b"k: \xff app/gone.py\n")
    assert sb._read(tmp_path / "bad.yml") == "k:  app/gone.py\n"
    assert sb._read(tmp_path / "missing.yml") == ""


def test_json_paths_walks_nested_lists_and_values():
    assert sb.json_paths({"k": [["a/b.py"], "c.sh", 3]}, POLICY) == {"a/b.py", "c.sh"}


@pytest.mark.parametrize("line, want", [
    ("# c\n", ""), ("a# b\n", "a# b\n"), ("aX # c", "aX "), ("X'#' # c", "X'#' "),
])
def test_code_part_edges(line, want):
    assert sb._code_part(line) == want


def test_hand_edit_messages_say_why(tmp_path, monkeypatch):
    tree = sb.Tree.of(tmp_path, POLICY, [])
    rep = sb.scan_json("a.json", '{"a/gone.py": 1}', tree)
    assert rep.manual == ["formatting cannot be reproduced; prune by hand"]
    long = "keep: " + "a/gone.py " + "y" * 200 + "\n"
    msg = sb.scan_text("r.yml", long, tree).manual[0]
    assert msg == "line 1: " + long.strip()[:160]
    (tmp_path / "r.yml").write_text("k:\n  - a/gone.py\n")
    monkeypatch.setattr(sb, "_parses", lambda rel, text: text.startswith("k:\n  - a/"))
    assert sb.scan_file("r.yml", tree).manual == [
        "the pruned file no longer parses; prune by hand"]


def test_toml_is_never_rewritten_without_a_parser(monkeypatch):
    monkeypatch.setattr(sb, "tomllib", None)
    assert sb._parses("a.toml", "x = 1\n") is False


def test_run_prints_each_report_and_the_lock_stop(tmp_path, capsys):
    files = dict(BASE, **{"gov/protected.yaml": "zones:\n  - app/gone.py\n"})
    sb.run(_repo(tmp_path, files), check=True, policy=POLICY)
    out = capsys.readouterr().out.splitlines()
    assert "base.json: 1 dead path(s)" in out and "    dead: app/gone.py" in out
    assert out[-1] == ("STOP: a protection file names a dead path; the operator "
                       "decides (gov/protected.yaml). Nothing was written.")


def test_the_stop_names_every_locked_file(tmp_path, capsys):
    import dataclasses
    files = dict(BASE, **{"gov/protected.yaml": "zones:\n  - app/gone.py\n"})
    two = dataclasses.replace(POLICY, lock_files=frozenset({"gov/protected.yaml", "rules.yml"}))
    assert sb.run(_repo(tmp_path, files), check=False, policy=two) == 3
    assert "decides (gov/protected.yaml, rules.yml)." in capsys.readouterr().out


def test_help_shows_the_summary_and_options(capsys):
    with pytest.raises(SystemExit):
        sb.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "Keep every consumed config free of paths that no longer exist." in out
    assert " report only, write nothing" in out and "XX" not in out
    assert " ".join(sb.__doc__.split("\n\n")[1].split()[:4]) not in out


def test_the_module_runs_as_a_command(tmp_path):
    repo = _repo(tmp_path, BASE)
    res = subprocess.run([sys.executable, "-m", "tools.dead_code.sync_baselines",
                          "--check", "--repo", str(repo)], cwd=sb.REPO,
                         capture_output=True, text=True, timeout=120)
    assert res.returncode == 1, res.stderr
    assert "base.json: 1 dead path(s)" in res.stdout


# -- public snapshots ------------------------------------------------------

SNAP = dict(POLICY.__dict__, snapshot_manifest="export_manifest.json",
            export_policy="cfg/export.yaml")


def _snapshot(tmp_path: Path, repo_name: str = "jarvis") -> Path:
    (tmp_path / "cfg").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cfg/export.yaml").write_text(
        "export:\n  drop: ['.github/*']\nrepos:\n  jarvis:\n    drop: ['data/*']\n"
        "  prime:\n    drop: ['x/*']\n")
    (tmp_path / "export_manifest.json").write_text(json.dumps({"repo": repo_name}))
    return tmp_path


def test_a_snapshot_does_not_judge_what_its_export_dropped(tmp_path):
    pol = sb.SyncPolicy(**SNAP)
    tree = sb.Tree.of(_snapshot(tmp_path), pol, [])
    assert tree.unjudged == (".github/*", "data/*")
    assert not tree.is_dead(".github/scripts/a.py", "b.json")
    assert not tree.is_dead("data/a.py", "b.json")
    assert tree.is_dead("x/a.py", "b.json") and tree.is_dead("app/gone.py", "b.json")


def test_the_source_repo_judges_everything(tmp_path):
    pol = sb.SyncPolicy(**SNAP)
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg/export.yaml").write_text("export:\n  drop: ['.github/*']\n")
    assert sb.snapshot_drops(tmp_path, pol) == ()
    assert sb.snapshot_drops(_snapshot(tmp_path), POLICY) == ()


def test_a_snapshot_without_its_export_policy_fails_closed(tmp_path):
    _snapshot(tmp_path)
    (tmp_path / "cfg/export.yaml").unlink()
    with pytest.raises(OSError):
        sb.snapshot_drops(tmp_path, sb.SyncPolicy(**SNAP))
    with pytest.raises(KeyError):
        sb.snapshot_drops(_snapshot(tmp_path, "other"), sb.SyncPolicy(**SNAP))


def test_load_policy_reads_the_snapshot_keys(tmp_path):
    pol = tmp_path / "pol.yaml"
    pol.write_text("sync:\n  config_suffixes: []\n  consumer_suffixes: []\n"
                   "  path_suffixes: []\n  lock_files: []\n"
                   "  snapshot_manifest: m.json\n  export_policy: e.yaml\n")
    got = sb.load_policy(pol)
    assert (got.snapshot_manifest, got.export_policy) == ("m.json", "e.yaml")
    assert sb.load_policy(sb.POLICY_FILE).snapshot_manifest == "export_manifest.json"
