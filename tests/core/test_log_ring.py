"""The last records the process logged are kept in memory and can be written
out on request, however the process was launched (``backend/core/log_ring``)."""
from __future__ import annotations

import gc
import json
import logging
import weakref
from pathlib import Path

import pytest

from backend.core import log_ring as lr

SUPERVISOR = Path(__file__).resolve().parents[2] / "unified_supervisor.py"


@pytest.fixture
def ring(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("JARVIS_LOG_RING_DIR", str(tmp_path))
    lr.uninstall()
    log = logging.getLogger("ring-test")
    log.setLevel(logging.DEBUG)
    log.propagate = False
    r = lr.install(log)
    yield r, log
    lr.uninstall()


def test_every_record_reaches_it_and_only_the_last_n_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_LOG_RING_SIZE", "5")
    lr.uninstall()
    log = logging.getLogger("ring-small")
    log.setLevel(logging.DEBUG)
    log.propagate = False
    r = lr.install(log)
    try:
        assert r.capacity == 5 and lr.install(log) is r and log.handlers.count(r) == 1      # one ring, attached once
        for i in range(12):
            logging.getLogger("ring-small.child").info("line %d", i)                        # by propagation
        assert [x.msg for x in r.records()] == [f"line {i}" for i in range(7, 12)]
        st = r.status()
        assert st["held"] == 5 and st["seen"] == 12 and st["dropped"] == 7 and st["by_level"] == {"INFO": 5}
    finally:
        lr.uninstall()
    for bad in ("0", "-3", "many"):
        monkeypatch.setenv("JARVIS_LOG_RING_SIZE", bad)
        assert lr.ring_capacity() == 1000


def test_a_stack_trace_is_kept_as_text_and_pins_nothing(ring) -> None:
    r, log = ring

    class Big:
        pass

    def fail() -> None:
        local = Big()                       # would live as long as the ring if the frame were kept
        refs.append(weakref.ref(local))
        raise ValueError("the adaptive timeout never applied")

    refs = []
    arg = Big()
    refs.append(weakref.ref(arg))
    # The ring alone on the logger for this one call: what is asked is whether
    # the RING pins anything. Another handler holding the record is outside
    # that question, and pytest >= 9.2's log capture attaches one to loggers
    # that do not propagate, holding the original record and its traceback.
    others, log.handlers = log.handlers, [h for h in log.handlers if h is r]
    try:
        assert log.handlers == [r], "the ring is not on the logger it was installed on"
        try:
            fail()
        except ValueError:
            log.exception("boom with %s", arg)
    finally:
        log.handlers = others
    del arg
    gc.collect()
    (rec,) = r.records()
    assert isinstance(rec, logging.LogRecord) and rec.exc_info is None and rec.args is None
    assert "Traceback (most recent call last)" in rec.exc_text and "ValueError: the adaptive timeout" in rec.exc_text
    assert "in fail" in rec.exc_text and rec.msg.startswith("boom with <")
    assert all(ref() is None for ref in refs), "the ring kept a frame, a local or an argument alive"
    row = r.export()[0]
    assert row["level"] == "ERROR" and row["logger"] == "ring-test" and "ValueError" in row["exc"]
    assert row["where"].endswith("in test_a_stack_trace_is_kept_as_text_and_pins_nothing")
    json.dumps(row)                                                                           # plain data


def test_a_line_shown_without_a_record_is_kept_too(ring) -> None:
    r, _ = ring
    r.note("jarvis.kernel", logging.WARNING, "  [Kernel] printed on a terminal")
    (rec,) = r.records()
    assert rec.name == "jarvis.kernel" and rec.levelname == "WARNING" and rec.msg.endswith("on a terminal")
    r.emit(object())            # type: ignore[arg-type] -- never the reason a log call failed
    log_bad = logging.LogRecord("x", logging.INFO, "", 0, "%d apples", ("three",), None)
    r.emit(log_bad)             # a bad format string is still a line worth keeping
    assert "apples" in r.records()[-1].msg


def test_filters_and_dump(ring, tmp_path: Path) -> None:
    r, log = ring
    log.debug("d")
    log.info("i")
    log.warning("w")
    try:
        raise RuntimeError("x")
    except RuntimeError:
        log.error("e", exc_info=True)
    assert [x.msg for x in r.records(min_level="warning")] == ["w", "e"]
    assert [x.msg for x in r.records(min_level=logging.ERROR)] == ["e"]
    assert [x.msg for x in r.records(limit=2)] == ["w", "e"]
    assert r.records(since=r.records()[-1].created + 1) == []
    assert lr.level_number("nonsense") == 0 and lr.level_number("40") == 40 and lr.level_number(None) == 0
    out = r.dump()
    path = Path(out["path"])
    assert path.parent == tmp_path and path.name.startswith("kernel_log_ring_") and out["records"] == 4
    assert out["errors"] == 1 and out["tracebacks"] == 1 and out["capacity"] == r.capacity
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [x["msg"] for x in rows] == ["d", "i", "w", "e"] and "RuntimeError: x" in rows[-1]["exc"]
    assert not list(tmp_path.glob(".*tmp"))                                                  # written atomically
    only = r.dump(tmp_path / "sub" / "errors.jsonl", min_level="ERROR")
    assert only["records"] == 1 and Path(only["path"]).is_file()


def test_the_ring_is_written_again_when_the_process_ends(ring, tmp_path: Path) -> None:
    r, log = ring
    target = r.dump_at_exit()
    assert r.dump_at_exit(tmp_path / "last.jsonl") == tmp_path / "last.jsonl" and target != tmp_path / "last.jsonl"
    log.error("last words")
    r._dump_on_exit()                                   # what atexit calls
    assert "last words" in (tmp_path / "last.jsonl").read_text()


def test_a_requested_flush_writes_the_ring_and_every_threads_stack(ring, tmp_path: Path) -> None:
    r, log = ring
    assert lr.flush_on_request("test") is not None            # nothing logged yet: still answers
    log.error("before the wedge")
    out = lr.flush_on_request("SIGUSR1, main thread")
    rows = [json.loads(line) for line in Path(out["path"]).read_text().splitlines()]
    assert [x["msg"] for x in rows[-2:]][0] == "before the wedge" and "flushed on request" in rows[-1]["msg"]
    stacks = Path(out["stacks"]).read_text()
    assert out["stacks"] == str(lr.stacks_path()) and "most recent call first" in stacks
    assert "test_a_requested_flush_writes_the_ring" in stacks
    # A second request while one is writing does nothing (the signal handler and the watcher both ask).
    lr._FLUSHING.acquire()
    try:
        assert lr.flush_on_request("again") is None
    finally:
        lr._FLUSHING.release()
    lr.uninstall()
    assert lr.flush_on_request("no ring") is None             # never raises


_PROBE = '''
import ctypes, logging, os, sys, threading, time
sys.path.insert(0, sys.argv[1])
os.environ["JARVIS_LOG_RING_DIR"] = sys.argv[2]
from backend.core import fault_reporting, log_ring
log_ring.install()
logging.getLogger().setLevel(logging.INFO)
try:
    raise ValueError("the last traceback")
except ValueError:
    logging.getLogger("probe").exception("an error with a stack")
fault_reporting.enable_fault_reporting()
print("ready", flush=True)
mode = sys.argv[3]
if mode == "busy":                        # a loop that never yields: bytecodes still run
    t0 = time.time()
    while time.time() - t0 < 30:
        pass
elif mode == "blocked":                   # an interruptible blocking call
    threading.Event().wait(30)
else:                                     # stuck inside C: no bytecode runs in the main thread again
    libc = ctypes.CDLL(None)
    mutex = ctypes.create_string_buffer(256)
    libc.pthread_mutex_init(mutex, None)
    libc.pthread_mutex_lock(mutex)
    libc.pthread_mutex_lock(mutex)
'''


def _signalled(tmp_path: Path, mode: str, until: str = "flushed on request (SIGUSR1") -> list:
    """Start the probe, send it SIGUSR1 (again each second: under load the
    first may land before it has wedged), and return the ring it wrote once
    a row says *until*."""
    import signal
    import subprocess
    import sys
    import time

    script = tmp_path / "probe.py"
    script.write_text(_PROBE)
    out = tmp_path / mode
    out.mkdir()
    proc = subprocess.Popen([sys.executable, str(script), str(SUPERVISOR.parent), str(out), mode],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        assert proc.stdout.readline().strip() == "ready"
        ring_file = out / f"kernel_log_ring_{proc.pid}.jsonl"
        rows: list = []
        deadline, sent = time.time() + 40, 0.0
        while time.time() < deadline:
            if time.time() - sent >= 1.0:
                proc.send_signal(signal.SIGUSR1)
                sent = time.time()
            time.sleep(0.05)
            if ring_file.is_file() and (out / f"kernel_stacks_{proc.pid}.txt").is_file():
                rows = [json.loads(line) for line in ring_file.read_text().splitlines()]
                if any(until in r["msg"] for r in rows):
                    break
        assert proc.poll() is None, "the signal ended the process"
        assert rows, f"SIGUSR1 did not flush the ring ({mode})"
        return rows
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.skipif(not hasattr(__import__("signal"), "SIGUSR1"), reason="no SIGUSR1 on this platform")
@pytest.mark.parametrize("mode", ["busy", "blocked"])
def test_sigusr1_flushes_the_ring_when_the_loop_cannot_serve_ipc(tmp_path: Path, mode: str) -> None:
    """An event loop that is busy or blocked serves no IPC: `--dump-logs`
    hangs. `kill -USR1 <pid>` does not go through the loop."""
    rows = _signalled(tmp_path, mode)
    assert any("ValueError: the last traceback" in r.get("exc", "") for r in rows)
    assert any("flushed on request (SIGUSR1" in r["msg"] for r in rows)


def test_the_c_level_handler_never_walks_other_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Walking every thread's frames from a signal handler, without the GIL,
    crashed the process the second time it was asked (a segmentation fault,
    mid-dump). The C handler dumps only the thread it interrupted; every
    thread is dumped by the flush, with the GIL held."""
    import signal

    from backend.core import fault_reporting as fr

    if not hasattr(signal, "SIGUSR1"):
        pytest.skip("no SIGUSR1 on this platform")
    seen = {}
    monkeypatch.setattr(fr.faulthandler, "enable", lambda **kw: None)
    monkeypatch.setattr(fr.faulthandler, "register", lambda signum, **kw: seen.update(signum=signum, **kw))
    monkeypatch.setattr(fr, "_arm_ring_flush", lambda signum: True)
    assert fr.enable_fault_reporting() is True
    assert seen == {"signum": signal.SIGUSR1, "all_threads": False, "chain": True}
    monkeypatch.setattr(fr, "_arm_ring_flush", lambda signum: False)      # not the main thread: nothing to chain to
    fr.enable_fault_reporting()
    assert seen["chain"] is False and seen["all_threads"] is False


@pytest.mark.skipif(not hasattr(__import__("signal"), "SIGUSR1"), reason="no SIGUSR1 on this platform")
def test_asking_again_and_again_never_ends_the_process(tmp_path: Path) -> None:
    import signal
    import subprocess
    import sys
    import time

    script = tmp_path / "probe.py"
    script.write_text(_PROBE)
    out = tmp_path / "busy"
    out.mkdir()
    proc = subprocess.Popen([sys.executable, str(script), str(SUPERVISOR.parent), str(out), "busy"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        assert proc.stdout.readline().strip() == "ready"
        for _ in range(40):
            proc.send_signal(signal.SIGUSR1)
            time.sleep(0.05)
            assert proc.poll() is None, f"SIGUSR1 ended the process (exit {proc.returncode})"
        time.sleep(1.0)
        assert proc.poll() is None
        rows = [json.loads(x) for x in (out / f"kernel_log_ring_{proc.pid}.jsonl").read_text().splitlines()]
        assert sum("flushed on request" in r["msg"] for r in rows) >= 2
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.skipif(not hasattr(__import__("select"), "kqueue"), reason="no kqueue signal filter on this platform")
def test_sigusr1_flushes_even_when_the_main_thread_is_stuck_inside_c(tmp_path: Path) -> None:
    """No bytecode runs in a main thread deadlocked in C, so no Python signal
    handler ever does: the watcher thread answers."""
    rows = _signalled(tmp_path, "stuck", until="SIGUSR1, watcher thread")
    assert any("ValueError: the last traceback" in r.get("exc", "") for r in rows)
    assert any("SIGUSR1, watcher thread" in r["msg"] for r in rows)


def test_the_kernel_installs_it_serves_it_and_feeds_it_its_own_lines() -> None:
    text = SUPERVISOR.read_text(errors="replace")
    assert "_LOG_RING = _install_log_ring()" in text
    # UnifiedLogger's lines reach it as records, through the root logger the
    # ring is installed on -- terminal or not; there is no second way in.
    body = text[text.index("    def _log(self, level: LogLevel, message: str, **kwargs) -> None:"):]
    body = body[:body.index("\n    def ", 10)]
    assert "_KERNEL_RECORDS.log(" in body and "_LOG_RING.note(" not in body and "_in_view" not in body
    # Served over IPC, asked for from the command line, and left behind at exit.
    assert 'LOGS = "logs"' in text and "register_handler(IPCCommand.LOGS, self._ipc_logs)" in text
    assert "_LOG_RING.dump_at_exit()" in text and "asyncio.to_thread(\n            _LOG_RING.dump" in text
    assert '"--dump-logs"' in text.split("_ANSWER_AND_EXIT_FLAGS = frozenset({", 1)[1].split("})", 1)[0]
    assert "return await handle_dump_logs(" in text
