"""tools/dead_code/reach: roots discovered from every entry point, SCC flow."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tools.dead_code import reach as rc


def _write(root: Path, files: dict) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          capture_output=True, text=True).stdout


def _repo(root: Path, files: dict) -> Path:
    _write(root, files)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    return root


# -- naming ----------------------------------------------------------------

@pytest.mark.parametrize("rel, want", [
    ("tests/a.py", True), ("backend/tests/x.py", True), ("test_a.py", True),
    ("a_test.py", True), ("x/conftest.py", True), ("backend/a.py", False),
    ("tests.py", False), ("contest.py", False),
])
def test_is_test(rel, want):
    assert rc.is_test(rel) is want


def test_sys_path_roots_reads_pytest_ini(tmp_path):
    assert rc.sys_path_roots(tmp_path) == ("",)
    (tmp_path / "pytest.ini").write_text("[pytest]\npythonpath = . backend/\n")
    assert rc.sys_path_roots(tmp_path) == ("", "backend")


def test_module_names_per_root():
    assert rc.module_names("backend/core/x.py", ("", "backend")) == [
        "backend.core.x", "core.x"]
    assert rc.module_names("backend/core/__init__.py", ("backend",)) == ["core"]
    assert rc.module_names("my-dir/x.py", ("",)) == []
    assert rc.module_names("other/x.py", ("backend",)) == []


def test_index_resolve_returns_package_chain():
    idx = rc.Index(["p/__init__.py", "p/q/__init__.py", "p/q/m.py"], ("",))
    assert idx.resolve("p.q.m") == ["p/__init__.py", "p/q/__init__.py", "p/q/m.py"]
    assert idx.resolve("p.q.missing") == ["p/__init__.py", "p/q/__init__.py"]
    assert idx.resolve("nope") == []


# -- edges -------------------------------------------------------------------

FILES = ["pkg/__init__.py", "pkg/a.py", "pkg/b.py", "pkg/sub/__init__.py",
         "pkg/sub/c.py", "tool.py"]


def _edges(rel: str, src: str):
    idx = rc.Index(FILES, ("",))
    return rc.edges_of(idx, rel, src.encode(), set(FILES))


@pytest.mark.parametrize("src, want", [
    ("import pkg.b", {"pkg/__init__.py", "pkg/b.py"}),
    ("from pkg import b", {"pkg/__init__.py", "pkg/b.py"}),
    ("def f():\n    import tool", {"tool.py"}),
    ("from . import b", {"pkg/__init__.py", "pkg/b.py"}),
    ("from .sub import c", {"pkg/sub/__init__.py", "pkg/sub/c.py", "pkg/__init__.py"}),
    ("x = 'pkg.sub.c'", {"pkg/__init__.py", "pkg/sub/__init__.py", "pkg/sub/c.py"}),
    ("x = 'pkg.b:Cls'", {"pkg/__init__.py", "pkg/b.py"}),
    ("x = 'run ./tool.py now'", {"tool.py"}),
    ("x = 'not a module'", set()),
    ("import pkg.a", {"pkg/__init__.py"}),  # self-edge dropped
    ("def (:", set()),
])
def test_edges_of(src, want):
    assert _edges("pkg/a.py", src) == want


def test_relative_import_two_levels_up():
    assert _edges("pkg/sub/c.py", "from ..b import X") >= {"pkg/b.py"}
    assert _edges("pkg/sub/c.py", "from .. import b") >= {"pkg/b.py"}


def test_relative_import_outside_a_package_is_ignored():
    idx = rc.Index(["my-dir/x.py"], ("",))
    assert rc.edges_of(idx, "my-dir/x.py", b"from . import y", set()) == set()


def test_long_strings_are_not_parsed_as_edges():
    assert _edges("pkg/a.py", "x = 'tool.py' + '" + "y" * 400 + "'") == {"tool.py"}
    assert _edges("pkg/a.py", "x = 'tool.py " + "y" * 300 + "'") == set()


def test_path_strings_resolve_under_every_root():
    idx = rc.Index(["backend/m.py"], ("", "backend"))
    assert rc.edges_of(idx, "x.py", b"p = 'm.py'", {"backend/m.py"}) == {"backend/m.py"}


@pytest.mark.parametrize("src, want", [
    ('if __name__ == "__main__":\n    main()', True),
    ("if __name__ == '__main__': pass", True),
    ('def f():\n    if __name__ == "__main__":\n        pass', False),
    ('if name == "__main__": pass', False),
    ('if __name__ == "other": pass', False),
    ("x = 1", False), ("def (:", False),
])
def test_has_main_block(src, want):
    assert rc.has_main_block(src.encode()) is want


# -- Tarjan + propagation ---------------------------------------------------------

def test_tarjan_finds_cycles_in_reverse_topological_order():
    g = {"a": {"b"}, "b": {"c"}, "c": {"b", "d"}, "d": set(), "e": {"e"}}
    sccs = rc.tarjan_scc(g)
    assert sorted(sccs) == [["a"], ["b", "c"], ["d"], ["e"]]
    pos = {v: i for i, c in enumerate(sccs) for v in c}
    for v, ws in g.items():
        for w in ws:
            assert pos[w] <= pos[v]  # a target never comes after its source


def test_tarjan_handles_deep_chains_without_recursion():
    n = 20000
    g = {i: {i + 1} for i in range(n)}
    g[n] = {0}
    assert len(rc.tarjan_scc(g)) == 1


def test_tarjan_edge_to_unlisted_node():
    assert sorted(rc.tarjan_scc({"a": {"z"}})) == [["a"], ["z"]]


def test_propagate_flows_down_and_skips_islands():
    g = {"root": {"x"}, "x": {"y"}, "y": {"x", "z"}, "z": set(),
         "i1": {"i2"}, "i2": {"i1"}, "m": {"z"}}
    labels = rc.propagate(g, {"root": {"launcher:a.sh"}, "m": {"manual:__main__"}})
    assert labels["y"] == {"launcher:a.sh"} and labels["x"] == {"launcher:a.sh"}
    assert labels["z"] == {"launcher:a.sh", "manual:__main__"}
    assert labels["i1"] == labels["i2"] == set()
    assert labels["root"] == {"launcher:a.sh"}


def test_propagate_labels_a_root_inside_a_cycle():
    labels = rc.propagate({"a": {"b"}, "b": {"a"}}, {"b": {"console:x"}})
    assert labels == {"a": {"console:x"}, "b": {"console:x"}}


# -- roots -----------------------------------------------------------------------

LAUNCH = {
    "kernel.py": "", "jobs/run.py": "", "svc/__init__.py": "", "svc/daemon.py": "",
    "only_listed.py": "", "swift_mod/__init__.py": "", "swift_mod/w.py": "",
    "commented.py": "", "plist_mod.py": "",
    "scripts/start.sh": "#!/bin/sh\nexec python3 kernel.py \"$@\"\n# python3 commented.py\n",
    ".github/workflows/ci.yml": "jobs:\n  r:\n    run: $PYTHON jobs/run.py\n"
                                "paths-ignore:\n  - only_listed.py\n",
    "Makefile": "up:\n\tpython -m svc.daemon\n",
    "App/Launch.swift": 'let a = ["-m", "swift_mod.w"]\n// python3 commented.py\n',
    "x.plist": "<array><string>plist_mod.py</string></array>\n",
}


def test_launcher_roots_need_a_command_context(tmp_path):
    _write(tmp_path, LAUNCH)
    files = sorted(LAUNCH)
    py = [f for f in files if f.endswith(".py")]
    roots = rc.launcher_roots(tmp_path, files, rc.Index(py, ("",)), set(py))
    assert roots["kernel.py"] == {"launcher:scripts/start.sh"}
    assert roots["jobs/run.py"] == {"launcher:.github/workflows/ci.yml"}
    assert roots["svc/daemon.py"] == {"launcher:Makefile"}
    assert roots["swift_mod/w.py"] == {"launcher:App/Launch.swift"}
    assert roots["plist_mod.py"] == {"launcher:x.plist"}
    assert "only_listed.py" not in roots and "commented.py" not in roots


def test_launcher_files_by_suffix_and_name():
    assert rc.launcher_files(["a.sh", "b/Dockerfile", "c.py", "d.json", "e.yml"]) == [
        "a.sh", "b/Dockerfile", "e.yml"]


def test_console_roots_from_pyproject(tmp_path):
    assert rc.console_roots(tmp_path, rc.Index([], ("",))) == {}
    (tmp_path / "pyproject.toml").write_text(
        '[project.scripts]\nov = "cli.ov:main"\nbad = "nope.x:main"\n')
    idx = rc.Index(["cli/__init__.py", "cli/ov.py"], ("",))
    assert rc.console_roots(tmp_path, idx) == {"cli/ov.py": {"console:ov"}}


def test_runtime_modules_from_logs_and_audit_dirs(tmp_path):
    log = tmp_path / "boot.log"
    log.write_text("123.4 import time: self [us] | cumulative | imported package\n"
                   "123.5 import time:       117 |        117 |   backend.core.x\n"
                   "noise\n")
    audit = tmp_path / "audit"
    audit.mkdir()
    (audit / "1.imports").write_text(json.dumps({"pid": 1}) + "\nsvc.daemon\n\n")
    (audit / "2.imports").write_text(json.dumps({"pid": 2}) + "\n")
    (audit / "skip.txt").write_text("{}\nignored\n")
    assert rc.runtime_modules([log, audit]) == {"backend.core.x", "svc.daemon"}


# -- classification, islands, build ---------------------------------------------

def test_klass_precedence():
    m = rc.ReachMap(graph={}, runtime={"r.py"}, labels={
        "r.py": {"launcher:a"}, "l.py": {"console:x", "manual:__main__"},
        "m.py": {"manual:__main__"}, "u.py": set()})
    assert [m.klass(f) for f in ("r.py", "l.py", "m.py", "u.py", "tests/t.py")] == [
        "R", "L", "M", "U", "T"]


def test_referrers_and_islands():
    m = rc.ReachMap(graph={"a": {"b"}, "b": set(), "c": {"b"}, "d": set(), "e": {"d"}},
                    labels={}, runtime=set())
    assert m.referrers("b") == ["a", "c"] and m.referrers("a") == []
    assert rc.islands(m, {"a", "b", "c", "d", "e"}) == [["a", "b", "c"], ["d", "e"]]
    assert rc.islands(m, {"a", "c"}) == [["a"], ["c"]]


REPO_FILES = {
    "pytest.ini": "[pytest]\npythonpath = . backend\n",
    "scripts/run.sh": "exec python3 kernel.py\n",
    "kernel.py": "import live\n",
    "live.py": "LOADER = 'backend_mod.used'\n",
    "backend/backend_mod/__init__.py": "", "backend/backend_mod/used.py": "",
    "dead_a.py": "import dead_b\n", "dead_b.py": "import dead_a\n",
    "tool.py": "import helper\nif __name__ == '__main__':\n    pass\n",
    "helper.py": "", "tests/test_dead.py": "import dead_a\n",
}


def test_build_classifies_a_small_repo(tmp_path):
    repo = _repo(tmp_path, REPO_FILES)
    log = tmp_path / "rt.log"
    log.write_text("1 import time: 5 | 5 | live\n")
    m = rc.build(repo, rc.tracked(repo), [log])
    got = {f: m.klass(f) for f in m.graph}
    assert got == {"kernel.py": "L", "live.py": "R", "backend/backend_mod/__init__.py": "L",
                   "backend/backend_mod/used.py": "L", "dead_a.py": "U", "dead_b.py": "U",
                   "tool.py": "M", "helper.py": "M", "tests/test_dead.py": "T"}


def test_guard_passes_unreached_and_stops_reached(tmp_path, capsys):
    repo = _repo(tmp_path, REPO_FILES)
    assert rc.guard(repo, "HEAD", []) == 0
    (repo / "dead_a.py").unlink()
    (repo / "dead_b.py").unlink()
    (repo / "helper.py").unlink()
    assert rc.guard(repo, "HEAD", []) == 0
    (repo / "live.py").unlink()
    assert rc.guard(repo, "HEAD", []) == 1
    out = capsys.readouterr().out
    assert "L  live.py  roots: launcher:scripts/run.sh" in out and "STOP: 1" in out


def test_deleted_since_lists_only_python(tmp_path):
    repo = _repo(tmp_path, {"a.py": "", "b.sh": ""})
    (repo / "a.py").unlink()
    (repo / "b.sh").unlink()
    assert rc.deleted_since(repo, "HEAD") == ["a.py"]


def test_map_command_writes_every_file(tmp_path, capsys):
    repo = _repo(tmp_path, REPO_FILES)
    out = tmp_path / "map.tsv"
    assert rc.main(["map", "--repo", str(repo), "--out", str(out)]) == 0
    rows = [l.split("\t") for l in out.read_text().splitlines()]
    assert rows[0] == ["class", "lines", "path", "roots", "referrers"]
    assert [r[0] for r in rows[1:]] == ["L"] * 4 + ["M", "M", "U", "U", "T"]
    assert dict((r[2], r[4]) for r in rows[1:])["dead_a.py"] == "2"
    assert json.loads(capsys.readouterr().out.split(" -> ")[0]) == {
        "L": 4, "M": 2, "T": 1, "U": 2}


@pytest.mark.parametrize("p, want", [
    ("scripts/x.py", ["scripts/x.py"]), ("./tool.py", ["tool.py"]),
    ("/app/scripts/x.py", ["app/scripts/x.py", "scripts/x.py"]),
    ("/x.py", []), ("/a/x.py", ["a/x.py"]),
])
def test_path_tails(p, want):
    assert rc.path_tails(p) == want


def test_container_paths_reach_the_repo_file():
    """O+V's sandbox runs /app/scripts/<mock>.py: that string is a reference."""
    idx = rc.Index(["scripts/mock.py"], ("",))
    src = b"script = '/app/scripts/mock.py'"
    assert rc.edges_of(idx, "gate.py", src, {"scripts/mock.py"}) == {"scripts/mock.py"}
    assert rc.edges_of(idx, "gate.py", b"x = 'notscripts/mock.py'", {"scripts/mock.py"}) == set()


# -- mutation gaps: CLI, output, error and boundary cases -----------------

def test_repo_constant_points_at_the_repo():
    assert (rc.REPO / "tools/dead_code/reach.py").is_file()


@pytest.mark.parametrize("ini, want", [
    ("./", ("",)), ("libX/", ("libX",)), ("src", ("src",)),
])
def test_sys_path_roots_normalises(tmp_path, ini, want):
    (tmp_path / "pytest.ini").write_text(f"[pytest]\npythonpath = {ini}\n")
    assert rc.sys_path_roots(tmp_path) == want


def test_module_names_skip_a_file_outside_the_root():
    assert rc.module_names("abcdefghcore/m.py", ("backend",)) == []


def test_relative_imports_inside_a_package_init_and_deep_packages():
    files = ["a/__init__.py", "a/b/__init__.py", "a/b/c/__init__.py",
             "a/b/c/d/__init__.py", "a/b/c/d/m.py", "a/b/x.py", "a/b/c/y.py"]
    idx = rc.Index(files, ("",))
    got = rc.edges_of(idx, "a/b/c/d/m.py", b"from ...x import f", set(files))
    assert "a/b/x.py" in got and "a/b/c/y.py" not in got
    got = rc.edges_of(idx, "a/b/c/__init__.py", b"from . import y", set(files))
    assert "a/b/c/y.py" in got


def test_string_edges_length_boundary():
    idx = rc.Index(["tool.py"], ("",))
    s = "tool.py " + "y" * 292
    assert len(s) == 300 and rc._string_edges(idx, s, {"tool.py"}) == {"tool.py"}
    assert rc._string_edges(idx, s + "y", {"tool.py"}) == set()


def test_path_strings_under_a_root_that_are_not_dotted():
    idx = rc.Index(["backend/sub/m.py"], ("", "backend"))
    src = b"p = 'sub/m.py'"
    assert rc.edges_of(idx, "x.py", src, {"backend/sub/m.py"}) == {"backend/sub/m.py"}


def test_path_tails_keep_a_leading_capital_x():
    assert rc.path_tails("Xtool.py") == ["Xtool.py"]


def test_code_lines_skip_every_comment_style():
    text = "/* a.py */\n * b.py\n<!-- c.py -->\n# d.py\n// e.py\nrun f.py\n"
    assert list(rc._code_lines(text)) == ["run f.py"]


def test_launcher_files_cover_every_shell_and_name():
    names = ["a.bash", "b.zsh", "c.command", "d.yaml", "Procfile", "e.plist", "f.txt"]
    assert rc.launcher_files(names) == names[:-1]


def test_launcher_roots_plain_python_bad_bytes_swift_paths_and_no_package(tmp_path):
    files = {"run.sh": "python3 tool.py\n", "w.swift": 'let p = "app/w.py"\n',
             "m.sh": "python -m svc.daemon\n", "tool.py": "", "app/w.py": "",
             "svc/__init__.py": "", "svc/daemon.py": ""}
    _write(tmp_path, files)
    (tmp_path / "bad.sh").write_bytes(b"\xff python3 tool.py\n")
    py = [f for f in files if f.endswith(".py")]
    roots = rc.launcher_roots(tmp_path, sorted(files) + ["bad.sh"], rc.Index(py, ("",)), set(py))
    assert roots["tool.py"] == {"launcher:run.sh", "launcher:bad.sh"}
    assert roots["app/w.py"] == {"launcher:w.swift"}
    assert "svc/__init__.py" not in roots


def test_runtime_log_with_bad_bytes(tmp_path):
    log = tmp_path / "boot.log"
    log.write_bytes(b"\xff\n1 import time: 5 | 5 | live\n")
    assert rc.runtime_modules([log]) == {"live"}


def test_propagate_reaches_from_the_first_source():
    assert rc.propagate({"a": {"b"}, "b": set()}, {"a": {"console:x"}}) == {
        "a": {"console:x"}, "b": {"console:x"}}


def test_git_helpers_fail_on_a_bad_ref(tmp_path):
    repo = _repo(tmp_path, {"a.py": ""})
    for call in (lambda: rc.tracked(repo, "nope"), lambda: rc.deleted_since(repo, "nope"),
                 lambda: rc.export_tree(repo, "nope", tmp_path / "x")):
        with pytest.raises(subprocess.CalledProcessError):
            call()


def test_tracked_at_a_ref_ignores_the_index(tmp_path):
    repo = _repo(tmp_path, {"a.py": ""})
    (repo / "b.py").write_text("")
    _git(repo, "add", "b.py")
    assert rc.tracked(repo) == ["a.py", "b.py"] and rc.tracked(repo, "HEAD") == ["a.py"]


MANY = dict(REPO_FILES, **{f"l{i}.sh": "python3 live.py\n" for i in range(4)},
            **{"zz.py": ""})


def test_guard_cli_default_base_output_and_runtime(tmp_path, capsys):
    repo = _repo(tmp_path, MANY)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert rc.main(["guard", "--repo", str(repo)]) == 0
    assert capsys.readouterr().out == "no .py file deleted since origin/main\n"
    (repo / "zz.py").unlink()
    (repo / "helper.py").unlink()
    assert rc.main(["guard", "--repo", str(repo)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "M  helper.py  roots: manual:__main__", "U  zz.py  roots: -"]
    log = tmp_path / "rt.log"
    log.write_text("1 import time: 5 | 5 | helper\n")
    assert rc.main(["guard", "--repo", str(repo), "--base", "HEAD",
                    "--runtime", str(log)]) == 1
    (repo / "live.py").unlink()
    rc.main(["guard", "--repo", str(repo), "--base", "HEAD"])
    assert ("L  live.py  roots: launcher:l0.sh, launcher:l1.sh, launcher:l2.sh"
            in capsys.readouterr().out.splitlines())


def test_map_orders_by_class_and_prints_sorted_counts(tmp_path, capsys):
    repo = _repo(tmp_path, MANY)
    log = tmp_path / "rt.log"
    log.write_text("1 import time: 5 | 5 | tool\n")
    out = tmp_path / "map.tsv"
    rc.main(["map", "--repo", str(repo), "--out", str(out), "--runtime", str(log)])
    rows = [l.split("\t") for l in out.read_text().splitlines()[1:]]
    assert [r[0] for r in rows] == ["R"] + ["L"] * 4 + ["M"] + ["U"] * 3 + ["T"]
    assert rows[-2][2] == "zz.py"
    live = next(r for r in rows if r[2] == "live.py")
    assert live[3] == "launcher:l0.sh,launcher:l1.sh,launcher:l2.sh"
    printed = capsys.readouterr().out
    assert printed.startswith('{"L": 4, "M": 1, "R": 1, "T": 1, "U": 3} -> ')


def test_map_writes_reach_map_tsv_by_default(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path / "r", REPO_FILES)
    monkeypatch.chdir(tmp_path)
    assert rc.main(["map", "--repo", str(repo)]) == 0
    assert (tmp_path / "reach_map.tsv").is_file()


def test_reach_help_and_module_entry(tmp_path, capsys):
    with pytest.raises(SystemExit):
        rc.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "What is used, from every entry point: the map deletions are judged by." in out
    assert " -X importtime logs or import-audit directories" in out and "XX" not in out
    assert " ".join(rc.__doc__.split("\n\n")[1].split()[:4]) not in out
    repo = _repo(tmp_path, REPO_FILES)
    (repo / "live.py").unlink()
    res = subprocess.run([sys.executable, "-m", "tools.dead_code.reach", "guard",
                          "--repo", str(repo), "--base", "HEAD"], cwd=rc.REPO,
                         capture_output=True, text=True, timeout=300)
    assert res.returncode == 1 and "STOP: 1" in res.stdout, res.stderr
