"""No test changes live state (``tests/hermetic_state.py``).

Every subject here is a folder under ``tmp_path`` standing in for a live
root -- never the checkout's or the home's own -- except the last tests,
which run ``tests/hermetic_probe`` in a pytest session of its own and see the
real guard refuse it.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tests import hermetic_state as hs
from tests.hermetic_state import Allowed, Guard, RepoStatePollutionError, Session

REPO = Path(__file__).resolve().parents[1]
#: The environment as the session declared it, before any test's own folders.
AT_IMPORT = dict(os.environ)

# One audit hook for this file (a hook cannot be removed): it hands each event
# to the guard the running test made, and to nothing between tests.
_ON: list = [None]
sys.addaudithook(lambda event, args: _ON[0].audit(event, args) if _ON[0] is not None else None)


@pytest.fixture
def live(tmp_path):
    """A stand-in live root with one file already in it."""
    root = tmp_path / "checkout" / ".jarvis"
    root.mkdir(parents=True)
    (root / "kept.txt").write_text("the operator's", encoding="utf-8")
    return root


@pytest.fixture
def on(live):
    """``on(...)`` -> a guard over the stand-in root, hearing real events."""
    def make(allowed=(), strict=True, roots=None):
        guard = Guard([os.path.realpath(str(r)) for r in (roots or [live])], allowed, strict=strict)
        _ON[0] = guard
        return guard
    yield make
    _ON[0] = None


# -- the mode --------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, want", [
    (None, hs.STRICT), ("", hs.STRICT), ("strict", hs.STRICT), ("off", hs.STRICT), ("0", hs.STRICT),
    ("report", hs.REPORT), ("  REPORT ", hs.REPORT),
])
def test_only_report_by_name_stops_the_guard_refusing(raw, want):
    env = {} if raw is None else {hs.MODE_ENV: raw}
    assert hs.mode(env) == want


def test_the_mode_is_read_from_the_environment_by_default(monkeypatch):
    monkeypatch.setenv(hs.MODE_ENV, "report")
    assert hs.mode() == hs.REPORT
    monkeypatch.delenv(hs.MODE_ENV)
    assert hs.mode() == hs.STRICT


# -- which calls change something ------------------------------------------------------------

@pytest.mark.parametrize("how", ["w", "a", "x", "r+", "wb", "ab", "rb+"])
def test_an_open_that_can_write_is_a_change(how):
    assert hs.changed_paths("open", ("f", how, 0)) == ("f",)


@pytest.mark.parametrize("how", ["r", "rb", "rt"])
def test_an_open_that_only_reads_is_not(how):
    assert hs.changed_paths("open", ("f", how, 0)) == ()


@pytest.mark.parametrize("flags", [os.O_WRONLY, os.O_RDWR, os.O_APPEND, os.O_CREAT, os.O_TRUNC,
                                   os.O_WRONLY | os.O_CREAT | os.O_TRUNC])
def test_a_descriptor_opened_to_write_is_a_change(flags):
    assert hs.changed_paths("open", ("f", None, flags)) == ("f",)


def test_a_descriptor_opened_to_read_is_not():
    assert hs.changed_paths("open", ("f", None, os.O_RDONLY)) == ()
    assert hs.changed_paths("open", ("f", None)) == ()


def test_a_database_is_a_change_unless_it_is_in_memory_or_read_only():
    assert hs.changed_paths("sqlite3.connect", ("/x/a.db",)) == ("/x/a.db",)
    assert hs.changed_paths("sqlite3.connect", (b"/x/a.db",)) == ("/x/a.db",)
    assert hs.changed_paths("sqlite3.connect", (Path("/x/a.db"),)) == ("/x/a.db",)
    assert hs.changed_paths("sqlite3.connect", ("file:/x/a.db?cache=shared",)) == ("/x/a.db",)
    assert hs.changed_paths("sqlite3.connect", (":memory:",)) == ()
    assert hs.changed_paths("sqlite3.connect", ("file:/x/a.db?mode=ro",)) == ()


def test_a_rename_changes_both_ends_and_a_link_only_the_new_name():
    assert hs.changed_paths("os.rename", ("a", "b", -1, -1)) == ("a", "b")
    assert hs.changed_paths("shutil.move", ("a", "b")) == ("a", "b")
    assert hs.changed_paths("os.symlink", ("target", "name", -1)) == ("name",)
    assert hs.changed_paths("os.link", ("target", "name", -1, -1)) == ("name",)
    assert hs.changed_paths("shutil.copyfile", ("from", "to")) == ("to",)
    assert hs.changed_paths("shutil.copytree", ("from", "to")) == ("to",)


@pytest.mark.parametrize("event", ["os.mkdir", "os.rmdir", "os.remove", "os.truncate", "os.chmod",
                                   "os.chown", "os.utime", "shutil.rmtree"])
def test_each_call_that_changes_one_path_names_it(event):
    assert hs.changed_paths(event, ("p", -1, -1, -1)) == ("p",)
    assert hs.changed_paths(event, ("p",)) == ("p",)


@pytest.mark.parametrize("event, args", [
    ("os.mkdir", ("x", 0o700, "FD")), ("os.rmdir", ("x", "FD")), ("os.remove", ("x", "FD")),
    ("os.chmod", ("x", 0o600, "FD")), ("os.chown", ("x", 0, 0, "FD")), ("os.utime", ("x", None, None, "FD")),
    ("os.symlink", ("target", "x", "FD")), ("os.link", ("target", "x", -1, "FD")),
    ("os.rename", ("x", "/abs/y", "FD", -1)),
])
def test_each_call_names_its_path_from_the_open_folder_it_was_given(event, args, tmp_path):
    folder = os.open(str(tmp_path), os.O_RDONLY)
    try:
        named = hs.changed_paths(event, tuple(folder if a == "FD" else a for a in args))
    finally:
        os.close(folder)
    assert os.path.realpath(named[0]) == os.path.realpath(str(tmp_path / "x"))
    assert named[1:] in ((), ("/abs/y",))


def test_what_is_not_a_change_or_cannot_be_read_names_nothing():
    assert hs.changed_paths("os.listdir", ("p",)) == ()
    assert hs.changed_paths("os.scandir", ("p",)) == ()
    assert hs.changed_paths("open", ()) == ()
    assert hs.changed_paths("os.rename", ("only-one",)) == ("only-one",)


# -- what can be redirected: the variables the code declares ---------------------------------

def test_a_default_given_as_the_reads_second_argument_is_paired_with_its_variable():
    assert hs.declared_state_paths('p = os.environ.get("JARVIS_A_PATH", ".jarvis/a.json")\n') == {
        "JARVIS_A_PATH": ".jarvis/a.json"}
    assert hs.declared_state_paths("p = Path(os.getenv('JARVIS_B_DIR', '.ouroboros/b'))\n") == {
        "JARVIS_B_DIR": ".ouroboros/b"}
    assert hs.declared_state_paths(
        'p = os.environ.get(\n    "JARVIS_C_PATH",\n    str(Path(".jarvis") / "c" / "d.db"),\n)\n'
    ) == {"JARVIS_C_PATH": ".jarvis/c/d.db"}
    assert hs.declared_state_paths('p = os.environ.get("JARVIS_D_PATH") or ".jarvis/d.json"') == {
        "JARVIS_D_PATH": ".jarvis/d.json"}
    assert hs.declared_state_paths('raw = os.environ.get("JARVIS_E_PATH")') == {}      # .jarvis nowhere: no fallback
    assert hs.declared_state_paths('raw = os.environ.get("JARVIS_E_PATH")  # .jarvis') == {}


def test_a_variable_and_default_held_in_module_constants_are_paired():
    source = (
        '_ENV_PATH = "JARVIS_REGISTRY_PATH"\n'
        '_ENV_PATH_OLD: str = "JARVIS_REGISTRY_PATH_OLD"\n'
        '_DEFAULT_PATH = ".jarvis/registry.bin"\n'
        '_DEFAULT_PATH_OLD: str = ".jarvis/old.bin"\n'
        "def _path():\n"
        "    return Path(os.environ.get(_ENV_PATH, _DEFAULT_PATH))\n"
        "def _old():\n"
        "    return Path(os.environ.get(_ENV_PATH_OLD, _DEFAULT_PATH_OLD))\n"
    )
    assert hs.declared_state_paths(source) == {
        "JARVIS_REGISTRY_PATH": ".jarvis/registry.bin", "JARVIS_REGISTRY_PATH_OLD": ".jarvis/old.bin"}


@pytest.mark.parametrize("body", [
    '    raw = os.environ.get("JARVIS_X_PATH", "").strip()\n    return Path(raw or _DEFAULT)\n',
    '    raw = (os.environ.get("JARVIS_X_PATH") or "").strip()\n    return Path(raw) if raw else Path(_DEFAULT)\n',
    '    raw = os.environ.get("JARVIS_X_PATH")\n    if raw:\n        return Path(raw)\n    return Path(_DEFAULT)\n',
    '    raw: str = os.environ.get("JARVIS_X_PATH", "")\n    # why\n\n    return raw or ".jarvis/x.jsonl"\n',
    '    raw = os.environ.get("JARVIS_X_PATH")\n    if raw:\n        return Path(raw)\n'
    '    return Path(".jarvis") / "x.jsonl"\n',
])
def test_a_fallback_of_the_name_the_read_was_assigned_to_is_paired(body):
    source = '_DEFAULT = ".jarvis/x.jsonl"\ndef path():\n' + body
    assert hs.declared_state_paths(source) == {"JARVIS_X_PATH": ".jarvis/x.jsonl"}


@pytest.mark.parametrize("default, want", [
    ('os.path.join(".jarvis", "audit.jsonl")', ".jarvis/audit.jsonl"),
    ('str(Path(".jarvis") / "a" / "b.db")', ".jarvis/a/b.db"),
    ('Path(".jarvis").resolve() / "m.jsonl"', ".jarvis/m.jsonl"),
    ('Path(".ouroboros").expanduser() / "s"', ".ouroboros/s"),
    ('Path(_BASE).resolve()', ".jarvis"),
    ('Path.cwd() / ".jarvis" / "lane.json"', ".jarvis/lane.json"),
    ('".jarvis"', ".jarvis"),
])
def test_a_default_is_read_through_the_calls_and_joins_it_is_written_with(default, want):
    as_argument = f'_BASE = ".jarvis"\ndef f():\n    return os.environ.get("JARVIS_T_PATH", {default})\n'
    assert hs.declared_state_paths(as_argument) == {"JARVIS_T_PATH": want}
    as_fallback = (f'_BASE = ".jarvis"\ndef f():\n    raw = os.environ.get("JARVIS_T_PATH")\n'
                   f'    if raw:\n        return Path(raw)\n    return {default}\n')
    assert hs.declared_state_paths(as_fallback) == {"JARVIS_T_PATH": want}


@pytest.mark.parametrize("branch", [
    "    if not raw:\n        return Path(_D)\n    return Path(raw)\n",
    "    if raw.strip():\n        return Path(raw).expanduser().resolve()\n    return Path(_D).resolve()\n",
    "    if raw:\n        try:\n            return Path(raw).expanduser()\n        except Exception:\n"
    "            pass\n    return Path(_D)\n",
])
def test_a_branch_on_whether_the_name_is_set_ties_the_default_it_returns(branch):
    source = '_D = ".jarvis/x.jsonl"\ndef path():\n    raw = os.environ.get("JARVIS_X_PATH", "")\n' + branch
    assert hs.declared_state_paths(source) == {"JARVIS_X_PATH": ".jarvis/x.jsonl"}


@pytest.mark.parametrize("branch", [
    "    if raw in _TRUTHY:\n        return None\n    return Path(_D)\n",          # a switch
    '    if raw == "1":\n        return None\n    return Path(_D)\n',
    "    if other:\n        return Path(other)\n    return Path(_D)\n",          # another name's branch
    "    if raw:\n        return Path(raw)\n    return Path(_ELSEWHERE)\n",       # a default that is not live state
    "    if raw:\n        return Path(raw)\n    return Path(_UNKNOWN)\n",
])
def test_a_branch_that_does_not_ask_whether_the_name_is_set_ties_nothing(branch):
    source = ('_D = ".jarvis/x.jsonl"\n_ELSEWHERE = "/var/log/x.jsonl"\ndef path():\n'
              '    raw = os.environ.get("JARVIS_X_ENABLED", "")\n' + branch)
    assert hs.declared_state_paths(source) == {}


@pytest.mark.parametrize("join", [
    'Path(root) / ".ouroboros" / "c.jsonl"', 'os.path.join(root, ".ouroboros")', 'root / "other.jsonl"',
    'os.path.join(root, ".ouroboros", "c.jsonl")', 'Path(root) / ".ouroboros/c.jsonl"',
])
def test_a_root_the_default_is_built_under_is_not_the_default(join):
    """local_trajectory_sink.corpus_path: JARVIS_PROJECT_ROOT, when set, is
    the folder the corpus is joined under. Paired with the corpus default it
    became a FILE path in every test, and every reader of the project root
    (the audit-drift locator, 15 tests) resolved nothing."""
    source = ('def corpus_path():\n    root = (os.environ.get("JARVIS_PROJECT_ROOT", "") or "").strip()\n'
              f'    if root:\n        return {join}\n'
              '    return state_dirs.checkout_path(Path(".ouroboros") / "c.jsonl")\n')
    assert hs.declared_state_paths(source) == {}


_FOLDER_READ = 'def path():\n    d = (os.environ.get("JARVIS_T_DIR", "") or "").strip()\n'


@pytest.mark.parametrize("branch, want", [
    ('    if d:\n        return Path(d) / "f.json"\n    return Path(".jarvis") / "x" / "f.json"\n', ".jarvis/x"),
    ('    if d:\n        return os.path.join(d, "a", "f.db")\n    return Path(".jarvis/x/a/f.db")\n', ".jarvis/x"),
    ('    if not d:\n        return Path(".ouroboros/s/f")\n    return d / "f"\n', ".ouroboros/s"),
    ('    return Path(d) / "a/f.json" if d else Path(".jarvis") / "a" / "f.json"\n', ".jarvis"),
    ('    if d:\n        return Path(d) / "x/"\n    return Path(".jarvis/d/x")\n', ".jarvis/d"),
])
def test_a_variable_the_code_joins_the_paths_end_onto_names_the_folder_above_it(branch, want):
    """``Path(d) / "f.json"`` beside ``.jarvis/x/f.json``: the variable is the
    folder, and it is redirected as one (left unpaired, a test that does not
    set it would write the live ``.jarvis/x``)."""
    assert hs.declared_state_paths(_FOLDER_READ + branch) == {"JARVIS_T_DIR": want}


@pytest.mark.parametrize("branch", [
    '    if d:\n        return Path(d) / "other.json"\n    return Path(".jarvis/x/f.json")\n',          # not its end
    '    if d:\n        return Path(d) / "x" / "f.json" / "deeper"\n    return Path(".jarvis/x/f.json")\n',
    '    if d:\n        return Path(d) / leaf\n    return Path(".jarvis/x/f.json")\n',                   # not a literal
    '    if d:\n        return Path(d) / "f.json" / leaf\n    return Path(".jarvis/x/f.json")\n',        # more follows
    '    if d:\n        return os.path.join(d, "f.json", leaf)\n    return Path(".jarvis/x/f.json")\n',
    '    if d:\n        return Path(d) / ".jarvis" / "x" / "f.json"\n    return Path(".jarvis/x/f.json")\n',   # nothing is left
])
def test_a_join_that_does_not_end_the_fallback_or_leaves_nothing_pairs_nothing(branch):
    assert hs.declared_state_paths(_FOLDER_READ + branch) == {}


def test_a_name_passed_on_but_never_joined_onto_keeps_the_whole_fallback():
    source = _FOLDER_READ + '    if d:\n        return open(d, "r")\n    return Path(".jarvis/x/f.json")\n'
    assert hs.declared_state_paths(source) == {"JARVIS_T_DIR": ".jarvis/x/f.json"}


def test_a_folder_fallback_written_with_a_closing_slash_loses_only_the_joined_part():
    source = _FOLDER_READ + '    if d:\n        return Path(d) / "cache"\n    return Path(".jarvis/x/cache/")\n'
    assert hs.declared_state_paths(source) == {"JARVIS_T_DIR": ".jarvis/x"}


def test_only_the_lines_after_the_read_are_looked_at():
    """A read on the file's last line has nothing after it: what came BEFORE it is not its fallback."""
    source = 'earlier = raw or ".jarvis/before"\nraw = os.environ.get("JARVIS_X_PATH")'
    assert hs.declared_state_paths(source) == {}


def test_the_folder_above_is_redirected_under_its_own_state_folder():
    assert hs.kept_tail(".jarvis/x") == Path(".jarvis/x")


def test_the_real_tree_pairs_the_same_variables_as_before_the_folder_rule():
    """No variable in the tree is of the folder-above shape today: the rule
    changes nothing there, and the checkout's root is still left alone."""
    root = Path(__file__).resolve().parents[1]
    found = hs.scanned_state_defaults(root, ("backend/core/ouroboros",), {})
    assert "JARVIS_PROJECT_ROOT" not in found
    assert all(any(step in hs.REPO_STATE for step in Path(default).parts) for default in found.values())


def test_a_switch_read_beside_a_path_is_never_taken_for_one():
    source = (
        '_ENV_ON = "JARVIS_CAPTURE_ENABLED"\n'
        '_ENV_ON_PATH = "JARVIS_CAPTURE_PATH"\n'
        '_DEFAULT_CAPTURE_PATH = ".jarvis/captured.jsonl"\n'
        "def on():\n"
        '    raw = os.environ.get(_ENV_ON, "").strip().lower()\n'
        "    return raw in _TRUTHY\n"
        "\n\n"
        "def path():\n"
        '    raw = os.environ.get(_ENV_ON_PATH, "").strip()\n'
        "    return Path(raw) if raw else Path(_DEFAULT_CAPTURE_PATH)\n"
    )
    assert hs.declared_state_paths(source) == {"JARVIS_CAPTURE_PATH": ".jarvis/captured.jsonl"}
    near = ('def f():\n    on = os.environ.get("JARVIS_Y_ENABLED", "1")\n'
            '    other = Path(".jarvis") / "y.json"\n    return on, other or ".jarvis/y.json"\n')
    assert hs.declared_state_paths(near) == {}


def test_what_is_not_state_or_not_declared_is_left_out():
    assert hs.declared_state_paths('x = os.environ.get("JARVIS_MODEL", "qwen")\n') == {}
    assert hs.declared_state_paths('x = os.environ.get("JARVIS_BUNDLE", "com.jarvis.app")  # .jarvis\n') == {}
    assert hs.declared_state_paths('x = os.environ.get("OTHER_PATH", ".jarvis/x")\n') == {}
    assert hs.declared_state_paths('x = os.environ.get(_UNKNOWN, ".jarvis/x")\n') == {}
    assert hs.declared_state_paths('x = os.environ.get("JARVIS_Z_PATH", _UNKNOWN)  # .jarvis\n') == {}
    assert hs.declared_state_paths('x = os.environ.get("JARVIS_Z_PATH", Path(_UNKNOWN) / "z.json")  # .jarvis\n') == {}
    assert hs.declared_state_paths('x = os.environ.get("JARVIS_Z_PATH", ".jarvis/z")\n'.replace(".jarvis", ".other")) == {}
    assert hs.declared_state_paths("") == {}
    # a fallback more than a few lines on, or assigned to nothing, is not tied to the read
    far = 'def f():\n    raw = os.environ.get("JARVIS_Q_PATH")\n' + "    pass\n" * 8 + '    return raw or ".jarvis/q"\n'
    assert hs.declared_state_paths(far) == {}
    assert hs.declared_state_paths('def f():\n    use(os.environ.get("JARVIS_Q_PATH"))\n    return raw or ".jarvis/q"\n') == {}


def test_the_first_default_a_variable_is_given_is_the_one_kept():
    source = ('a = os.environ.get("JARVIS_A_PATH", ".jarvis/first")\n'
              'b = os.environ.get("JARVIS_A_PATH", ".jarvis/second")\n'
              'c = os.getenv("JARVIS_C_PATH", ".jarvis/c")\n')
    assert hs.declared_state_paths(source) == {"JARVIS_A_PATH": ".jarvis/first", "JARVIS_C_PATH": ".jarvis/c"}


def test_the_tree_declares_the_variables_that_leaked():
    """The files whose default paths reached the checkout on 2026-12-03, read as they are."""
    governance = REPO / "backend" / "core" / "ouroboros" / "governance"
    found: dict = {}
    for name in ("adversarial_reviewer_service.py", "observability_registry.py",
                 "semantic_quality_observer.py", "metrics_history.py"):
        found.update(hs.declared_state_paths((governance / name).read_text(encoding="utf-8")))
    assert found["JARVIS_ADVERSARIAL_REVIEWER_AUDIT_PATH"] == ".jarvis/adversarial_review_audit.jsonl"
    assert found["JARVIS_OBSERVABILITY_REGISTRY_PATH"] == ".jarvis/observability_registry.bin"
    assert found["JARVIS_SEMANTIC_QUALITY_PATH"] == ".ouroboros/semantic_quality.jsonl"
    assert found["JARVIS_METRICS_HISTORY_PATH"] == ".jarvis/metrics_history.jsonl"
    assert not [v for v in found if v.endswith("_ENABLED")]


# -- the live roots --------------------------------------------------------------------------

def test_the_live_roots_are_the_checkouts_two_folders_and_the_homes(tmp_path):
    roots = hs.live_roots(tmp_path / "wt", home=tmp_path / "home", main_checkout=tmp_path / "main")
    real = os.path.realpath(str(tmp_path))
    assert roots == (f"{real}/wt/.jarvis", f"{real}/wt/.ouroboros", f"{real}/main/.jarvis",
                     f"{real}/main/.ouroboros", f"{real}/home/.jarvis")
    assert hs.live_roots(tmp_path / "wt", home=tmp_path / "home") == (
        f"{real}/wt/.jarvis", f"{real}/wt/.ouroboros", f"{real}/home/.jarvis")
    assert hs.live_roots(tmp_path / "wt")[-1] == os.path.realpath(str(Path.home() / ".jarvis"))
    # a checkout that is its own main is named once
    assert len(hs.live_roots(tmp_path / "wt", home=tmp_path / "home", main_checkout=tmp_path / "wt")) == 3


def _git(where, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                    *args], cwd=str(where), check=True, capture_output=True, timeout=120)


def test_a_worktree_names_the_checkout_it_belongs_to(tmp_path):
    main, worktree = tmp_path / "main", tmp_path / "wt"
    main.mkdir()
    _git(main, "init", "-q")
    _git(main, "commit", "-q", "--allow-empty", "-m", "first")
    _git(main, "worktree", "add", "-q", str(worktree))
    assert hs.main_checkout_of(worktree) == main.resolve()
    assert hs.main_checkout_of(main) is None            # it is the main checkout
    assert hs.main_checkout_of(tmp_path) is None        # not a checkout at all
    assert hs.main_checkout_of(tmp_path / "absent") is None


# -- in this process: refused before it happens ---------------------------------------------

def test_a_write_to_a_live_root_is_refused_names_the_path_and_writes_nothing(live, on):
    guard = on()
    target = live / "new.txt"
    with pytest.raises(RepoStatePollutionError) as refusal:
        target.write_text("leak", encoding="utf-8")
    assert os.path.realpath(str(target)) in str(refusal.value) and "(open)" in str(refusal.value)
    assert not target.exists()
    assert [(v.path, v.event) for v in guard.violations] == [(os.path.realpath(str(target)), "open")]


def test_the_refusal_is_a_permission_error_to_the_code_under_test(live, on):
    on()
    with pytest.raises(PermissionError):
        open(live / "new.txt", "a").close()
    assert issubclass(RepoStatePollutionError, OSError)


def test_reading_and_listing_a_live_root_is_never_refused(live, on):
    guard = on()
    assert (live / "kept.txt").read_text(encoding="utf-8") == "the operator's"
    assert os.listdir(live) == ["kept.txt"]
    assert os.stat(live / "kept.txt").st_size > 0
    with sqlite3.connect(":memory:") as db:
        db.execute("select 1")
    assert guard.violations == []


def test_a_write_outside_every_live_root_is_untouched(live, on, tmp_path):
    guard = on()
    (tmp_path / "mine.txt").write_text("fine", encoding="utf-8")
    (tmp_path / "checkout" / ".jarvis-not").mkdir()          # a sibling whose name only starts the same
    (tmp_path / "checkout" / ".jarvis-not" / "x").write_text("fine", encoding="utf-8")
    assert guard.violations == []


def test_every_live_root_is_guarded_and_nothing_else(live, on, tmp_path):
    home = tmp_path / "home" / ".jarvis"
    home.mkdir(parents=True)
    guard = on(roots=[live, home])
    with pytest.raises(RepoStatePollutionError):
        (live / "one.txt").write_text("leak", encoding="utf-8")
    with pytest.raises(RepoStatePollutionError):
        (home / "two.txt").write_text("leak", encoding="utf-8")
    (tmp_path / "home" / "mine.txt").write_text("fine", encoding="utf-8")
    assert [Path(v.path).name for v in guard.violations] == ["one.txt", "two.txt"]


def test_a_path_relative_to_the_working_folder_is_refused(live, on, monkeypatch):
    guard = on()
    monkeypatch.chdir(live)
    assert guard.judge("open", ("", "w", 0)) is None         # no path at all is not the working folder
    assert guard.judge("open", (7, "w", 0)) is None          # nor is a descriptor
    monkeypatch.chdir(live.parent)
    with pytest.raises(RepoStatePollutionError):
        Path(".jarvis/relative.txt").write_text("leak", encoding="utf-8")
    with pytest.raises(RepoStatePollutionError):
        open(".jarvis/../.jarvis/dotted.txt", "w")
    assert sorted(os.listdir(live)) == ["kept.txt"]


def test_a_path_through_a_link_is_refused(live, on, tmp_path):
    link = tmp_path / "elsewhere"
    link.symlink_to(live, target_is_directory=True)
    file_link = tmp_path / "kept-link"
    file_link.symlink_to(live / "kept.txt")
    on()
    with pytest.raises(RepoStatePollutionError):
        (link / "through.txt").write_text("leak", encoding="utf-8")
    with pytest.raises(RepoStatePollutionError):
        file_link.write_text("overwritten", encoding="utf-8")
    assert sorted(os.listdir(live)) == ["kept.txt"]
    assert (live / "kept.txt").read_text(encoding="utf-8") == "the operator's"


def test_a_link_made_into_a_live_root_is_refused(live, on, tmp_path):
    on()
    with pytest.raises(RepoStatePollutionError):
        os.symlink(str(tmp_path), str(live / "link"))
    with pytest.raises(RepoStatePollutionError):
        os.link(str(tmp_path / "checkout"), str(live / "hard"))
    assert sorted(os.listdir(live)) == ["kept.txt"]


def test_making_folders_is_refused_at_the_first_live_one(live, on):
    guard = on()
    with pytest.raises(RepoStatePollutionError):
        os.makedirs(live / "a" / "b" / "c")
    with pytest.raises(RepoStatePollutionError):
        (live / "one").mkdir()
    assert sorted(os.listdir(live)) == ["kept.txt"]
    assert {v.event for v in guard.violations} == {"os.mkdir"}


def test_a_live_root_that_is_absent_cannot_be_made(tmp_path, on):
    absent = tmp_path / "fresh" / ".ouroboros"
    (tmp_path / "fresh").mkdir()
    on(roots=[absent])
    with pytest.raises(RepoStatePollutionError):
        os.makedirs(absent / "sessions")
    assert not absent.exists()


def test_deleting_a_live_file_is_refused_and_it_stays(live, on):
    (live / "folder").mkdir()
    (live / "folder" / "inner.txt").write_text("x", encoding="utf-8")
    on()
    with pytest.raises(RepoStatePollutionError):
        os.remove(live / "kept.txt")
    with pytest.raises(RepoStatePollutionError):
        (live / "kept.txt").unlink()
    with pytest.raises(RepoStatePollutionError):
        os.rmdir(live / "folder")
    with pytest.raises(RepoStatePollutionError):
        shutil.rmtree(live / "folder")
    with pytest.raises(RepoStatePollutionError):
        os.truncate(live / "kept.txt", 0)
    assert (live / "kept.txt").read_text(encoding="utf-8") == "the operator's"
    assert (live / "folder" / "inner.txt").exists()


def test_moving_into_or_out_of_a_live_root_is_refused(live, on, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("staged", encoding="utf-8")
    on()
    with pytest.raises(RepoStatePollutionError):
        os.replace(outside, live / "kept.txt")              # the atomic-write idiom
    with pytest.raises(RepoStatePollutionError):
        os.rename(live / "kept.txt", tmp_path / "taken.txt")
    with pytest.raises(RepoStatePollutionError):
        shutil.copyfile(outside, live / "copy.txt")
    assert (live / "kept.txt").read_text(encoding="utf-8") == "the operator's"
    assert outside.read_text(encoding="utf-8") == "staged"
    assert sorted(os.listdir(live)) == ["kept.txt"]


def test_a_descriptor_and_a_database_are_refused(live, on):
    on()
    with pytest.raises(RepoStatePollutionError):
        os.open(str(live / "fd.bin"), os.O_WRONLY | os.O_CREAT, 0o600)
    with pytest.raises(RepoStatePollutionError):
        sqlite3.connect(str(live / "state.db"))
    fd = os.open(str(live / "kept.txt"), os.O_RDONLY)       # reading by descriptor is not
    os.close(fd)
    assert sorted(os.listdir(live)) == ["kept.txt"]


def test_changing_a_live_files_mode_or_times_is_refused(live, on):
    before = os.stat(live / "kept.txt")
    on()
    with pytest.raises(RepoStatePollutionError):
        os.chmod(live / "kept.txt", 0o600)
    with pytest.raises(RepoStatePollutionError):
        os.utime(live / "kept.txt", (1, 1))
    after = os.stat(live / "kept.txt")
    assert (after.st_mode, after.st_mtime_ns) == (before.st_mode, before.st_mtime_ns)


def test_a_path_taken_from_an_open_folder_is_judged_where_it_really_is(live, on, tmp_path, monkeypatch):
    """``shutil.rmtree`` removes each entry by its bare name from an open
    folder: cleaning a test's own ``project/.jarvis`` named ".jarvis" while
    the working folder was the checkout, and was refused as the checkout's."""
    mine = tmp_path / "project"
    (mine / ".jarvis" / "inner").mkdir(parents=True)
    (mine / ".jarvis" / "inner" / "f.txt").write_text("x", encoding="utf-8")
    guard = on()
    monkeypatch.chdir(live.parent)                           # a bare ".jarvis" from here IS the live root
    shutil.rmtree(mine)
    own = os.open(str(tmp_path), os.O_RDONLY)
    held = os.open(str(live), os.O_RDONLY)
    try:
        os.mkdir(".jarvis", dir_fd=own)                      # the test's own folder, by descriptor
        os.rename(".jarvis", "renamed", src_dir_fd=own, dst_dir_fd=own)
        assert guard.violations == [] and not mine.exists() and (tmp_path / "renamed").is_dir()
        with pytest.raises(RepoStatePollutionError):
            os.remove("kept.txt", dir_fd=held)               # the live root, by descriptor
        with pytest.raises(RepoStatePollutionError):
            os.mkdir("made", dir_fd=held)
        with pytest.raises(RepoStatePollutionError):
            os.rename("renamed", "taken", src_dir_fd=own, dst_dir_fd=held)
    finally:
        os.close(own)
        os.close(held)
    assert sorted(os.listdir(live)) == ["kept.txt"]
    assert hs.changed_paths("os.rmdir", ("x", 10 ** 6)) == ()             # a folder that cannot be named
    assert hs.changed_paths("os.rmdir", ("/abs/x", 10 ** 6)) == ("/abs/x",)


# -- what is allowed, and only that ----------------------------------------------------------

def test_an_allowed_place_may_be_written_and_nothing_beside_it(live, on):
    (live / "shared").mkdir()
    guard = on(allowed=[Allowed(str(live / "shared"), "shared by design")])
    (live / "shared" / "product.bin").write_bytes(b"built")
    (live / "shared" / "deep").mkdir()
    with pytest.raises(RepoStatePollutionError):
        (live / "shared-not" ).mkdir()                       # a sibling whose name only starts the same
    with pytest.raises(RepoStatePollutionError):
        (live / "other.txt").write_text("leak", encoding="utf-8")
    assert sorted(os.listdir(live)) == ["kept.txt", "shared"]
    assert len(guard.violations) == 2


def test_a_place_allowed_to_another_process_is_still_refused_to_this_one(live, on):
    (live / "grants").mkdir()
    on(allowed=[Allowed(str(live / "grants"), "the operator's CLI", external_only=True)])
    with pytest.raises(RepoStatePollutionError):
        (live / "grants" / "grants.jsonl").write_text("forged", encoding="utf-8")
    assert os.listdir(live / "grants") == []


def test_an_allowed_place_reached_through_a_link_is_allowed(live, on, tmp_path):
    (live / "shared").mkdir()
    link = tmp_path / "to-shared"
    link.symlink_to(live / "shared", target_is_directory=True)
    guard = on(allowed=[Allowed(str(link), "named by its link")])
    (live / "shared" / "a.bin").write_bytes(b"1")
    assert guard.violations == []


def test_a_place_allowed_to_one_source_file_is_refused_to_every_other(live, on, tmp_path):
    writer = tmp_path / "the_writer.py"
    writer.write_text("def write(path):\n    path.write_text('by the writer')\n", encoding="utf-8")
    scope: dict = {}
    exec(compile(writer.read_text(encoding="utf-8"), str(writer), "exec"), scope)
    guard = on(allowed=[Allowed(str(live), "its own report", by=str(writer))])
    scope["write"](live / "report.json")
    assert (live / "report.json").read_text(encoding="utf-8") == "by the writer"
    with pytest.raises(RepoStatePollutionError):
        (live / "report.json").write_text("by a test", encoding="utf-8")
    assert (live / "report.json").read_text(encoding="utf-8") == "by the writer"
    assert len(guard.violations) == 1
    # and to another process not at all: it cannot be asked who is calling
    before = hs.snapshot([str(live)], depth=1, limit=100)
    _child(WRITE, str(live / "other.json"), "x")
    assert hs.changed(before, hs.snapshot([str(live)], depth=1, limit=100), guard.allowed) == [str(live / "other.json")]


# -- reporting only, and switching off -------------------------------------------------------

def test_report_mode_lets_the_write_happen_and_records_who(live, on):
    guard = on(strict=False)
    guard.current = "tests/x.py::test_leaks"
    (live / "seen.txt").write_text("recorded", encoding="utf-8")
    assert (live / "seen.txt").exists()
    [seen] = guard.violations
    assert (seen.path, seen.event, seen.test) == (os.path.realpath(str(live / "seen.txt")), "open",
                                                  "tests/x.py::test_leaks")
    assert "tests/x.py::test_leaks" in seen.said() and seen.path in seen.said() and "(open)" in seen.said()
    assert "test_hermetic_state.py" in seen.where and "test_report_mode" in seen.where
    assert "hermetic_state.py:" not in seen.where.replace("test_hermetic_state.py:", "")


def test_a_change_outside_any_test_says_so(live, on):
    guard = on(strict=False)
    (live / "early.txt").write_text("at import", encoding="utf-8")
    assert "outside any test" in guard.violations[0].said()


def test_a_disarmed_guard_hears_nothing(live, on):
    guard = on()
    guard.armed = False
    (live / "quiet.txt").write_text("unguarded", encoding="utf-8")
    assert guard.violations == []
    guard.armed = True
    with pytest.raises(RepoStatePollutionError):
        (live / "loud.txt").write_text("guarded", encoding="utf-8")


def test_violations_since_a_mark_are_only_the_later_ones(live, on):
    guard = on(strict=False)
    (live / "one.txt").write_text("1", encoding="utf-8")
    mark = len(guard.violations)
    (live / "two.txt").write_text("2", encoding="utf-8")
    assert [Path(v.path).name for v in guard.since(mark)] == ["two.txt"]
    assert [Path(v.path).name for v in guard.since(0)] == ["one.txt", "two.txt"]


def test_installing_twice_adds_one_hook(live, monkeypatch):
    added = []
    monkeypatch.setattr(sys, "addaudithook", added.append)
    guard = Guard([str(live)])
    assert guard.install() is guard and guard.install() is guard
    assert added == [guard.audit]


# -- another process: seen by comparing ------------------------------------------------------

def _child(code: str, *args: str) -> None:
    subprocess.run([sys.executable, "-c", code, *args], check=True, timeout=120)


WRITE = "import sys, pathlib; p = pathlib.Path(sys.argv[1]); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(sys.argv[2])"


def test_a_snapshot_sees_what_is_added_removed_and_modified(live):
    (live / "gone.txt").write_text("x", encoding="utf-8")
    before = hs.snapshot([str(live)], depth=2, limit=100)
    assert before.covered == 2 and before.entries[str(live)][2:] == (True, 0)
    assert before.entries[str(live / "kept.txt")][1:] == (14, False, 1)
    assert hs.changed(before, hs.snapshot([str(live)], depth=2, limit=100)) == []
    _child(WRITE, str(live / "added.txt"), "new")
    _child(WRITE, str(live / "kept.txt"), "the operator's, edited")
    _child("import os, sys; os.remove(sys.argv[1])", str(live / "gone.txt"))
    after = hs.snapshot([str(live)], depth=2, limit=100)
    assert hs.changed(before, after) == [str(live / "added.txt"), str(live / "gone.txt"), str(live / "kept.txt")]


def test_a_change_below_the_depth_asked_for_shows_as_its_folder(live):
    (live / "a" / "b").mkdir(parents=True)
    before = hs.snapshot([str(live)], depth=1, limit=100)
    assert str(live / "a" / "b") not in before.entries
    _child(WRITE, str(live / "a" / "deep.txt"), "x")
    assert hs.changed(before, hs.snapshot([str(live)], depth=1, limit=100)) == [str(live / "a")]


def test_a_root_that_appears_or_goes_is_a_change(tmp_path):
    root = tmp_path / ".ouroboros"
    before = hs.snapshot([str(root)], depth=2, limit=100)
    assert before.entries == {} and before.covered == 2
    _child(WRITE, str(root / "sessions" / "s.json"), "{}")
    after = hs.snapshot([str(root)], depth=2, limit=100)
    assert hs.changed(before, after) == [str(root / "sessions" / "s.json")]
    assert hs.changed(after, before) == [str(root / "sessions" / "s.json")]


def test_a_level_past_the_limit_is_left_out_whole_and_never_reads_as_a_change(live):
    for i in range(6):
        (live / f"f{i}.txt").write_text("x", encoding="utf-8")
    cut = hs.snapshot([str(live)], depth=1, limit=7)       # the root and 7 entries: one too many
    assert cut.covered == 0 and list(cut.entries) == [str(live)]
    whole = hs.snapshot([str(live)], depth=1, limit=8)
    assert whole.covered == 1 and len(whole.entries) == 8
    assert hs.changed(cut, whole) == [] and hs.changed(whole, cut) == []
    none = hs.snapshot([str(live)], depth=1, limit=0)
    assert none.covered == -1 and none.entries == {}
    assert hs.changed(none, whole) == []


def test_a_link_is_recorded_as_itself_not_followed(live, tmp_path):
    big = tmp_path / "big"
    big.mkdir()
    (big / "inside.txt").write_text("x", encoding="utf-8")
    (live / "link").symlink_to(big, target_is_directory=True)
    seen = hs.snapshot([str(live)], depth=3, limit=100)
    assert seen.entries[str(live / "link")][2] is False
    assert str(live / "link" / "inside.txt") not in seen.entries


def test_an_allowed_place_and_the_folders_above_it_are_not_changes(live):
    (live / "grants").mkdir()
    allowed = [Allowed(str(live / "grants"), "the operator's CLI", external_only=True)]
    before = hs.snapshot([str(live)], depth=2, limit=100)
    _child(WRITE, str(live / "grants" / "grants.jsonl"), "{}")
    after = hs.snapshot([str(live)], depth=2, limit=100)
    assert hs.changed(before, after, allowed) == []
    assert hs.changed(before, after) == [str(live / "grants" / "grants.jsonl")]
    _child(WRITE, str(live / "grants-not" / "x"), "{}")     # a sibling whose name only starts the same
    assert hs.changed(before, hs.snapshot([str(live)], depth=2, limit=100), allowed) == [str(live / "grants-not" / "x")]


# -- a session: which test, and what fails ---------------------------------------------------

@pytest.fixture
def session(live, on):
    def make(strict=True, allowed=()):
        guard = on(allowed=allowed, strict=strict)
        return Session(guard, [os.path.realpath(str(live))], allowed, test_depth=2, session_depth=3, limit=1000)
    return make


def test_a_test_that_changes_nothing_ends_quietly(session, tmp_path):
    watch = session()
    began = watch.begin("t::clean")
    assert watch.guard.current == "t::clean"
    (tmp_path / "mine.txt").write_text("fine", encoding="utf-8")
    watch.end("t::clean", began)
    assert watch.guard.current == ""
    assert watch.finish() == [] and watch.lines() == []


def test_a_test_whose_code_swallowed_the_refusal_still_fails_by_name(session, live):
    watch = session()
    began = watch.begin("t::swallows")
    for _ in range(2):                                       # the same write twice is said once
        try:
            (live / "leak.txt").write_text("leak", encoding="utf-8")
        except OSError:
            pass
    with pytest.raises(RepoStatePollutionError) as failure:
        watch.end("t::swallows", began)
    real = os.path.realpath(str(live / "leak.txt"))
    assert str(failure.value).count(real) == 1 and "t::swallows" in str(failure.value)
    assert watch.finish() == []                              # owned by its test, not the session
    assert watch.lines()[0] == f"{real} (open) by t::swallows" and len(watch.lines()) == 2
    assert "test_hermetic_state.py" in watch.lines()[1]      # ...and where in the code it came from


def test_only_the_test_that_did_it_fails(session, live):
    watch = session()
    began = watch.begin("t::first")
    with pytest.raises(RepoStatePollutionError):
        (live / "leak.txt").write_text("leak", encoding="utf-8")
    with pytest.raises(RepoStatePollutionError):
        watch.end("t::first", began)
    began = watch.begin("t::second")
    watch.end("t::second", began)                            # nothing of its own: passes


def test_a_test_that_changed_live_state_through_a_child_fails_by_path(session, live):
    watch = session()
    began = watch.begin("t::spawns")
    _child(WRITE, str(live / "by-child.txt"), "leak")
    with pytest.raises(RepoStatePollutionError) as failure:
        watch.end("t::spawns", began)
    real = os.path.realpath(str(live / "by-child.txt"))
    assert f"{real} (changed by a process it started)" in str(failure.value)
    assert watch.outside == [(real, "t::spawns")]
    assert watch.finish() == []                              # already that test's
    assert watch.lines() == [f"{real} (changed by another process) during t::spawns"]


def test_what_this_process_wrote_where_one_file_may_is_not_taken_for_another_process(live, on, tmp_path):
    """Importing a tracked example plugin writes its bytecode four levels
    down; the session then read the new folder as another process's doing."""
    writer = tmp_path / "the_writer.py"
    writer.write_text("def write(path):\n    path.parent.mkdir(parents=True)\n    path.write_text('x')\n", encoding="utf-8")
    scope: dict = {}
    exec(compile(writer.read_text(encoding="utf-8"), str(writer), "exec"), scope)
    allowed = [Allowed(str(live / "plugins"), "its bytecode", by=str(writer))]
    guard = on(allowed=allowed)
    watch = Session(guard, [os.path.realpath(str(live))], allowed, test_depth=2, session_depth=4, limit=1000)
    began = watch.begin("t::imports")
    scope["write"](live / "plugins" / "greet" / "__pycache__" / "cmd.pyc")
    watch.end("t::imports", began)                          # its own, allowed write: quiet
    assert watch.finish() == [] and watch.outside == []
    _child(WRITE, str(live / "plugins" / "other" / "x.pyc"), "x")       # another process there is still seen
    assert watch.finish() == [f"{os.path.realpath(str(live))}/plugins/other/x.pyc (changed by another process, during no test)"]


def test_another_process_writing_an_allowed_place_fails_no_test(session, live):
    (live / "grants").mkdir()
    watch = session(allowed=[Allowed(str(live / "grants"), "the operator's CLI", external_only=True)])
    began = watch.begin("t::bystander")
    _child(WRITE, str(live / "grants" / "grants.jsonl"), "{}")
    watch.end("t::bystander", began)
    assert watch.finish() == [] and watch.outside == []


def test_reporting_only_a_session_records_and_fails_nothing(session, live):
    watch = session(strict=False)
    began = watch.begin("t::reported")
    (live / "in-process.txt").write_text("x", encoding="utf-8")
    _child(WRITE, str(live / "by-child.txt"), "x")
    watch.end("t::reported", began)
    real = os.path.realpath(str(live))
    assert watch.outside == [(f"{real}/by-child.txt", "t::reported")]      # its own write is not counted twice
    (live / "between-tests.txt").write_text("x", encoding="utf-8")          # and one no test owns
    assert watch.finish() == []                                             # fails nothing...
    assert [line for line in watch.lines() if not line.startswith("    ")] == [        # ...and is all named
        f"{real}/in-process.txt (open) by t::reported",
        f"{real}/between-tests.txt (open) by outside any test (import or collection)",
        f"{real}/by-child.txt (changed by another process) during t::reported",
    ]


def test_a_change_no_test_owns_is_the_sessions(session, live):
    watch = session()
    try:                                                     # tried while a module was imported
        (live / "at-import.txt").write_text("x", encoding="utf-8")
    except OSError:
        pass
    began = watch.begin("t::clean")
    watch.end("t::clean", began)
    _child(WRITE, str(live / "a" / "b" / "between-tests.txt"), "x")    # by a process, between tests
    real = os.path.realpath(str(live))
    assert watch.finish() == [
        f"{real}/at-import.txt (open) by outside any test (import or collection)",
        f"{real}/a/b/between-tests.txt (changed by another process, during no test)",
    ]
    assert watch.lines()[-1] == f"{real}/a/b/between-tests.txt (changed by another process) during no test"


# -- the real guard, in a pytest session of its own ------------------------------------------

def _probe(want: str):
    token = uuid.uuid4().hex
    env = dict(os.environ, JARVIS_HERMETIC_PROBE=want, JARVIS_HERMETIC_PROBE_TOKEN=token)
    env.pop(hs.MODE_ENV, None)
    env.pop("JARVIS_TEST_STATE_REPORT_FILE", None)
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rA", "--color=no",
         "tests/hermetic_probe/test_hermetic_probe.py"],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=900)
    marker = REPO / ".jarvis" / "hermetic_probe" / f"{token}.txt"
    return ran, marker


def test_a_real_session_fails_the_tests_that_touch_this_checkouts_state_and_writes_nothing():
    ran, marker = _probe("tests")
    out = ran.stdout
    assert not marker.exists() and not marker.parent.exists(), out[-3000:]
    assert ran.returncode == 1, out[-3000:]
    assert "RepoStatePollutionError" in out
    assert str(REPO.resolve() / ".jarvis") in out
    lines = out.splitlines()
    assert any(l.startswith("FAILED") and "test_writes_live_state" in l for l in lines), out[-3000:]
    assert any(l.startswith("ERROR") and "test_swallows_the_refusal" in l for l in lines), out[-3000:]
    assert any(l.startswith("PASSED") and "test_writes_a_folder_of_its_own" in l for l in lines), out[-3000:]
    assert any(l.startswith("PASSED") and "test_only_reads_live_state" in l for l in lines), out[-3000:]
    assert not any(l.startswith("ERROR") and "test_only_reads_live_state" in l for l in lines)
    assert "LIVE STATE REFUSED TO TESTS" in out
    assert "test_hermetic_probe.py::test_swallows_the_refusal" in out.split("LIVE STATE REFUSED TO TESTS")[1]


def test_a_real_session_fails_for_a_change_tried_while_a_module_was_imported():
    ran, marker = _probe("import")
    out = ran.stdout
    assert not marker.exists(), out[-3000:]
    assert "1 passed" in out and "failed" not in out.splitlines()[-1], out[-3000:]     # no test failed...
    assert ran.returncode == 1, out[-3000:]                                             # ...the session did
    assert "outside any test (import or collection)" in out.split("LIVE STATE REFUSED TO TESTS")[1]


def test_the_probe_does_nothing_in_any_other_run():
    env = {k: v for k, v in os.environ.items() if k != "JARVIS_HERMETIC_PROBE"}
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--color=no",
         "tests/hermetic_probe/test_hermetic_probe.py"],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=900)
    assert ran.returncode == 0 and "1 passed, 7 skipped" in ran.stdout, ran.stdout[-2000:]
    assert "LIVE STATE" not in ran.stdout, ran.stdout[-2000:]       # the session's own results file is not a leak
    assert (REPO / ".jarvis" / "test_results.json").is_file()       # ...and it was written
    stray = [p.name for p in (REPO / ".jarvis").iterdir() if p.name.startswith(".test_results_")]
    assert not stray and os.listdir(REPO / ".jarvis" / "test_results.staging") == []   # staged in its own folder


def test_the_results_file_is_staged_in_a_folder_of_its_own_and_nowhere_else(live, on):
    """A second pytest session in one checkout saw the first's temporary
    file appear in ``.jarvis`` under a random name, and a test was failed
    for it (2026-12-03). What a session writes is now two exact places."""
    import json

    from tests import ouroboros_pytest_plugin as plugin

    guard = on(allowed=[Allowed(str(live / plugin._RESULTS_FILENAME), "the results"),
                        Allowed(str(live / plugin._STAGING_DIRNAME), "where they are staged")])
    plugin._ResultCollector(output_dir=live).write_results(exit_status=0)
    assert guard.violations == []
    assert json.loads((live / plugin._RESULTS_FILENAME).read_text(encoding="utf-8"))["exit_status"] == 0
    assert sorted(os.listdir(live)) == ["kept.txt", plugin._RESULTS_FILENAME, plugin._STAGING_DIRNAME]
    assert os.listdir(live / plugin._STAGING_DIRNAME) == []


# -- this session's own declarations ----------------------------------------------------------

def _live(path) -> bool:
    real = os.path.realpath(str(path))
    return any(real == root or real.startswith(root + os.sep)
               for root in hs.live_roots(REPO, main_checkout=hs.main_checkout_of(REPO)))


#: Variables whose default no scan can find, and the two that leaked.
SEEDED = ("JARVIS_PROVIDER_CACHE_PATH", "JARVIS_PARSE_FAILURE_DUMP_DIR", "JARVIS_CAUSAL_WAL_PATH",
          "JARVIS_CAUSAL_SNAPSHOT_PATH", "JARVIS_AUTOBIOGRAPHY_LEDGER_PATH", "JARVIS_KAREN_VOICE_LEDGER_PATH",
          "JARVIS_TOPOLOGY_SENTINEL_STATE_DIR",
          "JARVIS_PROGRESS_BOARD_CACHE_PATH")
#: Variables only the source scan finds (a constant default; ``Path(".jarvis") / ...``; ``.ouroboros``).
SCANNED = ("JARVIS_OBSERVABILITY_REGISTRY_PATH", "JARVIS_ADVERSARIAL_REVIEWER_AUDIT_PATH",
           "JARVIS_SEMANTIC_QUALITY_PATH", "JARVIS_METRICS_HISTORY_PATH")


@pytest.mark.parametrize("var", SEEDED + SCANNED)
def test_every_known_leak_has_a_folder_of_its_own_in_a_test_and_before_any_test(var):
    for where, env in (("in this test", os.environ), ("when this file was imported", AT_IMPORT)):
        assert env.get(var), f"{var} is not declared {where}"
        assert not _live(env[var]), f"{var} is live {where}: {env[var]}"
    if var != SEEDED[-1]:                       # the one cache the whole session shares
        assert os.environ[var] != AT_IMPORT[var], f"{var}: this test was given the session's folder, not its own"


def test_this_checkouts_state_is_kept_elsewhere_in_a_test_and_before_any_test(monkeypatch, tmp_path):
    from backend.core import state_dirs

    seen = {}
    for where, env in (("in this test", dict(os.environ)), ("when this file was imported", AT_IMPORT)):
        checkout, _, folder = env[state_dirs.WORKSPACE_REDIRECT_ENV].partition(os.pathsep)
        assert Path(checkout) == REPO and folder and not _live(folder), where
        monkeypatch.chdir(REPO)
        assert state_dirs.workspace_root(env) == Path(folder) and not _live(state_dirs.workspace_dir(env=env)), where
        seen[where] = folder
    assert seen["in this test"] != seen["when this file was imported"]       # a folder of this test's own
    monkeypatch.chdir(tmp_path)                                               # a test that moves is not moved
    assert state_dirs.workspace_dir() == tmp_path / ".jarvis"


def test_the_code_that_leaked_now_resolves_outside_every_live_root(monkeypatch):
    from backend.core import state_dirs, voice_mute
    from backend.core.ouroboros.governance import provider_response_cache, user_preference_memory

    monkeypatch.chdir(REPO)
    assert not _live(state_dirs.workspace_dir())
    assert not _live(voice_mute.sentinel_paths()[0])
    assert not _live(provider_response_cache._cache_path())
    user_preference_memory.reset_default_store()
    try:
        store = user_preference_memory.get_default_store()
        store.record_approval_rejection(op_id="op-1", description="a rejected change", target_files=["a.py"],
                                        reason="not like this", approver="tester", provenance="stated")
        kept = [m for m in store.list_all() if "rejection" in m.name]
        assert kept, "the rejection was not remembered at all"
    finally:
        user_preference_memory.reset_default_store()
    assert not (REPO / ".jarvis" / "user_preferences").exists() or not [
        p for p in (REPO / ".jarvis" / "user_preferences").iterdir() if "rejection_a_rejected_change" in p.name]


def test_a_default_with_its_variable_unset_still_resolves_outside_every_live_root(monkeypatch):
    """Tests of these modules unset the variable to see the default -- and
    the default was the checkout the tests run from (each refused by the
    guard's first pass, 2026-12-03). Each now asks backend.core.state_dirs."""
    from backend.core.ouroboros.governance import (
        adversarial_autobiography, brain_keeper, chat_repl_claude_executor, claude_circuit_breaker,
        inline_approval_provider, intake_dlq, multi_day_deadlock_detector, ov_state_dir, strategic_direction,
    )
    from backend.core import state_dirs
    from backend.core.ouroboros.governance import (
        json_healer, local_trajectory_sink, multi_step_orchestrator, operator_commit_authority, provider_response_cache,
    )
    from backend.core.ouroboros.governance.observability import decision_trace_ledger
    from backend.core.ouroboros.governance.shadow_telemetry_store import ShadowTelemetryStore

    for var in ("JARVIS_AUTOBIOGRAPHY_LEDGER_PATH", "JARVIS_RESURRECT_BUCKET_PATH", "JARVIS_CLAUDE_BREAKER_PERSIST_PATH",
                "JARVIS_INLINE_APPROVAL_AUDIT_PATH", "JARVIS_DECISION_TRACE_LEDGER_PATH", "JARVIS_OV_STATE_DIR",
                "JARVIS_DPO_CORPUS_PATH", "JARVIS_PROJECT_ROOT", "JARVIS_PROVIDER_CACHE_PATH",
                "JARVIS_COMMIT_AUTHORITY_GRANTS_PATH",
                multi_step_orchestrator._ENV_LEDGER_PATH, multi_step_orchestrator._ENV_COMPLETION_LEDGER_PATH,
                multi_day_deadlock_detector._ENV_LEDGER_PATH):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(REPO)
    resolved = {
        "autobiography": adversarial_autobiography.ledger_path(),
        "brain keeper": brain_keeper._default_bucket_path(),
        "chat audit": chat_repl_claude_executor._audit_path(REPO),
        "breaker": claude_circuit_breaker._breaker_persist_path(),
        "inline approval": inline_approval_provider.audit_ledger_path(),
        "intake dlq": intake_dlq._default_path(),
        "deadlock": multi_day_deadlock_detector.ledger_path(),
        "ov state": ov_state_dir.ov_state_dir(),
        "goals": strategic_direction._goal_file(REPO),
        "decision trace": decision_trace_ledger.ledger_path(),
        "shadow telemetry": ShadowTelemetryStore()._db_path,
        "json heal": state_dirs.checkout_path(json_healer._DEFAULT_AUDIT_PATH),
        "dpo corpus": local_trajectory_sink.corpus_path(),
        "orchestrator": multi_step_orchestrator.ledger_path(),
        "completions": multi_step_orchestrator.completion_ledger_path(),
        "grants": operator_commit_authority.grants_path(),
        "provider cache": provider_response_cache._cache_path(),
    }
    assert not {name: str(path) for name, path in resolved.items() if _live(path)}
    assert Path(resolved["goals"]).name == "active_goals.json" and Path(resolved["chat audit"]).name.endswith(".jsonl")
    assert Path(resolved["autobiography"]).name == "adversarial_autobiography_ledger.jsonl"


@pytest.mark.parametrize("default, kept", [
    (".jarvis/adapted_guardian_patterns.yaml", ".jarvis/adapted_guardian_patterns.yaml"),
    ("~/.jarvis/voice_memory/memory.db", ".jarvis/voice_memory/memory.db"),
    ("/somewhere/checkout/.ouroboros/sessions/determinism", ".ouroboros/sessions/determinism"),
    (".jarvis/kept/.ouroboros/inner.json", ".ouroboros/inner.json"),      # the nearest state folder
    (".jarvis", ".jarvis"),
    ("com.jarvis.supervisor", "com.jarvis.supervisor"),                   # no state folder: the name alone
    ("elsewhere/plain/name.json", "name.json"),
])
def test_a_moved_default_keeps_its_path_from_the_state_folder_down(default, kept):
    assert hs.kept_tail(default) == Path(kept)
    assert not hs.kept_tail(default).is_absolute()


def test_two_defaults_with_one_file_name_are_moved_to_two_places():
    assert hs.kept_tail(".jarvis/a/sessions") != hs.kept_tail(".ouroboros/sessions")
    assert hs.kept_tail(".jarvis/a/state.json") != hs.kept_tail(".jarvis/b/state.json")


def test_a_default_this_session_moved_still_says_what_the_code_says(tmp_path):
    """The contract the adapted-loader tests state as "the default lives under
    ``.jarvis``": the moved path ends with the default's own tail, inside this
    test's folder, for every variable the session set itself."""
    from tests import conftest

    moved = {var: (Path(os.environ[var]), hs.kept_tail(default))
             for var, default in conftest._state_vars().items()
             if var in conftest._OWNED_STATE and var not in conftest._HERMETIC_STATE}
    assert len(moved) > 100
    wrong = {var: str(path) for var, (path, tail) in moved.items()
             if path.parts[-len(tail.parts):] != tail.parts or tmp_path not in path.parents}
    assert not wrong
    before_any_test = {var: str(conftest._OWNED_STATE[var]) for var, (_path, tail) in moved.items()
                       if Path(conftest._OWNED_STATE[var]).parts[-len(tail.parts):] != tail.parts}
    assert not before_any_test                    # ...and the session's own folder, used outside any test
    from backend.core.ouroboros.governance.adaptation.adapted_guardian_loader import adapted_patterns_path
    assert adapted_patterns_path().parent.name == ".jarvis" and not _live(adapted_patterns_path())


def test_the_session_declares_what_the_table_seeds_and_what_the_scan_finds():
    from tests import conftest

    declared = conftest._state_vars()
    assert set(SEEDED[:-1] + SCANNED) <= set(declared)
    assert not [var for var in declared if var.endswith(("_ENABLED", "_DISABLED"))]
    assert "JARVIS_AUDIO_IPC_SOCKET" not in declared         # a temporary folder passes a socket's length limit


@pytest.mark.parametrize("default,is_state", [
    (".jarvis", True), (".jarvis/a.json", True), ("~/.jarvis/a/b", True), ("/x/.jarvis/a.db", True),
    ("com.jarvis.supervisor", False), ("com.jarvis.trinity", False), ("my.jarvis", False), (".jarvisrc", False),
])
def test_only_a_jarvis_folder_is_a_state_default(default, is_state):
    """A reverse-DNS name that only contains ``.jarvis`` is no path: the launchd
    label ``JARVIS_SUPERVISOR_LABEL`` was moved into the session's folder as if
    it were one, and every installer test wrote its plist outside the folder
    it named (``test_write_plist_is_idempotent_and_valid_xml``)."""
    from tests import hermetic_state

    found = hermetic_state.state_pairs(f'os.environ.get("JARVIS_X", "{default}")\n')
    assert (("JARVIS_X", default) in found) is is_state


def test_no_label_is_declared_as_state():
    from tests import conftest

    declared = conftest._state_vars()
    assert "JARVIS_SUPERVISOR_LABEL" not in declared and "JARVIS_APP_BUNDLE_ID" not in declared


def test_this_session_is_armed_over_every_live_root_and_refuses():
    from tests import conftest

    watch = conftest._LIVE_STATE["session"]
    assert watch is not None and watch.guard.armed
    assert watch.guard.strict is (hs.mode() == hs.STRICT)
    assert set(watch.guard.roots) == set(hs.live_roots(REPO, main_checkout=hs.main_checkout_of(REPO)))
    assert watch.compared == hs.live_roots(REPO)[:2] == tuple(str(REPO.resolve() / n) for n in hs.REPO_STATE)
    assert watch.guard.current.endswith("test_this_session_is_armed_over_every_live_root_and_refuses")


def test_what_a_run_may_change_is_exactly_what_is_declared_each_with_its_reason(tmp_path):
    from tests import conftest

    main = tmp_path / "main"
    allowed = conftest._live_state_allowed(REPO, main)
    assert all(a.why.strip() for a in allowed)
    said = {(os.path.realpath(a.path), a.external_only, bool(a.by)) for a in allowed}
    facts = os.environ.get("JARVIS_SOURCE_FACTS_CACHE_DIR")
    assert said == ({(os.path.realpath(facts), False, True)} if facts else set()) | {
        (os.path.realpath(os.environ.get("JARVIS_NATIVE_CACHE_DIR")
                          or str(Path.home() / ".jarvis" / "cache" / "native-products")), False, False),
        (os.path.realpath(sys.prefix), False, False),
        (str(REPO.resolve() / ".jarvis"), False, True),
        (str(REPO.resolve() / ".ouroboros" / "plugins"), False, True),
        (str(REPO.resolve() / ".jarvis" / "test_results.json"), True, False),
        (str(REPO.resolve() / ".jarvis" / "test_results.staging"), True, False),
        (str(REPO.resolve() / ".jarvis" / "commit_authority"), True, False),
        (os.path.realpath(str(main / ".jarvis" / "commit_authority")), True, False),
    }
    [plugin, imports] = [a for a in allowed if a.by and os.path.realpath(a.path) != os.path.realpath(facts or "/")]
    assert imports.by == "<frozen importlib._bootstrap_external>"
    assert Path(plugin.by) == REPO.resolve() / "tests" / "ouroboros_pytest_plugin.py" and Path(plugin.by).is_file()
    assert len(conftest._live_state_allowed(REPO, None)) == len(allowed) - 1


def test_the_source_fact_cache_may_be_written_by_its_own_module_alone_and_only_when_it_is_shared(tmp_path, monkeypatch):
    from tests import conftest

    shared = tmp_path / "source-facts"
    monkeypatch.setenv("JARVIS_SOURCE_FACTS_CACHE_DIR", str(shared))
    [entry] = [a for a in conftest._live_state_allowed(REPO, None) if a.path == str(shared)]
    assert entry.why.strip() and not entry.external_only
    assert Path(entry.by) == REPO / "backend/core/ouroboros/governance/meta/source_facts.py" and Path(entry.by).is_file()
    with_it = len(conftest._live_state_allowed(REPO, None))
    for unset in ("", None):
        monkeypatch.delenv("JARVIS_SOURCE_FACTS_CACHE_DIR", raising=False)
        if unset is not None:
            monkeypatch.setenv("JARVIS_SOURCE_FACTS_CACHE_DIR", unset)
        without = conftest._live_state_allowed(REPO, None)
        assert len(without) == with_it - 1, "no shared cache: nothing more is allowed"
        assert not any(a.by and a.by.endswith("source_facts.py") for a in without)
