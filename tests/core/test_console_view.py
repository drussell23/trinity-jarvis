"""The supervisor's terminal is a view; the session log is the record.

2026-10-14 18:30 boot: 1,756 INFO lines from about a hundred modules
scrolled above the status region, so the user could not follow the boot or
see what JARVIS did with a command. And halfway through every boot the
backend's ``enable_ml_logging`` removed every root handler -- the kernel's
terminal handler and the IPC stream to an attached viewer -- so the terminal
switched to whatever format a leftover basicConfig installed.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import sys
import time

import pytest

from backend.core.log_queue import flush_all

from backend.core import console_view as cv
from backend.core.boot_timeline import BootTimeline


@pytest.fixture(autouse=True)
def _fresh_view(monkeypatch):
    monkeypatch.delenv("JARVIS_UI_VERBOSITY", raising=False)
    monkeypatch.setattr(cv, "_override", None)
    monkeypatch.setattr(cv, "_store", None)
    monkeypatch.setattr(cv, "_expanded", set())
    monkeypatch.setattr(cv, "_withheld", type(cv._withheld)(maxlen=cv._withheld.maxlen))
    yield


# ------------------------------------------------------------------ the view
def test_the_normal_view_shows_warnings_and_the_narrative_only():
    assert cv.verbosity() == "ops"
    assert not cv.shows(logging.INFO) and cv.shows(logging.WARNING)
    assert cv.shows(logging.DEBUG, tone="done")


def test_the_view_follows_the_existing_verbosity_setting(monkeypatch):
    monkeypatch.setenv("JARVIS_UI_VERBOSITY", "summary")
    assert not cv.shows(logging.WARNING) and cv.shows(logging.ERROR)
    monkeypatch.setenv("JARVIS_UI_VERBOSITY", "debug")
    assert cv.shows(logging.DEBUG)


def test_the_view_cycles_at_runtime_and_wraps():
    assert [cv.cycle_verbosity() for _ in range(3)] == ["debug", "summary", "ops"]


def test_a_multi_line_reply_stays_under_its_glyph():
    line = cv.render("I can see your screen.\nVisible: two windows", "reply", color=False)
    assert line == "⏺ I can see your screen.\n  Visible: two windows"
    assert cv.phase_title("clean_slate") == "Clean slate"


# ------------------------------------------------ the terminal and the record
class _Terminal(io.StringIO):
    def isatty(self):
        return True

    def fileno(self):
        return 1


@pytest.fixture
def wired(monkeypatch):
    """configure_context_logging on an interactive terminal with a session log.

    Returns a function that (re)wires: pytest replaces sys.stdout again
    between fixture setup and the test body, so the wiring happens in the
    body, where the test's stdout is the one in force."""
    from backend.core import session_log, supervisor_ipc
    terminal, log = _Terminal(), io.StringIO()
    tee = session_log._Tee(terminal, log)
    monkeypatch.setattr(supervisor_ipc.os, "isatty", lambda fd: True)
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level

    def wire():
        monkeypatch.setattr(sys, "stdout", tee)
        supervisor_ipc.configure_context_logging()
        return terminal, log
    try:
        yield wire
    finally:
        root.handlers, root.level = saved_handlers, saved_level


def test_the_terminal_is_quiet_while_the_session_log_keeps_everything(wired):
    terminal, log = wired()
    logging.getLogger("backend.some.module").info("a detail nobody needs to watch")
    logging.getLogger("backend.some.module").warning("something needs attention")
    cv.narrate("Preflight", "done", suffix="15.7s")
    flush_all()                                     # the writer thread has written them (core.log_queue)
    shown, kept = terminal.getvalue(), log.getvalue()
    assert "a detail nobody needs" not in shown and "a detail nobody needs" in kept
    assert "something needs attention" in shown and "something needs attention" in kept
    assert "✓" in shown and "Preflight" in shown and "Preflight" in kept
    assert "\x1b[" not in kept                      # the record carries no escape codes
    assert shown.count("something needs attention") == 1 and kept.count("something needs") == 1


def test_switching_to_the_full_view_shows_everything_from_the_next_line(wired):
    terminal, _ = wired()
    cv.set_verbosity("debug")
    logging.getLogger("backend.some.module").info("now visible")
    flush_all()
    assert "now visible" in terminal.getvalue()


def test_configuring_twice_does_not_double_any_line(wired):
    wired()
    terminal, log = wired()
    logging.getLogger("x").warning("once")
    flush_all()
    assert terminal.getvalue().count("once") == 1 and log.getvalue().count("once") == 1


def test_enabling_ml_logging_leaves_the_hosts_handlers_alone(monkeypatch):
    sys.path.insert(0, "backend")
    try:
        import enable_ml_logging as eml
    finally:
        sys.path.remove("backend")
    sentinel = logging.NullHandler()
    root = logging.getLogger()
    root.addHandler(sentinel)
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    try:
        first = eml.configure_ml_logging()
        assert eml.configure_ml_logging() is first          # once per process
        assert sentinel in root.handlers
        assert "REAL-TIME LOGGING ENABLED" not in out.getvalue()
        ml = logging.getLogger("ml_models")
        assert not any(isinstance(h, logging.StreamHandler) for h in ml.handlers)
    finally:
        root.removeHandler(sentinel)


def test_every_writer_reads_the_same_on_the_terminal(monkeypatch):
    """One line format, whoever logged it: the level's glyph, what was said,
    then who said it. (The kernel's lines were "⚠ +1801ms │ ⚠ [Kernel] ..."
    beside a module's "22:35:00.253  WARNING  backend.core.x  ...".)"""
    monkeypatch.setenv("JARVIS_UI_VERBOSITY", "ops")

    def record(name, level, message):
        return logging.LogRecord(name, level, __file__, 1, message, None, None)

    module = cv.render_plain(record("backend.core.redis_client", logging.WARNING, "Redis refused"), color=False)
    kernel = cv.render_plain(record("jarvis.kernel", logging.WARNING, "[Kernel] Docker is not running"), color=False)
    assert module == "⚠ Redis refused  redis_client"
    assert kernel == "⚠ [Kernel] Docker is not running"         # its tag already names it
    assert cv.render_plain(record("backend.vision.lean_loop", logging.ERROR, "HTTP 503"), color=False) \
        == "✗ HTTP 503  lean_loop"
    two = cv.render_plain(record("a.b", logging.WARNING, "first\nsecond"), color=False).splitlines()
    assert two == ["⚠ first  b", "  second"]                     # continuation sits under the text
    monkeypatch.setenv("JARVIS_UI_VERBOSITY", "debug")
    full = cv.render_plain(record("a.b", logging.INFO, "detail"), color=False)
    assert full.startswith("· detail  b · ") and full[-8:].count(":") == 2   # the full-log view adds the time


# --------------------------------------------------------- the boot checklist
def test_the_region_shows_running_phases_and_what_comes_next(tmp_path):
    import json
    from backend.core.supervisor import elite_dashboard as ed
    store = tmp_path / "t.json"
    store.write_text(json.dumps({"boots": 3, "total": 100, "milestones": {
        "preflight:start": 0, "preflight:end": 15, "backend:start": 15, "backend:end": 50,
        "frontend:start": 90, "frontend:end": 95}}))
    now = time.time()
    tl = BootTimeline(origin=now - 20, store=store)
    tl.phase_started("preflight", now - 20)
    tl.phase_ended("preflight", now - 5)
    tl.phase_started("backend", now - 5)
    lines = [str(line) for line in ed._boot_checklist_lines(tl)]
    assert lines[0].endswith(("5.0s", "5.1s")) and "Backend" in lines[0]
    assert lines[-1] == "○ next: Frontend"


def test_a_finished_phase_becomes_one_checklist_line(monkeypatch):
    import importlib
    us = importlib.import_module("unified_supervisor")
    said = []
    monkeypatch.setattr(cv, "narrate", lambda text, tone="note", suffix="", **kw: said.append((text, tone, suffix)))
    renderer = us.RichCliRenderer(no_animation=True)
    renderer.start()
    t0 = time.time()
    renderer.handle_event(us.SupervisorEvent(event_type=us.SupervisorEventType.PHASE_START,
                                             timestamp=t0, message="", phase="clean_slate",
                                             correlation_id="c1"))
    renderer.handle_event(us.SupervisorEvent(event_type=us.SupervisorEventType.PHASE_END,
                                             timestamp=t0 + 18.4, message="", phase="clean_slate",
                                             correlation_id="c1", duration_ms=18400))
    assert said == [("Clean slate", "done", "18s")]


def test_keys_run_their_binding_and_other_keys_do_nothing():
    pressed = []
    keys = cv.ConsoleKeys({"v": lambda: pressed.append("v"), "e": lambda: pressed.append("e")})
    for ch in "xVqeE":
        keys.handle(ch)
    assert pressed == ["v", "e", "e"]
    assert set(cv.key_bindings()) == {"v", "e"}


def _keys_on_a_terminal(monkeypatch, pressed, poll_s=0.25):
    """A listener on a real pseudo-terminal, already answering keys: (keys,
    the terminal's far end)."""
    import os
    import pty
    far, near = pty.openpty()
    monkeypatch.setattr(sys, "stdin", os.fdopen(near, "r", closefd=True))
    import termios
    keys = cv.ConsoleKeys({"v": lambda: pressed.append(time.monotonic())}, poll_s=poll_s)
    assert keys.start()
    deadline = time.monotonic() + 2                  # a key typed before it listens would be echoed
    while termios.tcgetattr(near)[3] & termios.ICANON and time.monotonic() < deadline:
        time.sleep(0.005)
    os.write(far, b"v")
    deadline = time.monotonic() + 2
    while not pressed and time.monotonic() < deadline:
        time.sleep(0.005)
    assert pressed, "a live terminal's key was not answered"
    return keys, far


def _ended_within(keys, seconds):
    thread, t0 = keys._thread, time.monotonic()
    thread.join(timeout=seconds)
    return not thread.is_alive(), time.monotonic() - t0


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX terminal")
def test_a_closed_terminal_ends_the_key_listener_instead_of_spinning(monkeypatch):
    """2026-12-27, three shutdowns of three: the window JARVIS ran in was
    closed, every read of it answered "nothing, and there never will be", and
    the listener asked again at once -- 950 ms of CPU a second until the
    150 s shutdown deadline ended the process."""
    import os
    pressed, reads = [], []
    keys, far = _keys_on_a_terminal(monkeypatch, pressed)
    real_read = os.read
    monkeypatch.setattr(cv.os, "read", lambda fd, n: (reads.append(1), real_read(fd, n))[1])
    reads.clear()
    os.close(far)                                   # the window closes
    ended, took = _ended_within(keys, 2.0)
    assert ended and took < 0.05, f"the listener outlived its terminal ({took * 1000:.0f} ms)"
    assert len(reads) <= 3, f"{len(reads)} reads of a terminal that had closed"
    assert not cv.keys_listening() or keys._bindings is not None


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX terminal")
def test_stopping_the_key_listener_does_not_wait_out_its_poll(monkeypatch):
    import os
    keys, far = _keys_on_a_terminal(monkeypatch, [], poll_s=5.0)   # a stop is not a poll away
    time.sleep(0.05)                                 # it is waiting for the next key
    try:
        t0 = time.monotonic()
        keys.stop()
        assert time.monotonic() - t0 < 0.05
    finally:
        os.close(far)


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX terminal")
def test_a_terminal_that_cannot_be_restored_does_not_raise_in_the_listener(monkeypatch):
    """The window is gone when the listener puts the terminal back as it was."""
    import os
    import termios
    keys, far = _keys_on_a_terminal(monkeypatch, [])
    failed = []
    monkeypatch.setattr(cv.threading, "excepthook", lambda args: failed.append(args.exc_type))

    def gone(*_a, **_k):
        raise termios.error(5, "Input/output error")
    monkeypatch.setattr(termios, "tcsetattr", gone)
    os.close(far)
    assert _ended_within(keys, 2.0)[0] and not failed


_LISTENER_CHILD = """
import os, sys, threading, time
sys.path.insert(0, {repo!r})
{before}
from backend.core import console_view as cv
heard = []
keys = cv.ConsoleKeys({{"v": lambda: heard.append("v")}})
assert keys.start()
deadline = time.monotonic() + 1.5
while not heard and time.monotonic() < deadline:        # the test types "v" meanwhile
    time.sleep(0.02)
t0 = time.monotonic()
keys.stop()
print("heard", len(heard), "stopped_in", round(time.monotonic() - t0, 3),
      "left_behind", threading.active_count() - 1, flush=True)
os._exit(0)
"""

#: The listener as it was: the terminal's mode changed "once its output has drained".
_THE_OLD_WAY = ("import termios, tty\n"
                "_now = tty.setcbreak\n"
                "tty.setcbreak = lambda fd, when=termios.TCSAFLUSH: _now(fd, termios.TCSADRAIN)\n")


def _let_go(far: int) -> None:
    """Read what the terminal has to say: whatever waits for that is let go."""
    os.set_blocking(far, False)
    try:
        while os.read(far, 65536):
            pass
    except (BlockingIOError, OSError):
        pass


def _listener_on_an_unread_terminal(before: str = "", limit_s: float = 10.0) -> dict:
    """A key listener in a process of its own, on a terminal whose output
    nobody reads, while "v" is typed -> what it reports: keys heard, how long
    its stop took, threads it left behind.

    THIS side holds the terminal's other end, so a child that does not end is
    let go by reading that end -- the test can never leave a process that
    cannot be ended (the run that found this, 2026-12-27, held both ends in
    one process: it is still there)."""
    import pty
    import subprocess
    from pathlib import Path
    far, near = pty.openpty()
    os.write(far, b"typed before anything listens\n")             # echoed back: output that is never read
    script = _LISTENER_CHILD.format(repo=str(Path(__file__).resolve().parents[2]), before=before)
    child = subprocess.Popen([sys.executable, "-c", script], stdin=near,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    os.close(near)
    try:
        ends = time.monotonic() + limit_s
        while child.poll() is None and time.monotonic() < ends:
            os.write(far, b"v")
            time.sleep(0.1)
        if child.poll() is None:
            _let_go(far)
        try:
            out, err = child.communicate(timeout=limit_s)
        except subprocess.TimeoutExpired:
            child.kill()
            out, err = child.communicate()
    finally:
        os.close(far)
    words = out.split()
    assert len(words) == 6, f"the listener did not report: {out!r} {err[-1500:]}"
    return {"heard": int(words[1]), "stopped_in": float(words[3]), "left_behind": int(words[5])}


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX terminal")
def test_a_terminal_whose_output_is_not_read_still_has_its_keys_and_a_clean_stop():
    """The listener changed the terminal's mode "once its output has
    drained". Output nobody reads (a pty left unread; a terminal paused with
    Ctrl-S) never drains: the listener thread waited there for good -- no key
    was answered, and its stop waited a second for it and left it behind.
    The mode is changed NOW, both times."""
    report = _listener_on_an_unread_terminal()
    assert report["heard"] >= 1, "no key was answered"
    assert report["stopped_in"] < 0.5 and report["left_behind"] == 0, report


@pytest.mark.skipif(sys.platform != "darwin",
                    reason="the freeze is macOS's: its pty waits for a reader before a drain returns; "
                           "Linux's does not (4 of 4 runs heard the key the old way, 2026-12-27)")
def test_the_freeze_is_real_and_the_test_above_would_see_it():
    """Deliberately the old way, in the same harness: the listener never
    listens and never ends. (Without this, the test above passing says
    nothing: the freeze was first met by accident.)"""
    report = _listener_on_an_unread_terminal(before=_THE_OLD_WAY)
    assert report["heard"] == 0, "the old way answered a key: this harness does not make the freeze"
    assert report["stopped_in"] >= 0.9 and report["left_behind"] == 1, report


# --------------------------------------------------------------- the transcript
def test_a_command_reads_as_a_transcript(monkeypatch):
    from backend.api import unified_command_processor as ucp
    said = []
    monkeypatch.setattr(cv, "narrate", lambda text, tone="note", suffix="", **kw: said.append((tone, text)))
    proc = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    proc._dedup_cache, proc._dedup_inflight, proc._dedup_ttl, proc._dedup_max = {}, {}, 60.0, 10
    proc.context = ucp.UnifiedContext(conversation_history=[])

    async def pipeline(text, **_kw):
        await asyncio.sleep(0.01)
        return {"success": True, "response": "I searched Google for dogs.",
                "facts": ['Opened https://www.google.com/search?q=dogs; its window "dogs - Google" is in front']}

    monkeypatch.setattr(proc, "_execute_command_pipeline", pipeline)

    async def go():
        await asyncio.gather(proc.process_command("search for dogs", request_id="c1"),
                             proc.process_command("search for dogs", request_id="c1"))
    asyncio.run(go())
    assert [tone for tone, _ in said] == ["command", "reply", "detail"]     # once, not per resend
    assert said[0][1] == "search for dogs" and "dogs - Google" in said[2][1]


def test_a_failed_command_says_so(monkeypatch):
    from backend.api import unified_command_processor as ucp
    said = []
    monkeypatch.setattr(cv, "narrate", lambda text, tone="note", suffix="", **kw: said.append((tone, text)))
    ucp.UnifiedCommandProcessor._narrate_outcome(
        {"success": False, "response": "Started Firefox, but no window of it appeared"}, 12.0)
    assert said == [("failed", "Started Firefox, but no window of it appeared")]


# ------------------------------------------------------------------ the viewer
def test_an_attached_viewer_shows_the_same_view(capsys):
    from backend.core.supervisor_ipc import _render_event
    _render_event({"type": "log", "level": "INFO", "logger": "x", "msg": "hidden detail"}, color=True)
    _render_event({"type": "log", "level": "WARNING", "logger": "x", "msg": "a warning"}, color=True)
    _render_event({"type": "log", "level": "INFO", "logger": cv.NARRATIVE_LOGGER,
                   "msg": "search for dogs", "tone": "command"}, color=True)
    out = capsys.readouterr().out
    assert "hidden detail" not in out and "a warning" in out
    assert "›" in out and "search for dogs" in out
    _render_event({"type": "log", "level": "INFO", "logger": "x", "msg": "piped"}, color=False)
    assert "piped" in capsys.readouterr().out                # a pipe still gets every event


def test_a_viewer_folds_a_phase_it_receives_with_its_lines(capsys):
    from backend.core.supervisor_ipc import _render_event
    _render_event({"type": "log", "level": "INFO", "logger": cv.NARRATIVE_LOGGER, "msg": "Preflight",
                   "tone": "done", "suffix": "15s", "body": "line 1\nline 2"}, color=True)
    out = capsys.readouterr().out
    assert "Preflight" in out and "+2 lines" in out and "line 1" not in out


# ------------------------------------------------------------------- folds
def test_a_long_reply_folds_after_a_few_lines_and_names_its_ref(monkeypatch):
    monkeypatch.setenv("JARVIS_CONSOLE_FOLD_LINES", "2")
    text = "I can see your screen.\nA browser\nA terminal\nVS Code\nThe taskbar"
    shown = cv.render(text, "reply", color=False).splitlines()
    assert shown[:2] == ["⏺ I can see your screen.", "  A browser"]
    assert shown[2] == "  … +3 lines (e to expand · fd-1)" and len(shown) == 3
    assert cv.fold_store().lookup("fd-1").body == text            # the whole text, kept


def test_a_short_reply_and_what_the_user_typed_never_fold(monkeypatch):
    monkeypatch.setenv("JARVIS_CONSOLE_FOLD_LINES", "2")
    assert "…" not in cv.render("Done.", "reply", color=False)
    assert "…" not in cv.render("a\nb\nc\nd", "command", color=False)
    assert len(cv.fold_store()) == 0


def test_a_finished_phase_carries_the_lines_logged_while_it_ran():
    cv._withheld.extend([(10.0, "before"), (11.0, "during 1"), (12.0, "during 2"), (14.0, "after")])
    body = "\n".join(cv.withheld_between(11.0, 13.0))
    shown = cv.render("Preflight", "done", color=False, suffix="2.0s", body=body).splitlines()
    # The fold rides on the line itself: a second line under every phase was
    # half the boot checklist. (The key that opens it is in the region's footer.)
    assert shown == ["✓ Preflight  2.0s · +2 lines fd-1"]
    assert cv.fold_store().lookup("fd-1").body == "during 1\nduring 2"


def test_expanding_opens_the_newest_fold_first_then_goes_back(monkeypatch):
    opened = []
    monkeypatch.setattr(cv, "narrate", lambda text, tone="note", **kw: opened.append((tone, text, kw)))
    cv.render("Clean slate", "done", body="old line")
    cv.render("Preflight", "done", body="new line")
    assert cv.expand_latest() == "fd-2" and cv.expand_latest() == "fd-1"
    assert cv.expand_latest() is None
    assert [t for t, _, _ in opened] == ["expanded", "expanded", "note"]
    assert "new line" in opened[0][1] and all(kw.get("console_only") for _, _, kw in opened)


def test_an_expansion_stays_out_of_the_session_log_and_the_viewer_stream(wired):
    from backend.core.supervisor_ipc import _IPCLogHandler
    terminal, log = wired()
    cv.narrate("Preflight\nline", "expanded", console_only=True)
    flush_all()
    assert "Preflight" in terminal.getvalue() and "Preflight" not in log.getvalue()

    class _IPC:
        def __init__(self):
            self.touched = False

        @property
        def _loop(self):
            self.touched = True
            return None
    ipc = _IPC()
    record = logging.LogRecord(cv.NARRATIVE_LOGGER, logging.INFO, "", 0, "x", (), None)
    record.console_only = True
    _IPCLogHandler(ipc).emit(record)
    assert ipc.touched is False                     # returned before reaching the stream


def test_lines_the_view_leaves_out_are_kept_for_the_folds(wired):
    terminal, log = wired()
    before = time.time()
    logging.getLogger("backend.x").info("a hidden detail")
    flush_all()
    assert "a hidden detail" not in terminal.getvalue() and "a hidden detail" in log.getvalue()
    assert any("a hidden detail" in line for line in cv.withheld_between(before - 1, time.time() + 1))

