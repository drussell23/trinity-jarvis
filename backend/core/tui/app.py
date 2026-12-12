"""JARVIS Live Agent Dashboard -- Textual TUI Application.

Replaces the wall-of-logs experience with a structured, tabbed,
real-time dashboard. Consumes TelemetryEnvelopes only -- never
imports supervisor or processor internals.

It runs in ITS OWN PROCESS (``unified_supervisor.py --live-dashboard``), never
inside the kernel: the kernel serves its TelemetryBus on a local socket
(``backend.core.telemetry_feed``) and this app follows that feed. Textual
owns this process's main thread, its signals and its terminal; Ctrl+C here
ends the dashboard and nothing else. (It used to run on a daemon thread in
the kernel, where Textual could neither install its signal handlers nor be
allowed to take the kernel's terminal and Ctrl+C -- 2026-11-10.)
"""
from __future__ import annotations

import asyncio
import json
import logging
import signal
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from textual.app import App, ComposeResult
from textual.widgets import Header, Static, TabbedContent, TabPane, RichLog

from backend.core import telemetry_feed as feed
from backend.core.tui.pipeline_panel import PipelineData
from backend.core.tui.agents_panel import AgentsData
from backend.core.tui.system_panel import SystemData
from backend.core.tui.faults_panel import FaultsData
from backend.core.tui.ouroboros_panel import OuroborosData, format_ouroboros_display
from backend.core.tui.bus_consumer import TelemetryBusConsumer, StatusBarData

logger = logging.getLogger(__name__)


class FeedLink:
    """What the dashboard knows about its link to the kernel."""

    def __init__(self, socket_path: Optional[Path]) -> None:
        self.socket_path = socket_path
        self.state = "connecting"            # connecting | live | lost
        self.detail = ""
        self.kernel_pid: Optional[int] = None
        self.received = 0
        self.malformed = 0
        self.kernel_dropped = 0              # lines the kernel shed for this dashboard
        self.bus: Dict[str, Any] = {}        # the kernel's own bus metrics (heartbeats)
        self.last_heard = 0.0

    def to_string(self) -> str:
        if self.state == "live":
            lag = f" lag:{self.kernel_dropped}" if self.kernel_dropped else ""
            return f"Kernel:{self.kernel_pid} live{lag}"
        return f"Kernel:{self.state}" + (f" ({self.detail})" if self.detail else "")


class StatusBar(Static):
    """Always-visible one-line status summary."""

    def __init__(self, data: StatusBarData, link: Optional[FeedLink] = None, **kwargs):
        super().__init__("", **kwargs)
        self._data = data
        self._link = link

    def refresh_display(self) -> None:
        text = self._data.to_string()
        self.update(f"{self._link.to_string()} | {text}" if self._link is not None else text)


class JarvisDashboard(App):
    """JARVIS Live Agent Dashboard."""

    BINDINGS = [
        # Textual puts the terminal in raw mode, so Ctrl+C arrives as a key,
        # not as SIGINT. It ends THIS process -- the dashboard -- only.
        ("ctrl+c", "quit", "Quit"),
        ("q", "quit", "Quit"),
    ]

    TITLE = "JARVIS Dashboard"
    CSS = """
    Screen {
        background: $surface;
    }
    #status-bar {
        dock: bottom;
        height: 1;
        background: $primary-background;
        color: $text;
        padding: 0 1;
    }
    RichLog {
        height: 1fr;
        scrollbar-size: 1 1;
    }
    """

    def __init__(self, socket_path: Optional[Path] = None, **kwargs):
        super().__init__(**kwargs)
        self.link = FeedLink(socket_path)
        self.pipeline_data = PipelineData()
        self.agents_data = AgentsData()
        self.system_data = SystemData()
        self.faults_data = FaultsData()
        self.ouroboros_data = OuroborosData()
        self.status_data = StatusBarData()
        self.consumer = TelemetryBusConsumer(
            self.pipeline_data, self.agents_data,
            self.system_data, self.faults_data, self.status_data,
            ouroboros=self.ouroboros_data,
        )
        self._pipeline_log: Optional[RichLog] = None
        self._agents_log: Optional[RichLog] = None
        self._system_log: Optional[RichLog] = None
        self._faults_log: Optional[RichLog] = None
        self._ouroboros_log: Optional[RichLog] = None
        self._status_bar: Optional[StatusBar] = None
        self._last_pipeline_count = 0
        self._last_system_count = 0

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent():
            with TabPane("Pipeline", id="pipeline"):
                yield RichLog(id="pipeline-log", highlight=True, markup=True)
            with TabPane("Agents", id="agents"):
                yield RichLog(id="agents-log", highlight=True, markup=True)
            with TabPane("System", id="system"):
                yield RichLog(id="system-log", highlight=True, markup=True)
            with TabPane("Faults", id="faults"):
                yield RichLog(id="faults-log", highlight=True, markup=True)
            with TabPane("Ouroboros", id="ouroboros"):
                yield RichLog(id="ouroboros-log", highlight=True, markup=True, wrap=True, min_width=50)
        yield StatusBar(self.status_data, self.link, id="status-bar")

    def on_mount(self) -> None:
        self._pipeline_log = self.query_one("#pipeline-log", RichLog)
        self._agents_log = self.query_one("#agents-log", RichLog)
        self._system_log = self.query_one("#system-log", RichLog)
        self._faults_log = self.query_one("#faults-log", RichLog)
        self._ouroboros_log = self.query_one("#ouroboros-log", RichLog)
        self._status_bar = self.query_one("#status-bar", StatusBar)
        self.set_interval(1.0, self._refresh_panels)
        if self.link.socket_path is not None:
            self.run_worker(self._follow_feed(), exclusive=True, group="feed", name="telemetry-feed")
        self._install_exit_signals()

    def _install_exit_signals(self) -> None:
        """SIGTERM / SIGHUP end the dashboard the way Ctrl+C does: through
        Textual's exit, so the terminal is restored. (On the main thread of
        the dashboard's own process -- the one place a handler may be set.)"""
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGHUP):
            try:
                loop.add_signal_handler(sig, self.exit)
            except (NotImplementedError, RuntimeError, ValueError):
                pass

    async def _follow_feed(self) -> None:
        """Follow the kernel's telemetry feed for as long as the dashboard
        runs: connect, check the hello, apply envelopes; on any loss (no
        kernel yet, kernel restarted, kernel silent past its heartbeat
        deadline) say so in the status bar and reconnect with backoff."""
        link = self.link
        backoff_initial = feed.io_timeout_s() / 10.0
        backoff = backoff_initial
        while True:
            writer = None
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_unix_connection(str(link.socket_path), limit=feed.max_line_bytes()),
                    timeout=feed.io_timeout_s())
                hello = feed.check_hello(json.loads(await asyncio.wait_for(reader.readline(),
                                                                          timeout=feed.io_timeout_s())))
                link.kernel_pid = hello.get("kernel_pid")
                if isinstance(hello.get("bus"), dict):
                    link.bus = hello["bus"]
                link.state, link.detail, link.kernel_dropped = "live", "", 0
                beat = float(hello.get("heartbeat_s") or feed.heartbeat_s())
                deadline = beat * feed.missed_beats()
                backoff = backoff_initial
                while True:
                    line = await asyncio.wait_for(reader.readline(), timeout=deadline)
                    if not line:
                        raise ConnectionError("the kernel closed the feed")
                    link.last_heard = time.time()
                    self._apply_line(line)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                link.state, link.detail = "lost", "kernel silent past its heartbeat"
            except (OSError, ConnectionError) as exc:
                waiting = isinstance(exc, (FileNotFoundError, ConnectionRefusedError))
                link.state = "waiting" if waiting else "lost"
                link.detail = (f"no kernel at {link.socket_path}" if isinstance(exc, FileNotFoundError)
                               else str(exc) or type(exc).__name__)
            except ValueError as exc:
                link.state, link.detail = "refused", str(exc)
            finally:
                if writer is not None:
                    writer.close()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, feed.heartbeat_s())

    def _apply_line(self, line: bytes) -> None:
        link = self.link
        try:
            message = json.loads(line)
        except ValueError:
            link.malformed += 1
            return
        if "envelope" in message:
            try:
                envelope = feed.envelope_from_dict(message["envelope"])
            except (TypeError, ValueError):
                link.malformed += 1
                return
            link.received += 1
            self.consumer.handle_sync(envelope)
        elif "heartbeat" in message:
            link.kernel_dropped = int(message.get("dropped") or link.kernel_dropped)
            if isinstance(message.get("bus"), dict):
                link.bus = message["bus"]
        elif "lag" in message:
            link.kernel_dropped = int((message["lag"] or {}).get("dropped") or 0)

    def _refresh_panels(self) -> None:
        self._refresh_pipeline()
        self._refresh_agents()
        self._refresh_system()
        self._refresh_faults()
        self._refresh_ouroboros()
        if self._status_bar:
            self._status_bar.refresh_display()

    def _refresh_pipeline(self) -> None:
        if not self._pipeline_log:
            return
        count = self.pipeline_data.total_commands
        if count == self._last_pipeline_count:
            return
        self._last_pipeline_count = count
        log = self._pipeline_log
        log.clear()
        for cmd in self.pipeline_data.commands:
            ts = datetime.fromtimestamp(cmd.timestamp).strftime("%H:%M:%S") if cmd.timestamp else "??:??:??"
            if cmd.is_proactive:
                log.write(f"[bold green]{ts}[/] [white]\"{cmd.command}\"[/] trace={cmd.trace_id}")
                log.write(f"  DETECT   proactive=true  conf={cmd.confidence:.2f}  signals={cmd.signals}")
                if cmd.expanded_intents:
                    log.write(f"  EXPAND   {len(cmd.expanded_intents)} intents {cmd.expanded_intents}")
                if cmd.mind_requests:
                    log.write(f"  MIND     {cmd.mind_requests} requests")
                if cmd.delegations:
                    log.write(f"  COORD    {cmd.delegations} delegations")
                log.write(f"  [bold green]DONE[/]     success={cmd.success_rate:.0%}  total={cmd.total_ms:.0f}ms")
            else:
                log.write(f"[dim]{ts}[/] [white]\"{cmd.command}\"[/] -> passthrough ({cmd.total_ms:.0f}ms)")

    def _refresh_agents(self) -> None:
        if not self._agents_log:
            return
        log = self._agents_log
        log.clear()
        log.write(f"[bold]AGENTS ({self.agents_data.initialized}/{self.agents_data.total_agents} initialized)[/]")
        log.write("")
        critical_names = {"coordinator_agent", "predictive_planner"}
        for name, agent in sorted(self.agents_data.agents.items()):
            is_critical = name in critical_names
            color = "green" if agent.state == "idle" else "yellow" if agent.state == "busy" else "red"
            prefix = "[bold]*[/]" if is_critical else " "
            tasks_str = f"  tasks:{agent.tasks_completed}" if agent.tasks_completed else ""
            log.write(f"  {prefix} [{color}]{name:<25}[/] [{color}]{agent.state}[/]{tasks_str}")

    def _refresh_system(self) -> None:
        if not self._system_log:
            return
        count = len(self.system_data.recent_transitions)
        if count == self._last_system_count and count > 0:
            return
        self._last_system_count = count
        log = self._system_log
        log.clear()
        lc = self.system_data.lifecycle_state
        lc_color = "green" if lc == "READY" else "yellow" if lc == "DEGRADED" else "red"
        log.write("[bold]J-PRIME LIFECYCLE[/]")
        log.write(f"  State:    [{lc_color}]{lc}[/]")
        log.write(f"  Restarts: {self.system_data.lifecycle_restarts}")
        log.write("")
        gs = self.system_data.gate_state
        gs_color = "green" if gs == "ACTIVE" else "yellow" if gs == "DEGRADED" else "red" if gs in ("BLOCKED", "TERMINAL") else "dim"
        log.write("[bold]REASONING GATE[/]")
        log.write(f"  State:    [{gs_color}]{gs}[/]")
        log.write(f"  Sequence: {self.system_data.gate_sequence}")
        if self.system_data.gate_deps:
            deps_str = "  ".join(f"{k}={v}" for k, v in self.system_data.gate_deps.items())
            log.write(f"  Deps:     {deps_str}")
        log.write("")
        # --- TELEMETRY BUS: the KERNEL's bus, as its heartbeats report it ---
        m = self.link.bus
        if m:
            log.write("[bold]TELEMETRY BUS[/]  [dim](kernel)[/]")
            log.write(f"  Emitted:     {m.get('emitted', 0):,}")
            log.write(f"  Delivered:   {m.get('delivered', 0):,}")
            log.write(f"  Dropped:     {m.get('dropped', 0):,}")
            log.write(f"  Deduped:     {m.get('deduped', 0):,}")
            log.write(f"  Dead-letter: {m.get('dead_letter', 0):,}")
            log.write(f"  Queue:       {m.get('queue_size', 0):,}")
        else:
            log.write("[dim]TELEMETRY BUS  (no heartbeat from the kernel yet)[/]")
        log.write("")
        log.write("[bold]FEED[/]")
        log.write(f"  Link:        {self.link.to_string()}")
        log.write(f"  Received:    {self.link.received:,}  malformed: {self.link.malformed:,}")
        log.write("")
        log.write("[bold]RECENT TRANSITIONS[/]")
        for t in list(self.system_data.recent_transitions)[-10:]:
            ts = datetime.fromtimestamp(t.timestamp).strftime("%H:%M:%S")
            log.write(f"  {ts}  {t.domain:<10} {t.from_state} -> {t.to_state}  ({t.trigger})")

    def _refresh_faults(self) -> None:
        if not self._faults_log:
            return
        log = self._faults_log
        log.clear()
        log.write(f"[bold]ACTIVE FAULTS ({len(self.faults_data.active_faults)})[/]")
        if not self.faults_data.active_faults:
            log.write("  [dim](none)[/]")
        for f in self.faults_data.active_faults:
            ts = datetime.fromtimestamp(f.timestamp).strftime("%H:%M:%S")
            log.write(f"  [red]{ts}[/]  {f.component}  {f.fault_class}  {f.message}")
        log.write("")
        log.write(f"[bold]RESOLVED ({len(self.faults_data.resolved_faults)})[/]")
        for f in list(self.faults_data.resolved_faults)[-10:]:
            ts = datetime.fromtimestamp(f.timestamp).strftime("%H:%M:%S")
            log.write(f"  [dim]{ts}[/]  {f.component}  {f.fault_class}  {f.resolution}  ({f.duration_ms:.0f}ms)")

    def _refresh_ouroboros(self) -> None:
        if not self._ouroboros_log:
            return
        content = format_ouroboros_display(self.ouroboros_data)
        self._ouroboros_log.clear()
        self._ouroboros_log.write(content)


async def run_dashboard(socket_path: Path) -> int:
    """Run the dashboard in THIS process, following the kernel's feed at
    *socket_path*. Returns the process exit code."""
    app = JarvisDashboard(socket_path=Path(socket_path))
    await app.run_async()
    return int(app.return_code or 0)
