"""No test starts a process that acts on the operator's desktop (tests/desktop_guard.py).

Every command started here is one that would do nothing even if the guard
did not hold (``open`` on a file that does not exist, an AppleScript that
returns 1), so a broken guard fails these tests without opening anything.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import types

import pytest

from tests import conftest, desktop_guard

NOWHERE = "/var/empty/jarvis-tests-no-such-file"


def _mine() -> list:
    """This test's refusals, dropped from the record: here they are the
    subject, so the verdict is the test's own assertions about them."""
    return desktop_guard.forget(os.environ["PYTEST_CURRENT_TEST"].rsplit(" (", 1)[0])


@pytest.mark.parametrize("argv, expected", [
    (["open", NOWHERE], "LaunchServices"),
    (["/usr/bin/open", "-a", "Google Chrome", "https://example.com"], "LaunchServices"),
    (["osascript", "-e", "return 1"], "AppleScript"),
    (["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "--headless=new"], "Google Chrome"),
    (["/Users/example/Library/Caches/ms-playwright/chromium-1/chrome-mac/Chromium.app/Contents/MacOS/Chromium"],
     "Chromium"),
    (["/venv/lib/python3.11/site-packages/playwright/driver/node", "cli.js", "run-driver"], "Playwright"),
])
def test_what_acts_on_the_desktop_is_named(argv, expected):
    assert expected in (desktop_guard.acts_on_the_desktop(argv) or "")


@pytest.mark.parametrize("argv", [["/bin/echo", "open"], ["git", "status"], ["python3", "-c", "1"],
                                  ["/usr/bin/mdfind", "kind:app"], []])
def test_ordinary_commands_are_not_refused(argv):
    assert desktop_guard.acts_on_the_desktop(argv) is None


def test_a_launch_is_refused_before_any_process_starts_and_kept_for_its_test():
    with pytest.raises(PermissionError, match="LaunchServices"):
        subprocess.Popen(["open", NOWHERE])
    (refusal,) = _mine()
    assert refusal.command == f"open {NOWHERE}" and "LaunchServices" in refusal.why
    assert refusal.test and refusal.test.endswith(
        "test_a_launch_is_refused_before_any_process_starts_and_kept_for_its_test")


def test_every_way_to_start_one_is_refused():
    with pytest.raises(PermissionError):
        os.system(f"open {NOWHERE}")
    with pytest.raises(PermissionError):
        subprocess.run(["osascript", "-e", "return 1"], capture_output=True)

    async def through_asyncio() -> None:               # Playwright starts its driver this way
        await asyncio.create_subprocess_exec("open", NOWHERE)
    with pytest.raises(PermissionError):
        asyncio.run(through_asyncio())
    assert [r.command.split()[0] for r in _mine()] == ["open", "osascript", "open"]


# -- killing the operator's processes ---------------------------------------------------------------

#: A process name no process has. Every kill command this file RUNS signals
#: it with 0 (existence only): were the guard ever to let one through -- a
#: bug, or a mutation of it -- nothing anywhere is signalled. 2026-11-19: a
#: guard test that ran the real ``killall -9 python3 python`` killed every
#: Python process of the operator's the moment a mutation disabled the guard.
NOBODY = f"jarvis-guard-test-nobody-{os.getpid()}"


@pytest.mark.parametrize("argv", [
    ["killall", "-9", "python3", "python"],              # named only, never run
    ["/usr/bin/killall", "Finder"],
    ["/bin/sh", "-c", "killall -9 python3 python 2>/dev/null || true"],
    ["bash", "-c", "sleep 1; pkill -f jarvis"],
])
def test_killing_by_name_beyond_the_session_is_named(argv):
    assert desktop_guard.kills_beyond_this_session(argv)


def test_a_kill_by_name_is_refused_before_it_runs():
    """The shapes tests/e2e/test_full_system.py used (2026-11-19), aimed at
    nobody and with signal 0, so that running them could harm nothing."""
    with pytest.raises(PermissionError, match="killall"):
        subprocess.run(f"killall -0 {NOBODY} 2>/dev/null || true", shell=True)
    with pytest.raises(PermissionError, match="killall"):
        subprocess.run(["killall", "-0", NOBODY])
    assert len(_mine()) == 2


def test_pkill_of_a_process_running_before_the_session_is_refused(monkeypatch):
    tag = f"{4000 + os.getpid() % 900}.{os.getpid()}"
    victim = subprocess.Popen(["sleep", tag])
    try:
        # The session "began" after the process: it is one of the operator's.
        monkeypatch.setattr(desktop_guard, "_session_started", lambda: victim_started + 1.0)
        import psutil
        victim_started = psutil.Process(victim.pid).create_time()
        with pytest.raises(PermissionError, match="running before this session"):
            subprocess.run(["pkill", "-f", f"sleep {tag}"])
        assert victim.poll() is None                      # untouched
    finally:
        victim.kill()
        victim.wait()
    assert len(_mine()) == 1


def test_pkill_of_the_sessions_own_process_still_runs():
    """hang_attribution's pattern: a uniquely tagged sleep this session started."""
    tag = f"{5000 + os.getpid() % 900}.{os.getpid()}"
    victim = subprocess.Popen(["sleep", tag])
    try:
        subprocess.run(["pkill", "-f", f"sleep {tag}"], check=False)
        assert victim.wait(timeout=10) != 0
    finally:
        if victim.poll() is None:
            victim.kill()
    assert _mine() == []


def test_a_pkill_whose_reach_cannot_be_measured_is_refused(monkeypatch):
    monkeypatch.setattr(desktop_guard.shutil, "which", lambda name: None)
    assert "cannot be measured" in desktop_guard.kills_beyond_this_session(["pkill", "-f", "anything"])


@pytest.mark.parametrize("argv", [["kill", "-0", "1"], ["/bin/sh", "-c", "echo pkillers"], ["pgrep", "-f", "x"]])
def test_other_commands_are_not_kills_by_name(argv):
    assert desktop_guard.kills_beyond_this_session(argv) is None


def test_an_ordinary_command_still_runs():
    assert subprocess.run(["/bin/echo", "ok"], capture_output=True, text=True).stdout == "ok\n"
    assert _mine() == []


def test_a_deliberate_live_run_may_use_the_desktop(monkeypatch):
    monkeypatch.setenv(desktop_guard.ALLOW_ENV, "1")
    done = subprocess.run(["osascript", "-e", "return 1"], capture_output=True, text=True)
    assert done.stdout.strip() == "1" and _mine() == []


def _report(nodeid: str, outcome: str = "passed"):
    """Drive conftest's report hook as pytest does: up to its yield, then with
    the phase's report."""
    report = types.SimpleNamespace(outcome=outcome, longrepr=None)
    hook = conftest.pytest_runtest_makereport(types.SimpleNamespace(nodeid=nodeid), None)
    next(hook)
    with pytest.raises(StopIteration):
        hook.send(types.SimpleNamespace(get_result=lambda: report))
    return report


def test_a_test_that_tried_fails_naming_what_it_started(monkeypatch):
    nodeid = "tests/somewhere/test_x.py::test_opens_a_browser"
    monkeypatch.setenv("PYTEST_CURRENT_TEST", f"{nodeid} (call)")
    with pytest.raises(PermissionError):
        subprocess.Popen(["open", "-a", "Google Chrome", NOWHERE])
    monkeypatch.undo()

    report = _report(nodeid)
    assert report.outcome == "failed"
    assert f"refused: open -a Google Chrome {NOWHERE}" in report.longrepr
    assert "LaunchServices" in report.longrepr
    assert any(line == f"{nodeid}:" for line in desktop_guard.summary_lines())
    assert _report(nodeid).outcome == "passed"               # one failure, on the phase that tried
    desktop_guard.forget(nodeid)
    assert not any(line == f"{nodeid}:" for line in desktop_guard.summary_lines())


def test_a_test_that_tried_nothing_keeps_its_verdict():
    assert _report("tests/somewhere/test_y.py::test_quiet").outcome == "passed"
    assert _report("tests/somewhere/test_y.py::test_quiet", "failed").outcome == "failed"


# ------------------------------------------------ importing a module starts nothing
def _writes(marker) -> str:
    """Source that starts a process which only writes *marker* (harmless if the guard failed)."""
    return f"[sys.executable, '-c', {f'open({str(marker)!r}, {chr(34)}w{chr(34)}).close()'!r}]"


def _child_session(root, *args: str) -> dict:
    """One child pytest over three modules, with this suite's collection hook
    and the guard installed as tests/conftest.py does, and the desktop switch
    ON (it must not lift the import rule): one starts a process at import,
    one starts one and swallows the refusal, one starts them in a fixture and
    a test. Its output and which markers were written."""
    import sys
    from pathlib import Path
    repo = Path(__file__).resolve().parents[2]
    marks = {name: root / name for name in ("at_import", "swallowed", "in_fixture", "in_test")}
    (root / "conftest.py").write_text(
        "from tests import desktop_guard\n"
        "from tests.desktop_guard import pytest_make_collect_report  # noqa: F401 -- the hook under test\n"
        "def pytest_configure(config):\n"
        "    desktop_guard.install()\n")
    (root / "test_spawns.py").write_text(
        f"import subprocess, sys\nsubprocess.Popen({_writes(marks['at_import'])})\ndef test_a():\n    pass\n")
    (root / "test_swallows.py").write_text(
        "import subprocess, sys\ntry:\n"
        f"    subprocess.run({_writes(marks['swallowed'])})\nexcept Exception:\n    pass\n"
        "def test_b():\n    pass\n")
    (root / "test_runs.py").write_text(
        "import subprocess, sys, pytest\n@pytest.fixture\n"
        f"def started():\n    subprocess.run({_writes(marks['in_fixture'])}, check=True)\n"
        f"def test_c(started):\n    subprocess.run({_writes(marks['in_test'])}, check=True)\n")
    env = dict(os.environ, PYTHONPATH=str(repo), PYTHONDONTWRITEBYTECODE="1")
    env[desktop_guard.ALLOW_ENV] = "1"
    env.pop("PYTEST_CURRENT_TEST", None)
    # --confcutdir bounds pytest's walk to *root*: unbounded, it collects every
    # level from "/" down, and the temp folder above *root* (the outer
    # session's tmp_path) held 164k entries: 60 s+ per child (2026-11-28).
    done = subprocess.run([sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-rA",
                           "--rootdir", str(root), "--confcutdir", str(root), "-c", os.devnull,
                           *args, str(root)],
                          cwd=str(root), env=env, capture_output=True, text=True, timeout=600)
    return {"rc": done.returncode, "out": done.stdout + done.stderr,
            "written": {name for name, path in marks.items() if path.exists()}}


@pytest.fixture(scope="module")
def child_run(tmp_path_factory) -> dict:
    return _child_session(tmp_path_factory.mktemp("child-run"), "--continue-on-collection-errors")


@pytest.fixture(scope="module")
def child_collect_only(tmp_path_factory) -> dict:
    return _child_session(tmp_path_factory.mktemp("child-collect"), "--collect-only")


def test_a_module_that_starts_a_process_on_import_fails_collection_and_starts_nothing(child_run):
    assert "ERROR test_spawns.py" in child_run["out"], child_run["out"]
    assert "Importing this test module started a process" in child_run["out"]
    assert "at_import" not in child_run["written"]


def test_a_refusal_the_module_swallowed_still_fails_its_collection(child_run):
    assert "ERROR test_swallows.py" in child_run["out"], child_run["out"]
    assert "swallowed" not in child_run["written"]


def test_a_test_or_a_fixture_still_starts_its_processes(child_run):
    assert "PASSED test_runs.py::test_c" in child_run["out"], child_run["out"]
    assert {"in_fixture", "in_test"} <= child_run["written"]


def test_the_desktop_switch_does_not_lift_the_import_rule(child_run):
    assert child_run["rc"] != 0 and not {"at_import", "swallowed"} & child_run["written"]


def test_collect_only_starts_nothing(child_collect_only):
    assert child_collect_only["rc"] != 0, child_collect_only["out"]
    for module in ("test_spawns.py", "test_swallows.py"):
        assert f"ERROR collecting {module}" in child_collect_only["out"], child_collect_only["out"]
    assert child_collect_only["written"] == set()


def test_the_suites_conftest_uses_this_hook():
    assert conftest.pytest_make_collect_report is desktop_guard.pytest_make_collect_report


def test_an_import_refusal_names_the_module_and_nests():
    with desktop_guard.importing("tests/a.py"):
        with desktop_guard.importing("tests/b.py"):
            assert desktop_guard._current_test() == desktop_guard.IMPORT_PREFIX + "tests/b.py"
        with pytest.raises(PermissionError, match="starts no process when it is imported"):
            subprocess.run(["/usr/bin/true"])
    assert desktop_guard._current_test() != desktop_guard.IMPORT_PREFIX + "tests/a.py"
    (refusal,) = desktop_guard.forget(desktop_guard.IMPORT_PREFIX + "tests/a.py")
    assert refusal.command == "/usr/bin/true"
    text = desktop_guard.failure_text([refusal])
    assert text.startswith("Importing this test module started a process") and "/usr/bin/true" in text


def test_no_collected_test_module_starts_a_process_at_module_scope():
    """The static census behind the rule: a spawn written at module scope of
    any tracked test module (outside ``if __name__ == "__main__":``)."""
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    spawners = {("subprocess", n) for n in ("Popen", "run", "call", "check_call", "check_output", "getoutput",
                                            "getstatusoutput")}
    spawners |= {("os", n) for n in ("system", "popen", "posix_spawn", "posix_spawnp", "fork")}
    spawners |= {("asyncio", "create_subprocess_exec"), ("asyncio", "create_subprocess_shell")}
    names = subprocess.run(["git", "ls-files", "-z", "tests"], cwd=str(root), capture_output=True,
                           text=True, check=True).stdout.split("\0")
    found = []
    for name in names:
        if not (name.endswith(".py") and Path(name).name.startswith("test_")):
            continue
        try:
            tree = ast.parse((root / name).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        stack = [n for n in tree.body if not (isinstance(n, ast.If) and "__main__" in ast.dump(n.test))]
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and (node.func.value.id, node.func.attr) in spawners):
                found.append(f"{name}:{node.lineno} {node.func.value.id}.{node.func.attr}")
            stack.extend(ast.iter_child_nodes(node))
    assert found == [], "\n".join(found)


# ------------------------------------------- the collection hook, in this process
class _Module:
    """Stands in for ``pytest.Module`` (the hook asks ``isinstance``)."""

    def __init__(self, nodeid: str) -> None:
        self.nodeid = nodeid


class _Outcome:
    def __init__(self) -> None:
        self.report = types.SimpleNamespace(outcome="passed", longrepr=None, result=["item"])

    def get_result(self):
        return self.report


def _drive(monkeypatch, collector, during=None) -> _Outcome:
    monkeypatch.setattr(desktop_guard._pytest, "Module", _Module)
    outcome = _Outcome()
    hook = desktop_guard._collect_report(collector)
    next(hook)
    if during is not None:
        during()
    with pytest.raises(StopIteration):
        hook.send(outcome)
    return outcome


def test_the_hook_fails_a_module_whose_import_started_a_process(monkeypatch):
    def import_spawns():
        with pytest.raises(PermissionError):
            subprocess.run(["/usr/bin/true"])
    out = _drive(monkeypatch, _Module("tests/x/test_m.py"), import_spawns)
    assert out.report.outcome == "failed" and out.report.result == []
    assert "Importing this test module started a process" in str(out.report.longrepr)
    key = desktop_guard.IMPORT_PREFIX + "tests/x/test_m.py"
    assert [r for r in desktop_guard._REFUSED if r.test == key] == []        # taken onto the report
    assert len(desktop_guard.forget(key)) == 1


def test_the_hook_leaves_a_module_that_started_nothing_alone(monkeypatch):
    out = _drive(monkeypatch, _Module("tests/x/test_ok.py"))
    assert out.report.outcome == "passed" and out.report.result == ["item"]


def test_the_hook_watches_only_module_imports(monkeypatch):
    monkeypatch.setattr(desktop_guard._pytest, "Module", _Module)
    hook = desktop_guard._collect_report(object())           # a directory or package collector
    next(hook)
    assert desktop_guard._IMPORTING == []
    with pytest.raises(StopIteration):
        hook.send(_Outcome())


def test_importing_ends_its_watch_even_when_the_import_raises():
    with pytest.raises(RuntimeError):
        with desktop_guard.importing("tests/x.py"):
            raise RuntimeError("import failed")
    assert desktop_guard._IMPORTING == []


def test_an_unreadable_spawn_during_import_is_still_refused(monkeypatch):
    monkeypatch.setattr(desktop_guard, "_argv", lambda event, args: None)
    with desktop_guard.importing("tests/y.py"):
        with pytest.raises(PermissionError):
            desktop_guard._hook("subprocess.Popen", ("x", ["x"]))
    (refusal,) = desktop_guard.forget(desktop_guard.IMPORT_PREFIX + "tests/y.py")
    assert refusal.command == "(subprocess.Popen)"


def test_a_mixed_failure_text_reads_as_the_desktops():
    import_refusal = desktop_guard.Refusal(desktop_guard.IMPORT_PREFIX + "m", "a", "b")
    test_refusal = desktop_guard.Refusal("t", "c", "d")
    text = desktop_guard.failure_text([import_refusal, test_refusal])
    assert text.startswith("This test tried to act on the operator's desktop")
    assert desktop_guard.failure_text([]).startswith("This test tried to act")


def test_an_ordinary_command_in_a_test_still_runs():
    assert subprocess.run(["/usr/bin/true"]).returncode == 0
    assert _mine() == []


def test_each_failure_text_ends_with_what_to_do():
    on_import = desktop_guard.Refusal(desktop_guard.IMPORT_PREFIX + "m", "a", "b")
    in_test = desktop_guard.Refusal("t", "c", "d")
    assert desktop_guard.failure_text([on_import]).endswith("importing must not run anything.")
    assert desktop_guard.failure_text([in_test]).endswith("stand in for the step that reaches it.")


def test_the_guard_says_what_it_offers():
    names = {}
    exec("from tests.desktop_guard import *", names)
    assert {"importing", "IMPORT_PREFIX", "failure_text", "take", "forget", "install"} <= set(names)
    assert not {"os", "re", "shutil", "subprocess", "sys"} & set(names)    # only what it offers
