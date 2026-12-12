"""Every [Kernel] line reaches the session log, terminal or not (2026-10-19).

The kernel's own lines (UnifiedLogger) are printed past the stdlib handlers,
and the terminal VIEW decides which it shows; a line the view withholds was
meant to reach the session log through ``session_log.log_only``. That needs
the console tee, which only an interactive run has. A ``--restart`` kernel
writes straight into its session log file, so the view still withheld every
INFO line -- and there was no tee to keep it. "[Kernel] Entering main loop"
and every other INFO line were missing from every log since 2026-10-16,
which is why a shutdown that was acknowledged but never honoured could not
be placed in time from the log. Without a terminal, a line is a record:
it goes through the root handlers like every other module's.
"""
from __future__ import annotations

import io
import logging
from pathlib import Path

import pytest


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def kernel_logger(monkeypatch):
    import unified_supervisor as us
    log = us.UnifiedLogger()
    monkeypatch.setattr(log, "_json_mode", False)
    capture = _Capture()
    root = logging.getLogger()
    root.addHandler(capture)
    old_level = root.level
    root.setLevel(logging.DEBUG)
    yield us, log, capture
    root.removeHandler(capture)
    root.setLevel(old_level)


def test_without_a_terminal_an_info_line_is_a_record(kernel_logger, monkeypatch, capsys):
    us, log, capture = kernel_logger
    from backend.core import console_view
    monkeypatch.setattr(console_view, "applies", lambda stream=None: False)
    monkeypatch.setenv("JARVIS_UI_VERBOSITY", "ops")          # the view would withhold INFO

    log.info("[Kernel] Entering main loop...")

    mine = [r for r in capture.records if r.name == "jarvis.kernel"]
    assert [r.getMessage() for r in mine] == ["[Kernel] Entering main loop..."]
    assert mine[0].levelno == logging.INFO
    assert "Entering main loop" not in capsys.readouterr().out   # one copy, as a record


def test_levels_keep_their_meaning_as_records(kernel_logger, monkeypatch):
    us, log, capture = kernel_logger
    from backend.core import console_view
    monkeypatch.setattr(console_view, "applies", lambda stream=None: False)

    log.warning("drain slow")
    log.error("cleanup failed")
    levels = [(r.levelno, r.getMessage()) for r in capture.records if r.name == "jarvis.kernel"]
    # The level's glyph is the view's to draw (console_view.render_plain), not
    # part of what was said: a record's message is the message.
    assert levels == [(logging.WARNING, "drain slow"), (logging.ERROR, "cleanup failed")]


def test_on_a_terminal_too_a_line_is_a_record_and_the_view_decides(kernel_logger, monkeypatch, capsys):
    """One path, terminal or not (2026-11-14). On a terminal the kernel used to
    print its own lines, in its own format, past the handlers: two writers on
    one screen, and the view asked twice. Now the record goes to the same
    handlers as any module's, and the terminal handler's filter is the view."""
    us, log, capture = kernel_logger
    from backend.core import console_view
    monkeypatch.setattr(console_view, "applies", lambda stream=None: True)
    monkeypatch.setenv("JARVIS_UI_VERBOSITY", "ops")

    log.info("[Kernel] Entering main loop...")
    log.warning("[Kernel] Docker is not running")
    mine = [r for r in capture.records if r.name == "jarvis.kernel"]
    assert [(r.levelno, r.getMessage()) for r in mine] == [
        (logging.INFO, "[Kernel] Entering main loop..."), (logging.WARNING, "[Kernel] Docker is not running")]
    assert capsys.readouterr().out == ""                        # nothing printed past the handlers
    shown = [r.getMessage() for r in mine if console_view.ConsoleFilter().filter(r)]
    assert shown == ["[Kernel] Docker is not running"]          # the view withholds the INFO line
    assert console_view.render_plain(mine[1], color=False) == "⚠ [Kernel] Docker is not running"


def test_before_any_handler_exists_the_line_is_printed(monkeypatch, capsys):
    import unified_supervisor as us
    from backend.core import console_view
    log = us.UnifiedLogger()
    monkeypatch.setattr(log, "_json_mode", False)
    monkeypatch.setattr(log, "_colors_enabled", False)
    monkeypatch.setattr(console_view, "applies", lambda stream=None: False)
    monkeypatch.setattr(us._KERNEL_RECORDS, "hasHandlers", lambda: False)
    log.info("first line of a boot")
    assert "first line of a boot" in capsys.readouterr().out


def test_a_redirected_stream_is_not_a_terminal(tmp_path):
    from backend.core import console_view
    with open(tmp_path / "session.log", "w", encoding="utf-8") as fh:
        assert console_view.applies(fh) is False
    assert console_view.applies(io.StringIO()) is False


def test_the_stdlib_handlers_and_the_kernel_logger_ask_the_same_question():
    src = Path("backend/core/supervisor_ipc.py").read_text(encoding="utf-8")
    start = src.index("def configure_context_logging(")
    assert "is_tty: bool = applies(sys.stdout)" in src[start:start + 1600]
