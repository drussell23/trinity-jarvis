#!/usr/bin/env python3
"""terminal_rehearsal - see the supervisor's terminal without starting JARVIS.

Drives the REAL terminal pipeline -- the session log tee, the root logging
setup (``supervisor_ipc.configure_context_logging``), the kernel's own logger
(``UnifiedLogger``), the CLI renderer and its pinned status region -- with a
scripted boot and a scripted conversation. Nothing is booted: no backend, no
microphone, no model. What scrolls by is what a real run prints for the same
records, so a change to the view can be looked at, and tested, in seconds.

    python scripts/dev/terminal_rehearsal.py            # play it in this terminal
    python scripts/dev/terminal_rehearsal.py --screen   # play it in a pseudo-terminal
                                                        # and print the final screen
    python scripts/dev/terminal_rehearsal.py --plain    # as a pipe sees it (no terminal)

``--speed`` scales the scripted pauses (0 = as fast as it renders). Runtime
state (the session log, the boot timeline) goes to a temporary directory.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

#: The scripted boot: (phase, seconds it runs, records logged while it runs).
BOOT = (
    ("clean_slate", 0.6, (("backend.core.startup_state_machine", "INFO", "Component clean_slate ready (412ms)"),)),
    ("loading_experience", 0.3, ()),
    ("preflight", 1.0, (
        ("backend.core.gcp_vm_manager", "INFO", "GCP VM Manager enabled: project jarvis-473803"),
        ("backend.core.cost_tracker", "INFO", "Daily budget: $1.00"),
        ("backend.audio.mac_audio_daemon", "INFO", "[AudioDaemon] mac_standalone: daemon owns the microphone"),
    )),
    ("resources", 0.8, (
        ("backend.core.redis_client", "WARNING", "Redis at localhost:6379 refused the connection; cost updates stay local"),
    )),
    ("backend", 1.2, (("uvicorn.error", "INFO", "Uvicorn running on http://127.0.0.1:8010"),)),
    ("intelligence", 0.9, (("backend.core.prime_router", "INFO", "J-Prime answered in 1.1s"),)),
    ("trinity", 1.0, (("backend.core.ouroboros.governance.trinity_siblings", "INFO", "jprime up in 5.0s"),)),
)


def play(speed: float) -> None:
    """The scripted run, on whatever stdout this process has."""
    sys.path[:0] = [str(REPO), str(REPO / "backend")]
    state = Path(tempfile.mkdtemp(prefix="jarvis-rehearsal-"))
    os.environ["JARVIS_LOG_DIR"] = str(state)
    os.environ.setdefault("JARVIS_ELITE_DASHBOARD_PROBES", "0")

    def pause(seconds: float) -> None:
        if speed > 0:
            time.sleep(seconds * speed)

    # The kernel's own order: the session log, the root logger, then the
    # (heavy) imports.
    from backend.core import session_log
    session_log.start_session_log("rehearsal")
    from backend.core.supervisor_ipc import configure_context_logging
    configure_context_logging()
    import unified_supervisor as us
    from backend.core.boot_timeline import BootTimeline
    from backend.core.console_view import narrate

    kernel_log = us.UnifiedLogger()
    timeline = BootTimeline(time.time(), store=state / "boot_timeline.json")
    renderer = us._create_cli_renderer(os.environ.get("JARVIS_UI_MODE", "auto"),
                                       os.environ.get("JARVIS_UI_VERBOSITY", "ops"), False, False)
    renderer.start()
    dashboard = getattr(renderer, "_dashboard", None)
    if dashboard is not None:
        dashboard.attach_boot_timeline(timeline)

    def event(kind: "us.SupervisorEventType", message: str, phase: str, cid: str, **kw: object) -> None:
        renderer.handle_event(us.SupervisorEvent(event_type=kind, timestamp=time.time(), message=message,
                                                 phase=phase, correlation_id=cid, **kw))

    kernel = us.JarvisSystemKernel.__new__(us.JarvisSystemKernel)   # its presentation methods only
    kernel.config = type("Config", (), {"backend_port": 8010})()
    kernel._frontend_process = None
    kernel._print_startup_banner()
    kernel_log.info("[Kernel] JARVIS kernel initializing")
    for index, (phase, seconds, records) in enumerate(BOOT):
        cid = f"rehearsal-{index}"
        timeline.phase_started(phase, time.time())
        event(us.SupervisorEventType.PHASE_START, f"Phase: {phase}", phase, cid)
        kernel_log.info(f"[Kernel] Phase {index}: {phase}")
        began = time.time()
        for name, level, message in records:
            pause(seconds / (len(records) + 1))
            logging.getLogger(name).log(getattr(logging, level), message)
        pause(seconds / (len(records) + 1))
        if phase == "resources":
            kernel_log.warning("[Kernel] Docker is not running; container features are off")
        timeline.phase_ended(phase, time.time())
        event(us.SupervisorEventType.PHASE_END, f"Phase: {phase} complete", phase, cid,
              duration_ms=(time.time() - began) * 1000,
              severity=us.SupervisorEventSeverity.SUCCESS)
    timeline.completed(time.time())
    kernel_log.success("[Kernel] Startup complete")
    kernel._print_completion_banner(timeline.elapsed())

    # A conversation: the voice loop's live state (what the status region
    # shows while it happens) and the lines the command pipeline narrates.
    from backend.core import voice_activity as va

    def say(words: str) -> None:
        """The user speaks: the transcript grows word by word."""
        heard = ""
        for word in words.split():
            heard = f"{heard} {word}".strip()
            va.note(va.HEARING, heard)
            pause(0.12)

    pause(0.6)
    say("jarvis what time is it")
    va.note(va.THINKING, "jarvis what time is it")
    narrate("jarvis what time is it", "command")
    pause(0.8)
    va.note(va.SPEAKING)
    narrate("It's 7:42 in the evening.", "reply", suffix="1.2s")
    pause(0.6)
    va.note(va.IDLE)
    say("remind me to call the dentist")
    va.note(va.IDLE)
    narrate("heard, not for JARVIS: “remind me to call the dentist”", "heard")
    pause(0.4)
    say("jarvis open whatsapp and message zach saying running late")
    va.note(va.THINKING, "open whatsapp and message zach saying running late")
    narrate("open whatsapp and message zach saying running late", "command")
    pause(0.5)
    narrate("Opened WhatsApp", "detail")
    narrate("Typed “running late 🤖 - sent via JARVIS” to Zach", "detail")
    pause(0.8)
    va.note(va.SPEAKING)
    narrate("Sent to Zach on WhatsApp.", "reply", suffix="6.4s")
    pause(0.3)
    narrate("you spoke over JARVIS: it stopped after “…Sent to Zach”", "interrupted")
    va.note(va.IDLE)
    logging.getLogger("backend.audio.mac_voice_loop").warning(
        "[VoiceLoop] turn u-17 has no voice sample: raw_tap_behind (raw tap behind 412 ms, 0 frames lost)")
    logging.getLogger("backend.vision.lean_loop").error("vision call failed: HTTP 503 from the Mind (retrying once)")
    pause(1.0)
    renderer.stop()
    if dashboard is not None:
        dashboard.shutdown() if hasattr(dashboard, "shutdown") else None
    logging.shutdown()


def screen(argv: list, columns: int, rows: int, freeze_after: float = 0.0) -> str:
    """Play in a pseudo-terminal and return the screen as text (needs
    ``pyte``), with the scrollback above it: the final screen, or -- with
    *freeze_after* -- the screen that many seconds in, mid-run."""
    import pty
    import select
    import struct
    import fcntl
    import termios
    import pyte

    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe(sys.executable, [sys.executable, str(Path(__file__).resolve())] + argv,
                   dict(os.environ, TERM="xterm-256color", COLUMNS=str(columns), LINES=str(rows)))
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
    term = pyte.HistoryScreen(columns, rows, history=5000, ratio=1.0)
    stream = pyte.ByteStream(term)
    began = time.monotonic()
    while True:
        left = freeze_after - (time.monotonic() - began) if freeze_after > 0 else 60.0
        if left <= 0:
            os.kill(pid, 9)
            break
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            continue
        try:
            data = os.read(fd, 65536)
        except OSError:
            break
        if not data:
            break
        stream.feed(data)
    os.waitpid(pid, 0)
    history = ["".join(line[x].data for x in range(columns)).rstrip() for line in term.history.top]
    visible = [line.rstrip() for line in term.display]
    while visible and not visible[-1]:
        visible.pop()
    return "\n".join(history + visible)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--screen", action="store_true", help="play in a pseudo-terminal; print the final screen")
    parser.add_argument("--plain", action="store_true", help="play with stdout as a pipe")
    parser.add_argument("--speed", type=float, default=1.0, help="scale of the scripted pauses (0: none)")
    parser.add_argument("--freeze-after", type=float, default=0.0,
                        help="with --screen: print the screen this many seconds in, not the final one")
    parser.add_argument("--columns", type=int, default=110)
    parser.add_argument("--rows", type=int, default=44)
    args = parser.parse_args()
    if args.screen:
        print(screen(["--speed", str(args.speed)], args.columns, args.rows, args.freeze_after))
    elif args.plain and sys.stdout.isatty():
        import subprocess
        out = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--speed", str(args.speed)],
                             capture_output=True, text=True)
        sys.stdout.write(out.stdout + out.stderr)
    else:
        play(args.speed)


if __name__ == "__main__":
    main()
