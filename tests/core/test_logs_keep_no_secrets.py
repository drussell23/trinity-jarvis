"""The session log and the turn traces keep no secret either.

The memory store was scrubbed (tests/core/test_memory_keeps_no_secrets.py)
and what was said was still written, as said, into two other files that
outlive a run: ``<log_dir>/<name>-<stamp>.log`` and ``turn-traces.jsonl``.
Both now pass the one redactor on their way to disk -- the session log on a
writer thread of its own, because a line can be logged from the event loop
and reading it for secrets takes real time.
"""
from __future__ import annotations

import ast
import io
import json
import logging
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from backend.core import log_scrub, session_log, turn_trace
from backend.core.ouroboros.governance import egress_redactor as er
from backend.core.ouroboros.governance.egress_redactor import REDACTED as R
from tests.support import fake_credentials as fake

REPO = Path(__file__).resolve().parents[2]
HEX_ID = "4bf92f3577b34da6a3ce929d0e0e4736"            # the W3C trace-context example id


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def tee_into(tmp_path, name="s.log"):
    log = open(tmp_path / name, "a", encoding="utf-8", buffering=1)   # noqa: SIM115
    terminal = Terminal()
    return session_log._Tee(terminal, log), terminal, log, tmp_path / name


# ------------------------------------------------------------------ one line, as it is kept
def test_a_line_is_kept_without_its_secret_and_without_terminal_escapes():
    assert session_log.scrubbed_line("\x1b[2m[VoiceLoop] heard: 'my verification code is 4 3 9 1 8 2'\x1b[0m\n") == (
        f"[VoiceLoop] heard: 'my verification code is {R}'\n")
    assert session_log.scrubbed_line(f"calling with {fake.ANTHROPIC_KEY}\n") == f"calling with {R}\n"
    plain = "12:42:05.510  INFO      jarvis.voice  turn audiod-1a2b3c4d5e6f answered in 1240 ms\n"
    assert session_log.scrubbed_line(plain) == plain
    assert session_log.scrubbed_line("\n") == "\n" and session_log.scrubbed_line("") == ""


def test_a_line_that_cannot_be_read_is_not_kept_as_it_was(monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("the reader failed")
    monkeypatch.setattr(er, "redact_text", broken)
    assert session_log.scrubbed_line("my pin is 4391\n") == session_log.WITHHELD + "\n"
    monkeypatch.setattr(er, "redact_text", lambda text, **_k: ("", er.RedactionReport(dropped=True, reason="x")))
    assert session_log.scrubbed_line("my pin is 4391") == session_log.WITHHELD


# ------------------------------------------------------------------ the log's one writer
def test_the_terminal_shows_what_was_said_and_the_file_keeps_it_scrubbed(tmp_path):
    tee, terminal, log, path = tee_into(tmp_path)
    tee.write("you: my verification code is 4 3 9 1 8 2\n")
    tee.write("JARVIS: flight 4391 leaves at nine\n")
    assert session_log.drain()
    log.close()
    assert "4 3 9 1 8 2" in terminal.getvalue()                        # the user's own screen
    assert path.read_text() == f"you: my verification code is {R}\nJARVIS: flight 4391 leaves at nine\n"


def test_a_line_written_in_pieces_is_read_whole(tmp_path):
    """``print`` writes its text and its newline apart, and a cue and its
    secret can arrive in two writes: the line is read when it is whole."""
    tee, _terminal, log, path = tee_into(tmp_path)
    for piece in ("my code ", "is 43", "91", "\n", "next line", "\n", "no newline yet: my pin is 55"):
        tee.write(piece)
    assert session_log.drain()                                         # a flush in mid-line: the line is not cut there
    assert path.read_text() == f"my code is {R}\nnext line\n"
    tee.write("01\n")
    tee.write("the process ends mid-line: the passcode is 2 4 6 8")
    assert session_log.drain(final=True)                               # ...at the end, what there is, is the line
    log.close()
    assert path.read_text() == (f"my code is {R}\nnext line\nno newline yet: my pin is {R}\n"
                                f"the process ends mid-line: the passcode is {R}")


def test_two_streams_into_one_file_keep_their_own_lines_and_their_order(tmp_path):
    log = open(tmp_path / "s.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    out, err = session_log._Tee(Terminal(), log), session_log._Tee(Terminal(), log)
    assert out._writer is err._writer                                  # one writer per file
    out.write("out: my pin ")
    err.write("err: warning ")
    out.write("is 4391\n")
    err.write("something\n")
    for n in range(50):
        (out if n % 2 else err).write(f"line {n}\n")
    assert session_log.drain()
    log.close()
    lines = (tmp_path / "s.log").read_text().splitlines()
    assert lines[:2] == [f"out: my pin is {R}", "err: warning something"]
    assert lines[2:] == [f"line {n}" for n in range(50)]


def test_whoever_logs_only_hands_the_line_over(tmp_path, monkeypatch):
    """Reading a line for secrets takes a quarter of a millisecond: on the
    writer's thread, never on the thread that logged (the event loop's)."""
    where = []
    real = session_log.scrubbed_line

    def watched(line):
        where.append(threading.current_thread().name)
        time.sleep(0.05)                                               # a slow reading
        return real(line)
    monkeypatch.setattr(session_log, "scrubbed_line", watched)
    tee, _terminal, log, path = tee_into(tmp_path)
    began = time.monotonic()
    for n in range(10):
        tee.write(f"line {n}\n")
    handed_over_in = time.monotonic() - began
    assert session_log.drain()
    log.close()
    assert handed_over_in < 0.2 and set(where) == {"session-log"}
    assert path.read_text().splitlines() == [f"line {n}" for n in range(10)]


def test_a_drain_that_runs_out_of_time_says_so(tmp_path, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(session_log, "scrubbed_line", lambda line: (gate.wait(5), line)[1])
    tee, _terminal, log, _path = tee_into(tmp_path)
    tee.write("held\n")
    assert session_log.drain(0.05) is False
    gate.set()
    assert session_log.drain() is True
    log.close()


def test_a_log_record_reaches_the_file_scrubbed(tmp_path):
    tee, _terminal, log, path = tee_into(tmp_path)
    handler = session_log.SessionLogHandler(tee)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger = logging.Logger("a.test.logger")
    logger.addHandler(handler)
    logger.info("[VoiceLoop] barge-in stopped c1; heard %d chars: %r", 24, "the passcode is 2 4 6 8")
    session_log.log_only("nothing here")                               # no active session log: a no-op
    assert session_log.drain()
    log.close()
    assert path.read_text() == f"INFO [VoiceLoop] barge-in stopped c1; heard 24 chars: 'the passcode is {R}'\n"


def test_flushing_the_logging_queues_waits_for_the_file(tmp_path, monkeypatch):
    from backend.core import log_queue
    real = session_log.scrubbed_line
    monkeypatch.setattr(session_log, "scrubbed_line", lambda line: (time.sleep(0.05), real(line))[1])
    tee, _terminal, log, path = tee_into(tmp_path)
    tee.write("written before the flush returns\n")
    assert log_queue.flush_all() is True
    assert path.read_text() == "written before the flush returns\n"
    log.close()


def test_a_process_that_ends_through_os_exit_leaves_its_log_whole(tmp_path):
    """``os._exit`` skips every finaliser, and it is how a shutdown that
    will not end is ended: what the writer still holds is written first."""
    script = tmp_path / "child.py"
    log = tmp_path / "child.log"
    script.write_text(textwrap.dedent(f"""
        import io, os, sys, time
        sys.path.insert(0, {str(REPO)!r})
        from backend.core import session_log
        real = session_log.scrubbed_line
        session_log.scrubbed_line = lambda line: (time.sleep(0.02), real(line))[1]   # a writer that is behind
        class T(io.StringIO):
            def isatty(self): return True
        log = open({str(log)!r}, "a", encoding="utf-8", buffering=1)
        tee = session_log._Tee(T(), log)
        session_log._drain_at_exit()
        for n in range(25):
            tee.write(f"line {{n}}: my pin is 4391\\n")
        os._exit(7)
    """), encoding="utf-8")
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 7, done.stderr
    assert log.read_text().splitlines() == [f"line {n}: my pin is {R}" for n in range(25)]


def test_the_session_log_file_has_one_writer():
    """Nothing but the log's writer puts text into the file: a second path
    to it would be a path round the scrubber."""
    tree = ast.parse((REPO / "backend/core/session_log.py").read_text(encoding="utf-8"))
    writers = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef)):
            for node in ast.walk(fn):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "write"
                        and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "_log"):
                    writers.append(f"{cls.name}.{fn.name}")
    assert writers == ["_LogWriter._write"]
    take = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_take")
    assert any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == "scrubbed_line" for n in ast.walk(take))


# ------------------------------------------------------------------ turn traces
def a_record():
    return {"schema": 3, "turn_id": "audiod-1a2b3c4d5e6f", "at": "2026-11-22T10:15:00",
            "text": "my bank verification code is 7 7 4 1 9 3, type it in", "outcome": "answered",
            "continues": {"turn_id": "audiod-0f0f0f0f0f0f", "trace_id": HEX_ID, "how": "amend"},
            "spans": [{"name": "brain.fast", "ms": 412.5, "span_id": "00f067aa0ba902b7", "trace_id": HEX_ID,
                       "attributes": {"model": "some-model", "first_token_ms": 380}},
                      {"name": "step", "ms": 95.0, "attributes": {"said": "Entered 774193 for you", "error_code": 40401,
                                                                  "verification_code": "774193"}}],
            "lines": [{"ms": 900, "chars": 22}], "stalls": [], "milestones": {"first_sound_ms": 1240.0}}


def test_a_trace_keeps_its_shape_its_timings_and_its_ids_and_none_of_the_secret():
    kept = turn_trace.scrubbed(a_record())
    text = json.dumps(kept)
    assert "7 7 4 1 9 3" not in text and "774193" not in text
    assert kept["text"] == f"my bank verification code is {R}, type it in"
    assert kept["spans"][1]["attributes"] == {"said": f"Entered {R} for you", "error_code": 40401,
                                              "verification_code": R}
    # ...and everything that is not what someone said is as it was.
    unchanged = a_record()
    for record in (kept, unchanged):
        record["text"] = ""
        record["spans"][1]["attributes"] = {}
    assert kept == unchanged and kept["continues"]["trace_id"] == HEX_ID


def test_a_trace_that_cannot_be_read_keeps_its_timings_and_none_of_its_words(monkeypatch):
    from backend.core import voice_memory as vm

    def broken(*_a, **_k):
        raise RuntimeError("the reader failed")
    monkeypatch.setattr(vm, "scrub_struct", broken)
    kept = turn_trace.scrubbed(a_record())
    assert kept == {"schema": 3, "turn_id": "audiod-1a2b3c4d5e6f", "at": "2026-11-22T10:15:00", "outcome": "answered"}


def test_what_is_appended_to_the_trace_file_is_the_scrubbed_record(tmp_path):
    path = tmp_path / "traces" / "turn-traces.jsonl"
    turn_trace._keep(path, a_record())
    [line] = path.read_text().splitlines()
    assert json.loads(line) == turn_trace.scrubbed(a_record()) and "7 7 4 1 9 3" not in line


def test_the_trace_file_is_written_only_with_what_was_scrubbed():
    tree = ast.parse((REPO / "backend/core/turn_trace.py").read_text(encoding="utf-8"))
    callers = [fn.name for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
               for node in ast.walk(fn) if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_append"]
    assert callers == ["_keep"]
    keep = next(fn for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef) and fn.name == "_keep")
    assert any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == "scrubbed" for n in ast.walk(keep))


# ------------------------------------------------------------------ the redactor, where logs and traces differ from speech
def test_an_id_the_text_names_as_one_is_not_key_material():
    request_id = fake.assemble("req_", "011ChJheaDqF9", "HLJmJhZpB4z")           # the shape a provider issues
    for named in (f'"trace_id": "{HEX_ID}"', f"trace_id: {HEX_ID}", f"span id = {HEX_ID}", f"traceId={HEX_ID}",
                  f"{{'message': 'invalid x-api-key'}}, 'request_id': '{request_id}'}}", f"Request-ID: {request_id}"):
        out, report = er.redact_text(named, spoken=True)
        assert out == named and report.clean, named
    assert "high_entropy" in er.redact_text(f"the value is {request_id[4:]}")[1].kinds   # unnamed, it is read as a key
    bare, report = er.redact_text(f"value {fake.assemble('9f86d081884c7d65', '9a2feaa0c55ad015')} here")
    assert "high_entropy" in report.kinds                              # unnamed hex that long is still read as a key


def test_a_field_name_qualifies_its_code_as_words_do():
    from backend.core import voice_memory as vm
    kept, found = vm.scrub_struct({"error_code": 40401, "exit_code": "12345", "zip_code": "94103",
                                   "verification_code": "439182", "door_code": 2468, "code": "439182"})
    assert kept == {"error_code": 40401, "exit_code": "12345", "zip_code": "94103",
                    "verification_code": R, "door_code": R, "code": R} and found == 3


# ------------------------------------------------------------------ a test session writes none of the operator's logs
def test_a_test_session_has_a_log_folder_of_its_own():
    from backend.core.host_platform import log_dir, os_dirs
    assert log_dir() != os_dirs().logs
    assert Path.home() / "Library" / "Logs" not in log_dir().parents
    assert turn_trace.trace_path().parent == log_dir()
    # ...from before the first backend module is imported (a module that builds
    # its path at import is imported while tests are COLLECTED), not only per test.
    import tests.conftest as session
    assert "JARVIS_LOG_DIR" in session._SESSION_FOLDERS


def test_the_parent_watch_records_in_this_machines_log_folder(tmp_path, monkeypatch, capfd):
    """It named ``~/Library/Logs/JARVIS`` itself: a test run on 2026-11-22
    appended to the operator's parent-watch.log while every other log of
    that run went to the session's own folder."""
    from backend.core import host_platform
    from brainstem import parent_watch as pw

    monkeypatch.delenv(pw.ENV_LOG_PATH, raising=False)
    monkeypatch.setattr(pw, "_log_dir", None)
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "first"))
    assert pw._log_path() == str(tmp_path / "first" / "parent-watch.log")
    pw._record("a line")
    assert (tmp_path / "first" / "parent-watch.log").read_text().endswith("[ParentWatch] a line\n")
    # The folder is ASKED for each time (it can move); the asking is bound once,
    # so the escalation path loads nothing.
    assert pw._log_dir is host_platform.log_dir                        # this process has the module: that one
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "second"))
    assert pw._log_path() == str(tmp_path / "second" / "parent-watch.log")
    # Its own variable still names the file outright.
    monkeypatch.setenv(pw.ENV_LOG_PATH, str(tmp_path / "named.log"))
    assert pw._log_path() == str(tmp_path / "named.log")
    capfd.readouterr()


def test_a_parent_watch_that_cannot_ask_for_the_folder_still_records_on_stderr(tmp_path):
    """In a process of its own: the test process has the module already, and
    taking it out of ``sys.modules`` here would leave two copies behind."""
    script = tmp_path / "nowhere.py"
    script.write_text(textwrap.dedent(f"""
        import json, os, sys
        sys.path.insert(0, {str(REPO)!r})
        from brainstem import parent_watch as pw
        os.environ.pop(pw.ENV_LOG_PATH, None)
        asked = []
        def nowhere():
            asked.append(1)
            return {str(tmp_path / "no such tree" / "host_platform.py")!r}
        pw._host_platform_file = nowhere
        first = pw._log_path()
        pw._record("still said")
        pw._record("and again")
        print(json.dumps({{"path": first, "bound": pw._log_dir, "asked": len(asked),
                           "left_behind": pw._HOST_PLATFORM in sys.modules}}))
    """), encoding="utf-8")
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    # Asked once, not at every line; nothing half-loaded is left in the process.
    assert json.loads(done.stdout.strip().splitlines()[-1]) == {"path": "", "bound": False, "asked": 1, "left_behind": False}
    assert "no log file" in done.stderr and "[ParentWatch] still said" in done.stderr and "[ParentWatch] and again" in done.stderr
    assert list(tmp_path.iterdir()) == [script]                         # and no file anywhere


def test_a_process_without_the_backend_package_stays_without_it(tmp_path):
    """``python -m brainstem`` is not a backend process, and importing the
    ``backend`` package wraps ``os.kill`` for the life of the process (its
    kill guard): arming the watch asks for the folder without the package."""
    script = tmp_path / "standalone.py"
    script.write_text(textwrap.dedent(f"""
        import json, os, sys
        sys.path.insert(0, {str(REPO)!r})
        real_kill = os.kill
        from brainstem import parent_watch as pw
        os.environ.pop(pw.ENV_LOG_PATH, None)
        os.environ["JARVIS_LOG_DIR"] = {str(tmp_path / "logs")!r}
        pw._bind_log_folder()
        pw._record("from a standalone process")
        print(json.dumps({{"path": pw._log_path(), "kill_untouched": os.kill is real_kill,
                           "backend": sorted(m for m in sys.modules if m == "backend" or m.startswith("backend."))}}))
    """), encoding="utf-8")
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    said = json.loads(done.stdout.strip().splitlines()[-1])
    assert said == {"path": str(tmp_path / "logs" / "parent-watch.log"), "kill_untouched": True, "backend": []}
    assert (tmp_path / "logs" / "parent-watch.log").read_text().endswith("[ParentWatch] from a standalone process\n")


def test_arming_the_watch_binds_the_folder_before_anything_can_go_wrong():
    """The escalation path takes no lock, and an import takes one: the
    binding happens in ``install``, before the watch starts."""
    tree = ast.parse((REPO / "brainstem/parent_watch.py").read_text(encoding="utf-8"))
    install = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "install")
    calls = [getattr(n.func, "id", getattr(n.func, "attr", "")) for n in ast.walk(install) if isinstance(n, ast.Call)]
    assert "_bind_log_folder" in calls and calls.index("_bind_log_folder") < calls.index("start")
    # ...and arming imports nothing of the backend package (the one import of it
    # in the module is the shutdown request made when the watch FIRES).
    backend = {fn.name: n.module for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
               for n in ast.walk(fn) if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "backend"}
    assert set(backend.values()) == {"backend.core.app_lifecycle"}
    assert not {"install", "start", "_bind_log_folder", "_log_path", "_record"} & set(backend)
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Import) and any(a.name.split(".")[0] == "backend" for a in n.names)]
    loads = [fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
             for n in ast.walk(fn) if isinstance(n, ast.Attribute) and n.attr == "exec_module"]
    assert loads == ["_bind_log_folder"]


def test_a_worker_process_logs_in_this_machines_log_folder(tmp_path, monkeypatch):
    from backend.ghost_hands import worker_process as wp

    script = tmp_path / "worker.py"
    script.write_text("import sys\nsys.stderr.write('a worker line\\n')\n", encoding="utf-8")
    monkeypatch.delenv(wp.LOG_DIR_ENV, raising=False)
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "logs"))
    proc = wp.spawn_process(str(script), "a-worker.log")
    assert proc.wait(timeout=30) == 0
    for stream in (proc.stdin, proc.stdout):
        stream.close()
    assert (tmp_path / "logs" / "a-worker.log").read_text() == "a worker line\n"
    monkeypatch.setenv(wp.LOG_DIR_ENV, str(tmp_path / "named"))        # its own variable still wins
    proc = wp.spawn_process(str(script), "a-worker.log")
    assert proc.wait(timeout=30) == 0
    for stream in (proc.stdin, proc.stdout):
        stream.close()
    assert (tmp_path / "named" / "a-worker.log").read_text() == "a worker line\n"


def test_only_one_module_names_the_log_folder():
    """``host_platform`` says where logs live. Python code that spells the
    folder out itself is code a moved log folder (a test session's, an
    operator's ``JARVIS_LOG_DIR``) does not move."""
    listed = subprocess.run(["git", "grep", "-l", "-I", "-E", r"Library.{1,8}Logs", "--", "*.py"],
                            cwd=REPO, capture_output=True, text=True, timeout=120).stdout.split()
    assert "backend/core/host_platform.py" in listed                   # the search finds what it should
    named = []
    for rel in listed:
        if rel.startswith(("tests/", "docs/")) or rel == "backend/core/host_platform.py":
            continue
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                      if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                      and node.body and isinstance(node.body[0], ast.Expr)
                      and isinstance(node.body[0].value, ast.Constant)}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
                    and "Logs/JARVIS" in node.value.replace("\\", "/")):
                named.append(f"{rel}:{node.lineno}")
    assert named == []


# ------------------------------------------------------------------ the files written before
def test_old_logs_and_traces_are_rewritten_as_they_would_be_kept_now(tmp_path):
    log = tmp_path / "supervisor-20261117-081301.log"
    log.write_text("boot line\n\x1b[2myou: my pin is 4391\x1b[0m\nlast line\n", encoding="utf-8")
    clean = tmp_path / "supervisor-20261118-111552.log"
    clean.write_text("nothing to see\n\x1b[2mflight 4391\x1b[0m\n", encoding="utf-8")   # colour, and no secret
    traces = tmp_path / "turn-traces.jsonl"
    traces.write_text(json.dumps(a_record()) + "\n" + json.dumps({"turn_id": "t2", "text": "what time is it"}) + "\n"
                      + "not json: the passcode is 2 4 6 8\n", encoding="utf-8")
    os.chmod(log, 0o600)
    stamp = clean.stat().st_mtime_ns

    looked = log_scrub.scrub([log, clean, traces])
    assert [(r.changed, r.lines, r.rewritten) for r in looked] == [(1, 3, False), (0, 2, False), (2, 3, False)]
    assert "4391" in log.read_text()                                   # looking changes nothing

    done = log_scrub.scrub([log, clean, traces], apply=True)
    assert [(r.changed, r.rewritten, r.error) for r in done] == [(1, True, ""), (0, False, ""), (2, True, "")]
    assert log.read_text() == f"boot line\nyou: my pin is {R}\nlast line\n" and (log.stat().st_mode & 0o777) == 0o600
    assert clean.stat().st_mtime_ns == stamp                           # a file nothing changes in is not touched
    kept = traces.read_text().splitlines()
    assert json.loads(kept[0]) == turn_trace.scrubbed(a_record())
    assert json.loads(kept[1]) == {"turn_id": "t2", "text": "what time is it"} and kept[2] == f"not json: the passcode is {R}"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(p.name for p in (log, clean, traces))   # nothing left beside them
    again = log_scrub.scrub([log, clean, traces], apply=True)
    assert [r.changed for r in again] == [0, 0, 0]                     # scrubbed text is passed unchanged


def test_the_tool_reads_this_machines_log_folder_and_says_only_counts(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path))
    (tmp_path / "supervisor-20261117-081301.log").write_text("you: my pin is 4391\n", encoding="utf-8")
    (tmp_path / "turn-traces.jsonl.1").write_text(json.dumps(a_record()) + "\n", encoding="utf-8")
    (tmp_path / "memory-guard-20261118-124426.jsonl").write_text('{"rss": 4391}\n', encoding="utf-8")
    (tmp_path / "build-jarvis-audiod.log").write_text("compiler output: my pin is 4391\n", encoding="utf-8")
    (tmp_path / "loop-stalls.log").write_text("stall 4391 ms\n", encoding="utf-8")
    # Only what holds what was said: session logs and turn traces.
    assert sorted(p.name for p in log_scrub.targets()) == ["supervisor-20261117-081301.log", "turn-traces.jsonl.1"]
    assert log_scrub.main([]) == 0
    said = capsys.readouterr().out
    assert "2 file(s), 2 line(s) would change" in said and "4391" not in said and "7 7 4" not in said
    assert log_scrub.main(["--apply"]) == 0 and "2 line(s) changed" in capsys.readouterr().out
    assert "4391" not in (tmp_path / "supervisor-20261117-081301.log").read_text()


def test_a_file_that_cannot_be_read_is_reported_and_nothing_is_left_beside_it(tmp_path):
    missing = tmp_path / "gone.log"
    [result] = log_scrub.scrub([missing], apply=True)
    assert result.error.startswith("FileNotFoundError") and list(tmp_path.iterdir()) == []
