"""EliteDashboard: measured health, the boot timeline, and the inline region.

The dashboard used to show defaults (J-Prime OFFLINE, JARVIS "BOOTING" on a
port that was a WSL relay) because its rows were written by whatever events
happened to arrive. Rows are now probe readings only; the boot comes from the
kernel's BootTimeline; and the inline layout pins a short region below the
scrollback instead of taking the whole screen.
"""
import io
import json
import logging
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from backend.core.boot_timeline import BootTimeline
from backend.core.supervisor import elite_dashboard as ed
from backend.core.supervisor.elite_dashboard import (
    DashboardState,
    EliteDashboard,
    HealthTarget,
    TickerEvent,
    _append_event,
    _build_layout,
    _build_status_region,
    _process_envelope,
    probe_health,
)


def _render(renderable, width=100) -> str:
    from rich.console import Console
    console = Console(file=io.StringIO(), width=width, color_system=None, force_terminal=False)
    console.print(renderable)
    return console.file.getvalue()


# -- measured health ------------------------------------------------------------
class _Health(BaseHTTPRequestHandler):
    replies = {}

    def do_GET(self):  # noqa: N802
        code, body = self.replies[self.path]
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a):
        pass


@pytest.fixture
def health_server():
    server = HTTPServer(("127.0.0.1", 0), _Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.mark.parametrize("path,code,body,status", [
    ("/healthy", 200, b'{"status": "healthy"}', "ONLINE"),
    ("/degraded", 200, b'{"status": "degraded"}', "DEGRADED"),
    ("/plain", 200, b"ok", "ONLINE"),
    ("/broken", 500, b"", "ERROR"),
])
def test_a_row_is_what_the_component_reports(health_server, path, code, body, status):
    _Health.replies[path] = (code, body)
    reading = probe_health(HealthTarget("x", "X", lambda: health_server + path), timeout=2)
    assert reading.status == status
    assert reading.port == int(health_server.rsplit(":", 1)[1])


def test_nothing_listening_is_offline_and_no_url_is_unconfigured():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert probe_health(HealthTarget("x", "X", lambda: f"http://127.0.0.1:{port}/h"), 1).status == "OFFLINE"
    assert probe_health(HealthTarget("x", "X", lambda: "")).status == "UNCONFIGURED"


def test_every_row_shows_at_once_and_a_dead_target_does_not_hold_back_the_others(health_server, monkeypatch):
    _Health.replies["/ok"] = (200, b'{"status": "ok"}')
    slow = threading.Event()

    def blocked():
        slow.wait(5)
        return ""

    d = EliteDashboard(enabled=False)
    d.watch_health([HealthTarget("fast", "Fast", lambda: health_server + "/ok"),
                    HealthTarget("slow", "Slow", blocked)])
    deadline = time.time() + 5
    while d._state.repos.get("fast", None) is None or d._state.repos["fast"].status != "ONLINE":
        assert time.time() < deadline
        time.sleep(0.05)
    assert d._state.repos["slow"].status == "MEASURING"
    slow.set()
    d._prober_stop.set()


def test_telemetry_never_writes_a_health_row():
    class E:
        event_schema = "lifecycle.transition@1.0.0"
        payload = {"from_state": "PROBING", "to_state": "READY"}
        source = "jprime_lifecycle_controller"

    state = DashboardState()
    _process_envelope(state, E())
    assert state.repos == {} and state.total_envelopes == 1
    assert "READY" in state.events[-1].message


# -- the ticker -------------------------------------------------------------------
def test_a_repeating_event_folds_into_one_row():
    state = DashboardState()
    for i in range(9):
        _append_event(state, TickerEvent(time.time(), "lifecycle", f"stall {i}", "warn", key="stall"))
    _append_event(state, TickerEvent(time.time(), "voice", "Morning, Derek."))
    assert len(state.events) == 2
    assert state.events[0].count == 9 and state.events[0].message == "stall 8"


# -- the boot comes from the timeline -----------------------------------------------
def test_boot_panel_reads_the_timeline(tmp_path):
    tl = BootTimeline(origin=time.time() - 30, store=tmp_path / "t.json")
    tl.phase_started("clean_slate", tl._origin + 1)
    tl.phase_ended("clean_slate", tl._origin + 13)
    tl.phase_started("agi_os", tl._origin + 13)
    tl.phase_started("agi_os", tl._origin + 14)            # announced twice: one row
    state = DashboardState(timeline=tl)
    text = _render(_build_layout(state), width=160)
    assert "clean_slate (12.0s)" in text and text.count("agi_os") == 1
    tl.completed(tl._origin + 125)
    assert "COMPLETE (125.0s)" in _render(_build_layout(state), width=160)


# -- the inline region ---------------------------------------------------------------
def test_region_is_a_few_lines_whatever_happens(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_STATUS_REGION_EVENTS", "3")
    tl = BootTimeline(origin=time.time(), store=tmp_path / "t.json")
    tl.phase_started("backend", time.time())
    state = DashboardState(timeline=tl)
    state.repos["jarvis"] = ed.RepoHealth("jarvis", "JARVIS (Body)", "DEGRADED", "http://127.0.0.1:8010/health", 188)
    for i in range(40):
        _append_event(state, TickerEvent(time.time(), "fault", f"problem {i}", "error", key=f"k{i}"))
    lines = [l for l in _render(_build_status_region(state), width=80).splitlines() if l.strip()]
    # rule, boot, the running phase, health, events, counters
    assert len(lines) == 1 + 1 + 1 + 1 + 3 + 1
    assert "Backend" in lines[2]
    assert "DEGRADED :8010 188ms" in lines[3]
    assert all(len(l) <= 80 for l in lines)


class _FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_inline_routing_puts_lines_above_and_restores_everything(monkeypatch):
    """The terminal is ONE stream every writer holds (session_log._Terminal);
    the region declares itself on it. A handler is not searched for: one
    behind the log queue -- which the old handler hunt could not see, so every
    log line was written UNDER the region (2026-11-13 to 14) -- is routed
    above like any other writer."""
    from rich.console import Console
    from backend.core import session_log
    from backend.core.log_queue import QueuedSinks
    sink = io.StringIO()
    console = Console(file=sink, width=120, color_system=None, force_terminal=False)
    out, err = _FakeTty(), _FakeTty()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    direct = logging.StreamHandler(session_log.console_of(err))        # bound before the region
    queued = QueuedSinks(logging.StreamHandler(session_log.console_of(out)))
    logger = logging.getLogger("test.routing")
    logger.propagate = False
    logger.addHandler(direct)
    logger.addHandler(queued)
    try:
        with ed._terminal_routed_above(console):
            sys.stdout.write("half ")
            sys.stdout.write("a line\n")
            sys.stderr.write("an error line\n")
            logger.warning("from the handlers")
            queued.flush()
            sys.stdout.write("no newline yet")
        assert sys.stdout is out and sys.stderr is err                 # put back
        assert out.getvalue() == "" and err.getvalue() == ""           # nothing went under the region
        printed = sink.getvalue()
        assert "half a line" in printed and "an error line" in printed
        assert printed.count("from the handlers") == 2                 # both handlers, both above
        assert "no newline yet" in printed                             # flushed as the region ended
        logger.warning("after the region")
        queued.flush()
        assert "after the region" in err.getvalue() and "after the region" in out.getvalue()
        with pytest.raises(RuntimeError):                              # one region at a time
            with session_log.routed_above(lambda s, t: None), session_log.routed_above(lambda s, t: None):
                pass
    finally:
        logger.removeHandler(direct)
        logger.removeHandler(queued)
        queued.close()
        logger.propagate = True


def test_layout_defaults_to_inline(monkeypatch):
    monkeypatch.delenv("JARVIS_DASHBOARD_LAYOUT", raising=False)
    assert EliteDashboard(enabled=False).inline
    monkeypatch.setenv("JARVIS_DASHBOARD_LAYOUT", "fullscreen")
    assert not EliteDashboard(enabled=False).inline


def test_disabled_dashboard_starts_nothing():
    d = EliteDashboard(enabled=False)
    d.activate_display()
    assert d._thread is None and d.health()["enabled"] is False


# -- what a person looks for: who is up, how far the boot is, and "online" -------------------------
def test_the_region_names_each_pillar_with_its_glyph_and_says_online_when_it_is(tmp_path):
    tl = BootTimeline(origin=time.time() - 130, store=tmp_path / "t.json")
    tl.phase_started("backend", tl._origin + 1)
    state = DashboardState(timeline=tl)
    state.repos["jarvis"] = ed.RepoHealth("jarvis", "JARVIS (Body)", "ONLINE", "http://127.0.0.1:8010/health", 20)
    state.repos["jprime"] = ed.RepoHealth("jprime", "J-Prime (Mind)", "ONLINE", "http://127.0.0.1:8000/health", 191)
    state.repos["other"] = ed.RepoHealth("other", "Something New", "OFFLINE")
    booting = _render(_build_status_region(state), width=160)
    assert "🚀 Booting" in booting and "JARVIS is online" not in booting
    assert "🏠 JARVIS (Body) ONLINE" in booting and "🧠 J-Prime (Mind) ONLINE" in booting
    assert f"{ed._PILLAR_GLYPH_DEFAULT} Something New OFFLINE" in booting      # a pillar nobody listed still shows
    assert "% used" in booting                                                # the number says what it measures
    tl.phase_ended("backend", tl._origin + 20)
    tl.completed(tl._origin + 125)
    online = _render(_build_status_region(state), width=160)
    assert "🟢 JARVIS is online" in online and "Booting" not in online


def test_the_terminals_tab_says_what_jarvis_is_doing_once_per_change_and_is_cleared(tmp_path, monkeypatch):
    titles = []

    class _Console:
        def set_window_title(self, title: str) -> bool:
            titles.append(title)
            return True

    dashboard = ed.EliteDashboard(enabled=False)
    console, shown = _Console(), ""
    shown = dashboard._title_terminal(console, shown)
    assert titles == ["JARVIS · starting"]
    tl = BootTimeline(origin=time.time() - 10, store=tmp_path / "t.json")
    tl.phase_started("backend", tl._origin + 1)
    dashboard.attach_boot_timeline(tl)
    for _ in range(3):                                                        # every frame: said once
        shown = dashboard._title_terminal(console, shown)
    assert len(titles) == 2 and titles[1].startswith("JARVIS · booting ") and titles[1].endswith("%")
    tl.phase_ended("backend", tl._origin + 5)
    tl.completed(tl._origin + 9)
    shown = dashboard._title_terminal(console, shown)
    assert titles[-1] == "JARVIS · online"
    assert dashboard._title_terminal(console, shown, clear=True) == "" and titles[-1] == ""   # the region ended

    monkeypatch.setenv("JARVIS_TERMINAL_TITLE", "false")
    before = list(titles)
    assert dashboard._title_terminal(console, "") == "" and titles == before

    class _Broken:
        def set_window_title(self, title: str) -> bool:
            raise OSError("no terminal")
    monkeypatch.delenv("JARVIS_TERMINAL_TITLE")
    assert dashboard._title_terminal(_Broken(), "kept") == "kept"            # never raises
