"""Where JARVIS keeps everything: one answer per machine, every time.

docs/architecture/desktop_distribution.md §4.1, §6.1. Pinned by:
- the operator's 28 GB ``~/.jarvis``, which must be used where it is;
- a variable that meant six folders (``JARVIS_STATE_DIR``);
- O+V writing it into every later process's environment.
"""
from __future__ import annotations

import dataclasses
import json
import multiprocessing
import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Dict

import pytest

from backend.core import host_platform
from backend.core import state_dirs as sd

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def machine(tmp_path):
    """A machine of the test's own: a home, an OS config folder for the
    layout record, an environment that names nothing."""
    home = tmp_path / "home"
    home.mkdir()
    env: Dict[str, str] = {"JARVIS_LAYOUT_FILE": str(tmp_path / "os-config" / "layout.json")}
    return home, env


def _state(home: Path, marker: str = "voice_memory/memory.db") -> Path:
    path = home / ".jarvis" / marker
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"real state")
    return home / ".jarvis"


def _resolve(home, env, **kw):
    return sd.resolve(env, home=home, platform=kw.pop("platform", "darwin"), **kw)


# -- adoption ---------------------------------------------------------------------------------------

def test_an_existing_jarvis_folder_with_real_state_is_used_where_it_is(machine):
    home, env = machine
    legacy = _state(home)
    dirs = _resolve(home, env)
    assert dirs.layout == sd.ADOPTED and dirs.data_dir == legacy.resolve()
    # Today's shape, exactly: nothing moves.
    assert dirs.config_dir == legacy.resolve() / "config"
    assert dirs.cache_dir == legacy.resolve() / "cache"
    assert dirs.models_dir == legacy.resolve() / "models"
    assert dirs.runtime_dir == legacy.resolve() and dirs.locks_dir == legacy.resolve() / "locks"
    assert dirs.log_dir == host_platform.log_dir()
    assert sorted(p.name for p in legacy.iterdir()) == ["voice_memory"]      # nothing created


@pytest.mark.parametrize("junk", ["empty", "folders only", "empty files"])
def test_a_folder_that_merely_exists_is_not_adopted(machine, junk):
    """Code not yet moved onto StateDirs makes ~/.jarvis on import: an empty
    folder, or empty subfolders and files, is not state."""
    home, env = machine
    legacy = home / ".jarvis"
    legacy.mkdir()
    if junk == "folders only":
        (legacy / "voice_memory").mkdir()
        (legacy / "locks").mkdir()
    if junk == "empty files":
        (legacy / "voice_memory").mkdir()
        (legacy / "voice_memory" / "memory.db").touch()
    dirs = _resolve(home, env)
    assert dirs.layout == sd.STANDARD
    assert dirs.data_dir == host_platform.os_dirs("darwin").data.resolve()


def test_a_host_that_runs_only_o_v_is_adopted_by_its_o_v_state(machine):
    """The WSL soak host's ~/.jarvis may hold nothing but O+V's state."""
    home, env = machine
    ledger = home / ".jarvis" / "ouroboros" / "ledger" / "ops.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"op": 1}\n')
    dirs = _resolve(home, env, platform="linux")
    assert dirs.layout == sd.ADOPTED and dirs.data_dir == (home / ".jarvis").resolve()
    assert "ouroboros/" in json.loads(Path(env["JARVIS_LAYOUT_FILE"]).read_text())["evidence"]


def test_o_v_folders_holding_only_empty_folders_and_files_are_not_state(machine):
    home, env = machine
    base = home / ".jarvis" / "ouroboros"
    (base / "execution_graphs").mkdir(parents=True)
    (base / "ledger").mkdir()
    (base / "ledger" / "empty.jsonl").touch()
    (home / ".jarvis" / "commit_authority").mkdir()
    assert _resolve(home, env).layout == sd.STANDARD


def test_a_symlinked_o_v_folder_is_not_followed_for_evidence(machine, tmp_path):
    home, env = machine
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "state.json").write_text("{}")
    (home / ".jarvis").mkdir()
    (home / ".jarvis" / "ouroboros").symlink_to(elsewhere)
    assert _resolve(home, env).layout == sd.STANDARD


def test_the_evidence_search_is_bounded(machine, monkeypatch):
    home, env = machine
    base = home / ".jarvis" / "ouroboros"
    for i in range(30):
        (base / f"empty{i:02d}").mkdir(parents=True)
    (base / "zz_last").mkdir()
    (base / "zz_last" / "state.json").write_text("{}")
    monkeypatch.setenv("JARVIS_ADOPTION_SCAN_LIMIT", "5")
    assert sd.adoption_evidence(home / ".jarvis") == []                     # gave up before the file
    monkeypatch.setenv("JARVIS_ADOPTION_SCAN_LIMIT", "1000")
    assert sd.adoption_evidence(home / ".jarvis") == ["ouroboros/"]


def test_a_fresh_machine_gets_this_os_conventions(machine):
    home, env = machine
    dirs = _resolve(home, env)
    conventions = host_platform.os_dirs("darwin")
    assert dirs.layout == sd.STANDARD
    assert (dirs.config_dir, dirs.data_dir, dirs.cache_dir, dirs.models_dir) == tuple(
        p.resolve() for p in (conventions.config, conventions.data, conventions.cache, conventions.models))


# -- one root per machine ---------------------------------------------------------------------------

def test_the_first_decision_is_pinned_and_followed(machine):
    home, env = machine
    first = _resolve(home, env)
    record = json.loads(Path(env["JARVIS_LAYOUT_FILE"]).read_text())
    assert record["layout"] == sd.STANDARD and record["schema"] == sd.SCHEMA
    # Legacy code then writes real state into ~/.jarvis: the machine is NOT split.
    _state(home)
    later = _resolve(home, env)
    assert later.layout == sd.STANDARD and later.data_dir == first.data_dir
    assert any("pinned standard" in note for note in later.notes)


def test_an_adopted_root_that_vanished_is_kept_where_it_was_pinned(machine):
    home, env = machine
    legacy = _state(home)
    _resolve(home, env)
    for path in sorted(legacy.rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    legacy.rmdir()
    again = _resolve(home, env)
    assert again.layout == sd.ADOPTED and again.data_dir == legacy
    assert any("is missing" in note for note in again.notes)


def test_a_corrupt_record_is_set_aside_never_overwritten(machine):
    home, env = machine
    record = Path(env["JARVIS_LAYOUT_FILE"])
    record.parent.mkdir(parents=True)
    record.write_text("{ not json")
    dirs = _resolve(home, env, clock=lambda: 1700000000.0)
    assert (record.parent / "layout.json.corrupt-1700000000").read_text() == "{ not json"
    assert json.loads(record.read_text())["layout"] == sd.STANDARD
    assert any("set aside" in note for note in dirs.notes)


@pytest.mark.skipif(getattr(os, "geteuid", lambda: -1)() == 0, reason="root reads any file")
def test_an_unreadable_record_is_left_alone(machine):
    home, env = machine
    record = Path(env["JARVIS_LAYOUT_FILE"])
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"schema": sd.SCHEMA, "layout": sd.STANDARD}))
    record.chmod(0)
    try:
        dirs = _resolve(home, env)
        assert any("for this process only" in note for note in dirs.notes)
    finally:
        record.chmod(0o600)
    assert json.loads(record.read_text())["layout"] == sd.STANDARD


def test_an_explicit_root_is_never_pinned(machine, tmp_path):
    home, env = machine
    env["JARVIS_HOME"] = str(tmp_path / "elsewhere")
    dirs = _resolve(home, env)
    assert dirs.layout == sd.EXPLICIT and dirs.data_dir == (tmp_path / "elsewhere").resolve()
    assert dirs.locks_dir == (tmp_path / "elsewhere").resolve() / "locks"
    assert not Path(env["JARVIS_LAYOUT_FILE"]).exists()


def test_each_folder_can_be_named_on_its_own(machine, tmp_path):
    home, env = machine
    _state(home)
    env.update(JARVIS_MODELS_DIR=str(tmp_path / "big-disk" / "models"), JARVIS_RUNTIME_DIR=str(tmp_path / "run"))
    dirs = _resolve(home, env)
    assert dirs.models_dir == (tmp_path / "big-disk" / "models").resolve()
    assert dirs.runtime_dir == (tmp_path / "run").resolve()
    assert dirs.data_dir == (home / ".jarvis").resolve()                    # the rest from the layout


def test_the_retired_variable_is_reported_and_never_followed(machine, tmp_path):
    home, env = machine
    env["JARVIS_STATE_DIR"] = str(tmp_path / "whatever")
    dirs = _resolve(home, env)
    assert all(str(tmp_path / "whatever") not in str(dirs.path(role)) for role in sd.ROLES)
    assert any("JARVIS_STATE_DIR is set and is not followed" in note for note in dirs.notes)


def _race(args):
    home, layout_file = args
    return sd.resolve({"JARVIS_LAYOUT_FILE": layout_file}, home=Path(home), platform="darwin").layout


def test_first_boot_processes_racing_agree_on_one_layout(machine):
    home, env = machine
    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(8) as pool:
        layouts = pool.map(_race, [(str(home), env["JARVIS_LAYOUT_FILE"])] * 16)
    assert set(layouts) == {sd.STANDARD}
    record = Path(env["JARVIS_LAYOUT_FILE"])
    assert json.loads(record.read_text())["layout"] == sd.STANDARD
    assert [p.name for p in record.parent.iterdir()] == ["layout.json"]       # no temporary left behind


# -- safety -----------------------------------------------------------------------------------------

def test_a_symlink_loop_falls_back_and_says_so(machine, tmp_path):
    home, env = machine
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    env["JARVIS_CACHE_DIR"] = str(loop / "cache")
    dirs = _resolve(home, env)
    assert "cache" in dirs.fallbacks and str(loop) not in str(dirs.cache_dir)
    assert any("symlink loop" in note for note in dirs.notes)


def test_a_symlinked_root_is_used_as_what_it_points_to(machine, tmp_path):
    home, env = machine
    real = tmp_path / "volume" / "jarvis-data"
    real.mkdir(parents=True)
    (home / "link").symlink_to(real)
    env["JARVIS_DATA_DIR"] = str(home / "link")
    assert _resolve(home, env).data_dir == real.resolve()


@pytest.mark.skipif(getattr(os, "geteuid", lambda: -1)() == 0, reason="root writes anywhere")
def test_a_folder_that_cannot_be_written_falls_back_per_user(machine, tmp_path):
    home, env = machine
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        env["JARVIS_DATA_DIR"] = str(locked / "data")
        dirs = _resolve(home, env)
        assert "data" in dirs.fallbacks and dirs.data_dir.name == "data"
        assert str(locked) not in str(dirs.data_dir)
    finally:
        locked.chmod(0o700)


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="ownership is checked by POSIX uid (state_dirs._uid)")
def test_a_folder_owned_by_another_user_is_refused(machine, tmp_path, monkeypatch):
    home, env = machine
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    monkeypatch.setattr(sd, "_uid", lambda: os.geteuid() + 1)
    env["JARVIS_CACHE_DIR"] = str(theirs)
    dirs = _resolve(home, env)
    assert "cache" in dirs.fallbacks
    assert any("owned by another user" in note for note in dirs.notes)


def test_ensure_creates_every_folder_owner_only_and_leaves_existing_ones_alone(machine, tmp_path):
    home, env = machine
    env["JARVIS_DATA_DIR"] = str(tmp_path / "new" / "deep" / "data")
    existing = tmp_path / "new"
    existing.mkdir(mode=0o755)
    existing.chmod(0o755)
    dirs = _resolve(home, env)
    # A umask that strips the owner's own bits: what mkdir gives is not what is kept.
    previous = os.umask(0o277)
    try:
        made = dirs.ensure("data", "voice_memory")
    finally:
        os.umask(previous)
    assert made.is_dir()
    for folder in (tmp_path / "new" / "deep", tmp_path / "new" / "deep" / "data", made):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700, folder
    assert stat.S_IMODE(existing.stat().st_mode) == 0o755                    # the user's, untouched


def test_ensure_never_re_modes_a_folder_that_exists(machine, tmp_path):
    home, env = machine
    theirs = tmp_path / "shared-data"
    theirs.mkdir()
    theirs.chmod(0o755)
    env["JARVIS_DATA_DIR"] = str(theirs)
    assert _resolve(home, env).ensure("data") == theirs.resolve()
    assert stat.S_IMODE(theirs.stat().st_mode) == 0o755


def test_an_existing_record_is_never_replaced(tmp_path):
    record = tmp_path / "config" / "layout.json"
    first = {"schema": sd.SCHEMA, "layout": sd.ADOPTED, "root": str(tmp_path / "root"), "evidence": ["x"]}
    second = {"schema": sd.SCHEMA, "layout": sd.STANDARD, "root": None, "evidence": []}
    assert sd._write_record(record, first) == (first, "")
    in_force, problem = sd._write_record(record, second)                    # a racer that decided otherwise
    assert problem == "" and in_force["layout"] == sd.ADOPTED
    assert json.loads(record.read_text())["layout"] == sd.ADOPTED
    assert stat.S_IMODE(record.stat().st_mode) == 0o600


@pytest.mark.parametrize("part", ["..", "/etc", ""])
def test_ensure_refuses_parts_that_leave_the_folder(machine, part):
    home, env = machine
    with pytest.raises(sd.StateDirError):
        _resolve(home, env).ensure("data", part)


def test_the_layout_is_frozen_and_validated(machine):
    home, env = machine
    dirs = _resolve(home, env)
    with pytest.raises(dataclasses.FrozenInstanceError):
        dirs.data_dir = Path("/elsewhere")                                   # type: ignore[misc]
    with pytest.raises(ValueError):
        dataclasses.replace(dirs, data_dir=Path("relative/path"))
    with pytest.raises(ValueError):
        dataclasses.replace(dirs, cache_dir=Path("/"))
    with pytest.raises(ValueError):
        dataclasses.replace(dirs, layout="sideways")


def test_status_names_every_folder_and_why(machine):
    home, env = machine
    _state(home)
    described = _resolve(home, env).describe()
    assert {f"{r}_dir" for r in sd.ROLES} <= set(described)
    assert described["layout"] == sd.ADOPTED and "voice_memory/memory.db" in described["why"]


# -- each OS's conventions --------------------------------------------------------------------------

def test_each_os_has_its_own_conventions(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    win = host_platform.os_dirs("win32")
    assert win.config == tmp_path / "Roaming" / "JARVIS"
    assert win.data == tmp_path / "Local" / "JARVIS" / "data" and win.runtime == tmp_path / "Local" / "JARVIS" / "run"
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative/is/invalid")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    linux = host_platform.os_dirs("linux")
    assert linux.config == Path.home() / ".config" / "jarvis"                # a relative XDG value is ignored
    assert linux.data == tmp_path / "share" / "jarvis" and linux.runtime == tmp_path / "run" / "jarvis"
    mac = host_platform.os_dirs("darwin")
    assert mac.logs == Path.home() / "Library" / "Logs" / "JARVIS"
    assert mac.data == Path.home() / "Library" / "Application Support" / "JARVIS" / "data"


def test_the_log_folder_is_unchanged(monkeypatch):
    monkeypatch.delenv("JARVIS_LOG_DIR", raising=False)
    assert host_platform.log_dir() == host_platform.os_dirs().logs


# -- the callers ------------------------------------------------------------------------------------

def test_the_lock_folder_is_the_runtime_folder_s(monkeypatch, machine, tmp_path):
    from backend.core import split_brain_guard as sbg

    home, env = machine
    env["JARVIS_RUNTIME_DIR"] = str(tmp_path / "elsewhere-run")
    layout = _resolve(home, env)
    monkeypatch.setattr(sd, "get", lambda: layout)
    monkeypatch.delenv("JARVIS_LOCK_DIR", raising=False)
    candidates = sbg._build_candidate_dirs()
    assert candidates[0] == (tmp_path / "elsewhere-run").resolve() / "locks"
    assert candidates[-1] == host_platform._per_user_temp() / "locks"


def test_no_kernel_module_reads_the_retired_variable():
    """As code -- a string constant naming it -- not prose explaining why it is gone."""
    import ast

    from tests.host_paths import _docstring_ids

    found = subprocess.run(["git", "-C", str(ROOT), "grep", "-l", "JARVIS_STATE_DIR", "--", "*.py",
                            ":!tests", ":!docs"], capture_output=True, text=True).stdout.split()
    readers = []
    for rel in found:
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8", errors="replace"))
        prose = _docstring_ids(tree)
        if any(isinstance(n, ast.Constant) and n.value == "JARVIS_STATE_DIR" and id(n) not in prose
               for n in ast.walk(tree)):
            readers.append(rel)
    # state_dirs names it only to report it as retired.
    assert readers == ["backend/core/state_dirs.py"], readers


@pytest.mark.parametrize("writable", [True, False])
def test_starting_o_v_cannot_move_the_users_folders(tmp_path, writable):
    """O+V's import used to write JARVIS_STATE_DIR into the environment when
    the home folder was not writable, and every later reader took O+V's
    meaning for its own. Now: the user's folders and variables are the same
    before and after O+V starts, writable home or not."""
    if not writable and getattr(os, "geteuid", lambda: -1)() == 0:
        pytest.skip("root writes anywhere")
    home = tmp_path / "home"
    home.mkdir()
    if not writable:
        home.chmod(0o500)
    script = tmp_path / "probe.py"
    script.write_text(textwrap.dedent(f"""
        import json, os, sys
        sys.path.insert(0, {str(ROOT)!r})
        from backend.core import state_dirs
        core = sorted(k for k in os.environ if k.startswith("JARVIS_"))
        before = state_dirs.resolve().describe()
        env_before = {{k: os.environ.get(k) for k in core + ["JARVIS_HOME", "JARVIS_DATA_DIR", "JARVIS_STATE_DIR",
                                                           "JARVIS_LOCK_DIR", "JARVIS_CONFIG_DIR", "JARVIS_RUNTIME_DIR"]}}
        import backend.core.ouroboros.governance.governed_loop_service  # noqa: F401  (O+V starts)
        state_dirs.reset_for_tests()
        after = state_dirs.resolve().describe()
        env_after = {{k: os.environ.get(k) for k in env_before}}
        ov = {{k: os.environ.get(k) for k in ("JARVIS_SELF_EVOLUTION_DIR", "OUROBOROS_LEDGER_DIR")}}
        print(json.dumps({{"before": before, "after": after, "env_before": env_before, "env_after": env_after,
                          "ov": ov}}))
    """))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "OUROBOROS_"))}
    env.update(HOME=str(home), JARVIS_LAYOUT_FILE=str(tmp_path / "os-config" / "layout.json"),
               JARVIS_LOG_DIR=str(tmp_path / "logs"), JARVIS_SHUTDOWN_DEADLINE_ENABLED="false")
    try:
        done = subprocess.run([sys.executable, str(script)], cwd=str(tmp_path), env=env,
                              capture_output=True, text=True, timeout=600)
    finally:
        home.chmod(0o700)
    assert done.returncode == 0, done.stderr[-3000:]
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    for role in sd.ROLES:
        assert seen["before"][f"{role}_dir"] == seen["after"][f"{role}_dir"], role
    assert seen["env_before"] == seen["env_after"]
    assert seen["env_after"]["JARVIS_STATE_DIR"] is None
    if not writable:
        # O+V's own folders follow the user's data folder to its fallback.
        assert "data" in seen["after"]["fallbacks"]
        assert seen["ov"]["OUROBOROS_LEDGER_DIR"].startswith(seen["after"]["data_dir"])


def test_no_test_resolves_the_operators_real_folders():
    """Every test's folders are its own (tests/conftest.py redirects the
    resolver's variables): a test that wrote the data folder would write the
    operator's ~/.jarvis otherwise."""
    real = (Path.home() / ".jarvis").resolve()
    dirs = sd.get()
    for role in ("config", "data", "cache", "models", "runtime"):
        assert not str(dirs.path(role)).startswith(str(real)), (role, dirs.path(role))


def test_a_default_built_at_import_is_not_the_operators_folder():
    """Modules imported while tests are collected build their defaults before
    any per-test fixture: the session's own folders are already in force."""
    from backend.core.ouroboros.consciousness import contextual_awareness as cai

    assert not str(cai._DEFAULT_PERSISTENCE_DIR).startswith(str((Path.home() / ".jarvis").resolve()))


_SEEN_DATA_DIRS = []


@pytest.mark.parametrize("turn", [1, 2])
def test_each_test_resolves_the_layout_from_its_own_folders(turn):
    """tests/conftest.py gives every test its own state folders: the layout,
    decided once per process, is decided again for each test."""
    _SEEN_DATA_DIRS.append(sd.get().data_dir)
    if turn == 2:
        assert _SEEN_DATA_DIRS[0] != _SEEN_DATA_DIRS[1], _SEEN_DATA_DIRS


# -- importable under either name ---------------------------------------------------------------------

def test_the_resolver_is_one_module_under_both_of_its_names():
    """With only backend/ on sys.path, modules import each other as ``core.*``.
    The resolver imported that way is the same module -- one layout, one
    cache -- as ``backend.core.state_dirs``, whichever name came first."""
    code = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ROOT / "backend")!r})
        import core.state_dirs as short
        from backend.core.state_dirs import get       # the form every caller uses
        assert get is short.get
        assert short.get() is get()                   # one cache: decided once
        print("one module")
    """)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run([sys.executable, "-P", "-c", code], cwd=str(ROOT / "backend"), env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and "one module" in done.stdout, done.stderr[-2000:]


#: The resolver's two names: the full one, and the one a module imported as
#: ``core.x`` (only backend/ on sys.path) has.
_FULL, _SHORT = "backend.core", "core"


def _imports_the_resolver(node, package: str = _FULL) -> bool:
    """*node* imports the resolver from *package*, in either form:
    ``from <package>.state_dirs import ...`` or ``from <package> import state_dirs``."""
    import ast
    if not isinstance(node, ast.ImportFrom) or node.level:
        return False
    return node.module == f"{package}.state_dirs" or (
        node.module == package and any(alias.name == "state_dirs" for alias in node.names))


def _files_importing_the_resolver():
    """Every non-test file that imports the resolver, in either form (a word
    search, then the AST decides: an import split over lines is still one)."""
    import ast
    named = subprocess.run(["git", "-C", str(ROOT), "grep", "-l", "-w", "-F", "state_dirs", "--", "*.py", ":!tests"],
                           capture_output=True, text=True).stdout.split()
    for rel in named:
        text = (ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(text)
        if any(_imports_the_resolver(node) for node in ast.walk(tree)):
            yield rel, text, tree


def _falls_back_to_the_short_name(handlers) -> bool:
    """A handler of an import's ``try`` imports the resolver as ``core`` has it
    (directly, or in the nested ``try`` of a file's last resort)."""
    import ast
    return any(_imports_the_resolver(node, _SHORT) for h in handlers for node in ast.walk(h))


def _guarded_resolver_imports(tree) -> set:
    """The ids of the resolver imports a ``try`` guards: those in its body when
    a handler falls back to the short name, and those in its handlers (the last
    resort imports again once it has found its checkout)."""
    import ast
    guarded = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try) or not _falls_back_to_the_short_name(node.handlers):
            continue
        guarded.update(id(b) for b in node.body)
        guarded.update(id(b) for h in node.handlers for b in ast.walk(h))
    return guarded


def test_every_module_imports_the_resolver_under_either_name():
    """A module imported as ``core.x`` (only backend/ on sys.path) has no
    ``backend`` package to import from: every import of the resolver -- as
    ``backend.core.state_dirs`` or as ``backend.core``'s ``state_dirs`` --
    falls back to the short name (2026-11-19: #70930 and #70931 broke the
    short-name import of 111 modules that had it before; 2026-12-14: 21
    imports in 19 files had none)."""
    import ast
    bare = []
    for rel, _text, tree in _files_importing_the_resolver():
        guarded = _guarded_resolver_imports(tree)
        bare.extend(f"{rel}:{node.lineno}" for node in ast.walk(tree)
                    if _imports_the_resolver(node) and id(node) not in guarded)
    assert bare == [], bare


def _runnable_with_a_module_level_resolver_import():
    import ast
    for rel, text, tree in _files_importing_the_resolver():
        if "/" not in rel or ('__name__ == "__main__"' not in text and "__name__ == '__main__'" not in text):
            continue                    # a root file runs with the repo root first on its path already
        for node in tree.body:
            if isinstance(node, ast.Try) and any(_imports_the_resolver(b) for b in node.body):
                yield rel, node


def test_every_runnable_file_finds_the_resolver_from_its_own_checkout():
    """``python path/to/file.py`` puts only the file's own folder on sys.path,
    where neither ``backend.core`` nor ``core`` resolves. 2026-11-19: 25 files
    that ran directly before Phase 0.1 stopped, because the rewrite gave a
    stdlib-only module its first backend import. A runnable file's
    module-level import therefore ends in a last resort that finds the
    checkout the file is in."""
    import ast

    def last_resort(handlers) -> bool:
        return any(isinstance(inner, ast.Try) and any(_imports_the_resolver(b) for hh in inner.handlers for b in hh.body)
                   for h in handlers for inner in h.body)

    missing = [f"{rel}:{node.lineno}" for rel, node in _runnable_with_a_module_level_resolver_import()
               if not last_resort(node.handlers)]
    assert missing == [], missing


def test_the_rule_knows_both_forms_and_a_handler_that_does_not_fall_back():
    """The checks above, on source they must judge: either form of the import
    is seen, and only a handler that really imports the short name guards it."""
    import ast
    full, module = "from backend.core.state_dirs import get", "from backend.core import state_dirs"
    split = ast.parse("from backend.core import (\n    paths,\n    state_dirs,\n)")
    assert [_imports_the_resolver(n) for n in split.body] == [True]          # one import over four lines
    for line in (full, module):
        bare = ast.parse(line)
        assert [_imports_the_resolver(n) for n in bare.body] == [True]
        assert _guarded_resolver_imports(bare) == set()
        wrong = ast.parse(f"try:\n    {line}\nexcept ImportError:\n    pass\n")   # caught, never falls back
        assert not _guarded_resolver_imports(wrong) & {id(n) for n in ast.walk(wrong) if _imports_the_resolver(n)}
    for short in ("from core.state_dirs import get", "from core import state_dirs"):
        good = ast.parse(f"try:\n    {full}\nexcept ModuleNotFoundError:\n    {short}\n")
        assert {id(n) for n in ast.walk(good) if _imports_the_resolver(n)} <= _guarded_resolver_imports(good)
    assert not _imports_the_resolver(ast.parse("from backend.core import paths").body[0])
    assert not _imports_the_resolver(ast.parse("from .state_dirs import get").body[0])
    assert not _imports_the_resolver(ast.parse("from .backend.core import state_dirs").body[0])  # relative: another module
    assert not _imports_the_resolver(ast.parse("from backend.vision import state_dirs").body[0])  # another package's name


def test_a_script_run_as_a_file_from_anywhere_finds_the_resolver(tmp_path):
    """The real thing, from a folder that is not the checkout: the help of a
    script that only prints it (nothing is fetched or written)."""
    script = ROOT / "scripts" / "voice" / "setup_audio_models.py"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run([sys.executable, str(script), "--help"], cwd=str(tmp_path), env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and "--check" in done.stdout, done.stderr[-2000:]


def test_the_command_line_prints_the_workspace(tmp_path, monkeypatch, capsys):
    """``--workspace [CHECKOUT]`` is workspace_dir() for a program that cannot import it."""
    monkeypatch.delenv("JARVIS_OV_STATE_DIR", raising=False)
    kept = tmp_path / "kept"
    monkeypatch.setenv("JARVIS_OV_WORKSPACE_REDIRECT", f"{tmp_path / 'co'}{os.pathsep}{kept}")
    assert sd.main(["--workspace", str(tmp_path / "co")]) == 0
    assert capsys.readouterr().out.strip() == str(kept / ".jarvis")
    monkeypatch.chdir(tmp_path)
    assert sd.main(["--workspace"]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / ".jarvis")
