"""backend.core.ov_cockpit -- the window in which the operator watches the O+V JARVIS started.

No terminal is ever opened here: the opener is a stand-in that records its
argv. What IS real: the policy as shipped, the script that is written (run
through /bin/sh with hostile arguments, harmless if executed), and the spawn
seam (running a harmless program in place of the opener).
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

from backend.core import ov_cockpit as oc
from backend.core import policy_file

AT_THE_DESK: Dict[str, str] = {"TERM_PROGRAM": "Apple_Terminal"}


@pytest.fixture
def shipped() -> Dict[str, Any]:
    found = oc.policy()
    assert found is not None
    return found


@pytest.fixture
def desk(monkeypatch):
    """An operator at this Mac's own desktop."""
    monkeypatch.setattr(oc, "_on_console", lambda: True)
    monkeypatch.setattr(oc, "_remote", lambda: False)


def with_policy(monkeypatch, **changes: Any) -> None:
    real = policy_file.section("ov_cockpit")
    held = {**real, **changes}
    monkeypatch.setattr(policy_file, "section", lambda name: held if name == "ov_cockpit" else {})


# -- the shipped policy -----------------------------------------------------------------------------------

def test_the_shipped_policy_holds_and_keeps_the_operators_focus(shipped):
    assert shipped["auto_open"] is True and shipped["steal_focus"] is False and shipped["terminal"] == oc.AUTO
    assert shipped["fallback"] in shipped["terminals"] and shipped["reconnect_grace_s"] > 0 < shipped["open_timeout_s"]
    for terminal in shipped["terminals"].values():
        assert terminal.argv.count(oc.SCRIPT) == 1 == terminal.argv_no_focus.count(oc.SCRIPT)
        assert terminal.argv != terminal.argv_no_focus and terminal.term_program


@pytest.mark.parametrize("changes, why", [
    ({"terminal": "xterm"}, "is not auto or one of terminals"),
    ({"fallback": "xterm"}, "is not one of terminals"),
    ({"auto_open": "yes"}, "auto_open is true or false"),
    ({"steal_focus": 0}, "steal_focus is true or false"),
    ({"reconnect_grace_s": 0}, "above zero"),
    ({"open_timeout_s": -1}, "above zero"),
    ({"open_timeout_s": "soon"}, "ValueError"),
    ({"terminals": {"t": {"term_program": "T", "argv": ["open"], "argv_no_focus": ["open", "{script}"]}},
      "fallback": "t"}, "names {script} exactly once"),
    ({"terminals": {"t": {"term_program": "T", "argv": ["open", "{script}", "{script}"],
                          "argv_no_focus": ["open", "{script}"]}}, "fallback": "t"}, "exactly once"),
    ({"terminals": {"t": {"term_program": "T", "argv": ["open --file={script}"],
                          "argv_no_focus": ["open", "{script}"]}}, "fallback": "t"}, "as a whole argument"),
    ({"terminals": {"t": {"term_program": "T", "argv": "open {script}", "argv_no_focus": ["{script}"]}},
      "fallback": "t"}, "is a list of arguments"),
    ({"terminals": {"t": {"term_program": "T", "argv": ["{script}"]}}, "fallback": "t"}, "KeyError"),
])
def test_a_policy_that_does_not_hold_opens_nothing_and_says_why(monkeypatch, caplog, changes, why):
    with_policy(monkeypatch, **changes)
    with caplog.at_level("WARNING", logger=oc.logger.name):
        assert oc.policy() is None
    assert why in caplog.text and "no window is opened" in caplog.text


def test_no_section_or_an_unreadable_policy_is_none(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    assert oc.policy() is None

    def unreadable(name):
        raise OSError("x")
    monkeypatch.setattr(policy_file, "section", unreadable)
    assert oc.policy() is None


# -- which terminal ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("term_program, name", [
    ("Apple_Terminal", "apple_terminal"), ("iTerm.app", "iterm2"), ("iterm.APP", "iterm2"), ("ghostty", "ghostty"),
    ("WezTerm", "wezterm"), ("WarpTerminal", "warp"), ("vscode", "apple_terminal"), ("", "apple_terminal"),
])
def test_auto_is_the_terminal_jarvis_was_started_from_else_the_fallback(shipped, term_program, name):
    assert oc.chosen(shipped, {"TERM_PROGRAM": term_program}).name == name
    assert oc.chosen(shipped, {}).name == shipped["fallback"]


def test_a_named_terminal_is_used_whatever_jarvis_was_started_from(shipped):
    named = {**shipped, "terminal": "ghostty"}
    assert oc.chosen(named, {"TERM_PROGRAM": "iTerm.app"}).name == "ghostty"


def test_the_script_takes_the_placeholders_place_as_one_argument(shipped):
    path = "/Users/example b/Trinity AI/run/ov_cockpit.command"
    for terminal in shipped["terminals"].values():
        quiet = oc.argv_for(terminal, path, steal_focus=False)
        loud = oc.argv_for(terminal, Path(path), steal_focus=True)
        assert quiet.count(path) == 1 == loud.count(path) and oc.SCRIPT not in quiet + loud
        assert len(quiet) == len(terminal.argv_no_focus) and len(loud) == len(terminal.argv)
        assert "-g" in quiet and "-g" not in loud                       # open(1): do not bring to the foreground


# -- the script: every word arrives as written -----------------------------------------------------------------

HOSTILE = ["plain", "two words", "it's", 'say "hi"', "$(touch SHOULD_NOT_EXIST)", "`touch SHOULD_NOT_EXIST`",
           "; touch SHOULD_NOT_EXIST", "a\nb", "$HOME", "*", "--flag=x y", ""]


def test_the_script_runs_its_command_word_for_word_in_the_folder_named(tmp_path):
    folder = tmp_path / "Trinity AI's \"checkout\""
    folder.mkdir()
    show = "import json, os, sys; print(json.dumps([os.getcwd(), sys.argv[1:]]))"
    script = oc.write_script([sys.executable, "-c", show, *HOSTILE], folder, tmp_path / "run dir" / oc.SCRIPT_NAME)
    assert stat.S_IMODE(script.stat().st_mode) == 0o700 and script.read_text().startswith("#!/bin/sh\n")
    done = subprocess.run([str(script)], capture_output=True, text=True, cwd=str(tmp_path), timeout=60)
    assert done.returncode == 0, done.stderr
    cwd, words = json.loads(done.stdout)
    assert os.path.realpath(cwd) == os.path.realpath(folder) and words == HOSTILE
    assert not list(tmp_path.rglob("SHOULD_NOT_EXIST"))
    assert sorted(p.name for p in script.parent.iterdir()) == [oc.SCRIPT_NAME]      # no temporary file left


def test_a_folder_that_is_gone_ends_the_script_before_anything_runs(tmp_path):
    script = oc.write_script([sys.executable, "-c", "open('RAN', 'w')"], tmp_path / "gone", tmp_path / "s.command")
    done = subprocess.run([str(script)], capture_output=True, cwd=str(tmp_path), timeout=60)
    assert done.returncode == 1 and not (tmp_path / "RAN").exists()


def test_writing_again_replaces_the_script_and_a_failed_write_leaves_the_old_one(tmp_path, monkeypatch):
    target = tmp_path / "s.command"
    oc.write_script(["echo", "one"], tmp_path, target)
    oc.write_script(["echo", "two"], tmp_path, target)
    assert "two" in target.read_text() and "one" not in target.read_text()

    def refused(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", refused)
    with pytest.raises(OSError):
        oc.write_script(["echo", "three"], tmp_path, target)
    assert "two" in target.read_text() and [p.name for p in tmp_path.iterdir()] == ["s.command"]


def test_the_window_runs_this_interpreter_not_a_name_on_its_path():
    # `attach --reconnect`: never starts an organism, and waits out a yield (2026-12-01).
    assert oc.command() == [sys.executable, "-m", "backend.core.ouroboros.cli.ov", "attach", "--reconnect"]
    import importlib.util
    assert importlib.util.find_spec("backend.core.ouroboros.cli.ov") is not None


# -- whether ------------------------------------------------------------------------------------------------------

def test_at_the_desk_for_jarviss_own_ready_organism_with_no_cockpit_a_window_is_due(shipped, desk):
    assert oc.refusal(shipped, AT_THE_DESK, adopted=False, attached=0, platform="darwin") == ""


@pytest.mark.parametrize("change, why", [
    ({"adopted": True}, "not started by JARVIS"),
    ({"attached": 1}, "already attached (1)"),
    ({"attached": None}, "did not say whether a cockpit is attached"),
    ({"env": {"PYTEST_CURRENT_TEST": "x"}}, "a test run"),
    ({"env": {"CI": "true"}}, "this is CI"),
    ({"env": {"SSH_CONNECTION": "1.2.3.4 1 5.6.7.8 22"}}, "an SSH session"),
    ({"env": {"SSH_TTY": "/dev/ttys001"}}, "an SSH session"),
    ({"platform": "linux"}, "macOS only"),
    ({"platform": "win32"}, "macOS only"),
])
def test_each_reason_not_to_open_a_window(shipped, desk, change, why):
    args: Dict[str, Any] = {"adopted": False, "attached": 0, "platform": "darwin", "env": AT_THE_DESK, **change}
    env = args.pop("env")
    assert why in oc.refusal(shipped, env, **args)


def test_auto_open_off_comes_before_everything(shipped, desk):
    off = {**shipped, "auto_open": False}
    assert "auto_open" in oc.refusal(off, AT_THE_DESK, adopted=False, attached=0, platform="darwin")


@pytest.mark.parametrize("console, remote, why", [
    (False, False, "no desktop session"), (None, False, "could not be told"), (True, True, "driven remotely"),
])
def test_a_desktop_nobody_sits_at_or_that_cannot_be_told_gets_no_window(shipped, monkeypatch, console, remote, why):
    monkeypatch.setattr(oc, "_on_console", lambda: console)
    monkeypatch.setattr(oc, "_remote", lambda: remote)
    assert why in oc.refusal(shipped, AT_THE_DESK, adopted=False, attached=0, platform="darwin")


def test_a_session_that_cannot_be_read_gets_no_window(shipped, monkeypatch):
    def broken():
        raise RuntimeError("Quartz")
    monkeypatch.setattr(oc, "_remote", lambda: False)
    monkeypatch.setattr(oc, "_on_console", broken)
    assert "could not be read (RuntimeError)" in oc.refusal(shipped, AT_THE_DESK, adopted=False, attached=0,
                                                              platform="darwin")


def test_this_test_run_itself_is_refused_by_the_real_environment(shipped):
    assert "a test run" in oc.refusal(shipped, os.environ, adopted=False, attached=0, platform="darwin")


# -- opening ---------------------------------------------------------------------------------------------------------

class Opener:
    def __init__(self, code: Optional[int] = 0, said: str = "") -> None:
        self.code, self.said, self.calls = code, said, []                # type: ignore[var-annotated]

    def __call__(self, argv: Sequence[str], timeout_s: float) -> Tuple[Optional[int], str]:
        self.calls.append((list(argv), timeout_s))
        return self.code, self.said


def opened(tmp_path, opener, *, env=AT_THE_DESK, adopted=False, attached: Optional[int] = 0) -> oc.Outcome:
    return asyncio.run(oc.open_cockpit(adopted=adopted, attached=attached, env=env, cwd=tmp_path,
                                       script=tmp_path / "run" / oc.SCRIPT_NAME, run=opener))


def test_it_writes_the_script_and_asks_the_chosen_terminal_to_open_it_without_the_focus(tmp_path, desk, shipped):
    opener = Opener()
    outcome = opened(tmp_path, opener, env={"TERM_PROGRAM": "iTerm.app"})
    script = tmp_path / "run" / oc.SCRIPT_NAME
    assert outcome == oc.Outcome(True, "opened in iterm2", "iterm2")
    assert opener.calls == [(["open", "-g", "-a", "iTerm", str(script)], shipped["open_timeout_s"])]
    assert f"cd {tmp_path}" in script.read_text() and "backend.core.ouroboros.cli.ov" in script.read_text()


def test_steal_focus_true_uses_the_focus_taking_argv(tmp_path, desk, monkeypatch):
    with_policy(monkeypatch, steal_focus=True)
    opener = Opener()
    assert opened(tmp_path, opener).opened and "-g" not in opener.calls[0][0]


@pytest.mark.parametrize("kw, why", [({"adopted": True}, "not started by JARVIS"), ({"attached": 2}, "already attached"),
                                     ({"env": {"SSH_TTY": "x"}}, "SSH")])
def test_refused_nothing_is_written_and_nothing_is_run(tmp_path, desk, kw, why):
    opener = Opener()
    outcome = opened(tmp_path, opener, **kw)
    assert not outcome.opened and why in outcome.why and opener.calls == [] and not (tmp_path / "run").exists()


@pytest.mark.parametrize("code, said, why", [
    (1, "Unable to find application named 'iTerm'", "Unable to find application named 'iTerm'"),
    (1, "", "exit 1"), (None, "did not finish in 15 s", "did not finish in 15 s"), (None, "", "no exit code"),
])
def test_an_opener_that_fails_is_said_and_never_raised(tmp_path, desk, code, said, why):
    outcome = opened(tmp_path, Opener(code, said))
    assert not outcome.opened and outcome.terminal == "apple_terminal"
    assert outcome.why == f"apple_terminal could not be asked to open it: {why}"


def test_anything_that_breaks_is_an_outcome_and_a_cancellation_is_not_swallowed(tmp_path, desk, monkeypatch):
    def explode(argv, timeout_s):
        raise PermissionError("not permitted")
    outcome = opened(tmp_path, explode)
    assert outcome == oc.Outcome(False, "not opened: PermissionError: not permitted")

    def cancelled(argv, timeout_s):
        raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        opened(tmp_path, cancelled)
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    assert opened(tmp_path, Opener()) == oc.Outcome(False, "ov_cockpit is not in the policy, or does not hold")


def test_the_default_script_is_in_the_runtime_folder_and_the_default_folder_is_the_checkout(tmp_path, desk, monkeypatch):
    from backend.core.ouroboros.cli import thin_client
    from backend.core.state_dirs import get as state_dirs
    assert oc.script_path() == state_dirs().runtime_dir / oc.SCRIPT_NAME
    monkeypatch.setattr(oc, "script_path", lambda: tmp_path / "default.command")
    opener = Opener()
    outcome = asyncio.run(oc.open_cockpit(adopted=False, attached=0, env=AT_THE_DESK, run=opener))
    assert outcome.opened and opener.calls[0][0][-1] == str(tmp_path / "default.command")
    assert f"cd {__import__('shlex').quote(str(thin_client.repo_root()))} " in (tmp_path / "default.command").read_text()


# -- the real opener, running a harmless program through the spawn seam ----------------------------------------------

def test_the_opener_runs_through_the_seam_and_reports_exit_and_what_it_said():
    ok = [sys.executable, "-c", "pass"]
    bad = [sys.executable, "-c", "import sys; sys.stderr.write('no such terminal\\n'); sys.exit(3)"]
    slow = [sys.executable, "-c", "import time; time.sleep(30)"]
    assert oc._run(ok, 30.0) == (0, "")
    assert oc._run(bad, 30.0) == (3, "no such terminal")
    assert oc._run(slow, 0.5) == (None, "did not finish in 0.5 s")


def test_the_opener_goes_through_the_spawn_seam(monkeypatch):
    from backend.core import spawn_seam
    seen: List[Any] = []
    real = spawn_seam.spawn

    def recording(argv, **kw):
        seen.append((list(argv), kw.get("stdin"), kw.get("start_new_session")))
        return real(argv, **kw)
    monkeypatch.setattr(spawn_seam, "spawn", recording)
    assert oc._run([sys.executable, "-c", "pass"], 30.0)[0] == 0
    assert seen == [([sys.executable, "-c", "pass"], subprocess.DEVNULL, True)]


# -- what mutation testing showed was unpinned ---------------------------------------------------------------------

def test_the_desk_is_asked_of_the_one_authority_for_each_question(monkeypatch):
    from backend.core import host_platform, operator_presence
    monkeypatch.setattr(operator_presence, "_macos_session_on_console", lambda: "console-answer")
    monkeypatch.setattr(host_platform, "remote_session", lambda: "remote-answer")
    assert oc._on_console() == "console-answer" and oc._remote() == "remote-answer"


def test_an_opener_that_does_not_finish_is_ended_not_left_running(tmp_path):
    from backend.core.process_identity import pid_alive
    mark = tmp_path / "pid"
    slow = [sys.executable, "-c", f"import os, time; open({str(mark)!r}, 'w').write(str(os.getpid())); time.sleep(60)"]
    import time
    began = time.monotonic()
    assert oc._run(slow, 3.0) == (None, "did not finish in 3 s")
    assert time.monotonic() - began < 30                                 # ended by us, not by its own minute
    assert not pid_alive(int(mark.read_text()))


def test_the_scripts_folder_is_made_however_deep(tmp_path):
    script = oc.write_script(["true"], tmp_path, tmp_path / "a" / "b" / "c" / oc.SCRIPT_NAME)
    assert script.is_file()
    with pytest.raises(Exception):
        oc.Outcome(True, "x").opened = False                             # an outcome is not edited afterwards
    with pytest.raises(Exception):
        oc.Terminal("t", "T", ("{script}",), ("{script}",)).name = "u"


# -- one window: the organism's count and the window's own lock ------------------------------------------------------

def test_a_window_that_is_still_running_gets_no_second_one(shipped, desk):
    assert "still running" in oc.refusal(shipped, AT_THE_DESK, adopted=False, attached=0, window=True,
                                         platform="darwin")
    assert "already attached" in oc.refusal(shipped, AT_THE_DESK, adopted=False, attached=1, window=True,
                                            platform="darwin")


HOLDER = ("import sys, time; sys.path.insert(0, {root!r}); from backend.core import ov_cockpit as oc; "
          "print(oc.hold_window(), flush=True); time.sleep(120)")


def test_the_window_holds_its_lock_for_as_long_as_its_process_lives(tmp_path):
    from backend.core.ouroboros.cli import thin_client
    lock = tmp_path / "run" / oc.LOCK_NAME
    assert oc.window_alive(lock) is False                                 # never opened
    holder = subprocess.Popen([sys.executable, "-B", "-c", HOLDER.format(root=str(thin_client.repo_root()))],
                              env={**os.environ, oc.LOCK_ENV: str(lock)}, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "True"
        assert oc.window_alive(lock) is True and oc.window_alive(lock) is True     # asking does not take it
    finally:
        holder.kill()
        holder.wait()
    assert oc.window_alive(lock) is False                                 # the process is gone: so is its claim
    assert lock.exists()


def test_ov_outside_a_jarvis_window_holds_nothing_and_a_second_holder_is_refused(tmp_path, monkeypatch):
    assert oc.hold_window({}) is False and oc.hold_window({oc.LOCK_ENV: "  "}) is False
    lock = tmp_path / "w"
    monkeypatch.setattr(oc, "_HELD", [])
    assert oc.hold_window({oc.LOCK_ENV: str(lock)}) is True and len(oc._HELD) == 1
    assert oc.window_alive(lock) is True
    assert oc.hold_window({oc.LOCK_ENV: str(lock)}) is False and len(oc._HELD) == 1
    oc._HELD.pop().close()
    assert oc.window_alive(lock) is False
    assert oc.hold_window({oc.LOCK_ENV: str(tmp_path)}) is False          # a folder is not a lock
    assert oc.window_alive(tmp_path / "missing") is False


def test_the_default_lock_is_in_the_runtime_folder(monkeypatch):
    from backend.core.state_dirs import get as state_dirs
    assert oc.lock_path() == state_dirs().runtime_dir / oc.LOCK_NAME
    seen: List[Any] = []
    monkeypatch.setattr(oc, "lock_path", lambda: seen.append(1) or Path("/nonexistent/lock"))
    assert oc.window_alive() is False and seen == [1]


def test_the_script_tells_its_ov_where_the_lock_is_and_a_running_window_stops_a_second(tmp_path, desk, monkeypatch):
    lock = tmp_path / "run" / "the lock"
    opener = Opener()
    outcome = asyncio.run(oc.open_cockpit(adopted=False, attached=0, env=AT_THE_DESK, cwd=tmp_path,
                                          script=tmp_path / "run" / oc.SCRIPT_NAME, lock=lock, run=opener))
    assert outcome.opened
    text = (tmp_path / "run" / oc.SCRIPT_NAME).read_text()
    assert f"export {oc.LOCK_ENV}='{lock}'\n" in text and text.index("export") < text.index("cd ")
    monkeypatch.setattr(oc, "_HELD", [])
    assert oc.hold_window({oc.LOCK_ENV: str(lock)})                       # the window's ov is running
    again = asyncio.run(oc.open_cockpit(adopted=False, attached=0, env=AT_THE_DESK, cwd=tmp_path,
                                        script=tmp_path / "run" / oc.SCRIPT_NAME, lock=lock, run=opener))
    oc._HELD.pop().close()
    assert again == oc.Outcome(False, "the cockpit window JARVIS opened is still running") and len(opener.calls) == 1


def test_exports_are_quoted_and_a_name_that_is_not_a_variable_is_refused(tmp_path):
    show = "import json, os; print(json.dumps([os.environ['A_B'], os.environ['C']]))"
    script = oc.write_script([sys.executable, "-c", show], tmp_path, tmp_path / "s.command",
                             env={"A_B": "x y; touch SHOULD_NOT_EXIST", "C": "$(touch SHOULD_NOT_EXIST)"})
    done = subprocess.run([str(script)], capture_output=True, text=True, timeout=60)
    assert json.loads(done.stdout) == ["x y; touch SHOULD_NOT_EXIST", "$(touch SHOULD_NOT_EXIST)"]
    assert not list(tmp_path.rglob("SHOULD_NOT_EXIST"))
    with pytest.raises(ValueError):
        oc.write_script(["true"], tmp_path, tmp_path / "t.command", env={"A; touch SHOULD_NOT_EXIST": "1"})
    assert not (tmp_path / "t.command").exists()


@pytest.fixture
def sock():
    import shutil
    import tempfile
    folder = tempfile.mkdtemp(prefix="ovc", dir="/tmp")
    yield Path(folder) / "a.sock"
    shutil.rmtree(folder, ignore_errors=True)


@pytest.mark.parametrize("first_line, count", [
    (b'{"type":"hydration","cockpits":0}\n', 0), (b'{"type":"hydration","cockpits":2}\n', 2),
    (b'{"type":"hydration"}\n', None), (b'{"cockpits":true}\n', None), (b'{"cockpits":-1}\n', None),
    (b'{"cockpits":"1"}\n', None), (b'[1]\n', None), (b'not json\n', None), (b'', None),
])
def test_the_count_is_the_organisms_own_first_frame_or_nothing(sock, first_line, count):
    async def go():
        async def serve(reader, writer):
            writer.write(first_line)
            await writer.drain()
            writer.close()
        server = await asyncio.start_unix_server(serve, path=str(sock))
        try:
            return await oc.attached(sock, timeout_s=5.0)
        finally:
            server.close()
            await server.wait_closed()
    assert asyncio.run(go()) == count


def test_an_organism_that_does_not_answer_or_is_not_there_says_nothing(sock):
    async def go():
        async def silent(reader, writer):
            await asyncio.sleep(30)
        server = await asyncio.start_unix_server(silent, path=str(sock))
        try:
            return await oc.attached(sock, timeout_s=0.3)
        finally:
            server.close()
    assert asyncio.run(go()) is None
    assert asyncio.run(oc.attached(sock.parent / "nobody.sock", timeout_s=0.3)) is None


def test_the_real_bridge_counts_declared_cockpits_and_not_the_one_asking(sock):
    from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachBridge, CockpitAttachClient

    async def go():
        bridge = CockpitAttachBridge(path=sock, truth_provider=lambda: {}, truth_paths=lambda: [])
        assert await bridge.start()
        before = await oc.attached(sock, timeout_s=5.0)
        again = await oc.attached(sock, timeout_s=5.0)                     # asking twice did not count the asker
        client = CockpitAttachClient(path=sock)
        assert await client.connect()
        quiet = await oc.attached(sock, timeout_s=5.0)                     # a cockpit says where it left off at once
        client._writer.write(b'{"type":"caps","cols":80,"rows":24}\n')    # a cockpit declares its display
        await client._writer.drain()
        for _ in range(400):
            if bridge._spoke:
                break
            await asyncio.sleep(0.01)
        during = await oc.attached(sock, timeout_s=5.0)
        await client.close()
        for _ in range(400):
            if not bridge._spoke:
                break
            await asyncio.sleep(0.01)
        after = await oc.attached(sock, timeout_s=5.0)
        await bridge.stop()
        return before, again, quiet, during, after
    assert asyncio.run(go()) == (0, 0, 1, 1, 0)                            # the asker is never counted


# -- what the second mutation pass showed was unpinned ------------------------------------------------------------

def test_asking_about_a_lock_creates_nothing_and_a_lock_that_cannot_be_asked_is_not_alive(tmp_path, monkeypatch):
    assert oc.window_alive(tmp_path / "missing") is False and not (tmp_path / "missing").exists()
    assert oc.window_alive(tmp_path) is False                              # a folder: cannot be opened as a lock
    deep = tmp_path / "a" / "b" / "c" / "lock"
    monkeypatch.setattr(oc, "_HELD", [])
    assert oc.hold_window({oc.LOCK_ENV: str(deep)}) is True and oc.window_alive(deep) is True
    oc._HELD.pop().close()


def test_asking_the_count_closes_its_connection_and_a_cancellation_passes_through(sock):
    async def go():
        ended = asyncio.Event()

        async def serve(reader, writer):
            writer.write(b'{"cockpits":0}\n')
            await writer.drain()
            await reader.read()                                           # returns when the asker closes
            ended.set()
            writer.close()
        server = await asyncio.start_unix_server(serve, path=str(sock))
        try:
            assert await oc.attached(sock, timeout_s=5.0) == 0
            await asyncio.wait_for(ended.wait(), 5.0)
        finally:
            server.close()

        async def silent(reader, writer):
            await asyncio.sleep(30)
        quiet = Path(str(sock) + "2")
        server = await asyncio.start_unix_server(silent, path=str(quiet))
        asking = asyncio.ensure_future(oc.attached(quiet, timeout_s=30.0))
        await asyncio.sleep(0.2)
        asking.cancel()
        try:
            await asking
        except asyncio.CancelledError:
            return True
        finally:
            server.close()
        return False
    assert asyncio.run(go()) is True
