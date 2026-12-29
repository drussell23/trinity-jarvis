"""The command line: ``python -m scripts.benchmarks.body preflight | start | guide | report``."""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import List

from scripts.benchmarks.sight import host
from scripts.benchmarks.sight.settings import Refused

from . import guide, preflight, report, runs

EXIT_OK, EXIT_STOPPED, EXIT_REFUSED = 0, 1, 3
KERNEL = "unified_supervisor.py"


def _arguments(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="scripts.benchmarks.body", description="One measured run of a live JARVIS.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("preflight", help="is this Mac clean enough to measure on? (changes nothing)")
    start = commands.add_parser("start", help="the preflight, then JARVIS, measured, in this terminal")
    start.add_argument("--profile", default="benchmark", help="a profile of the policy (default: benchmark)")
    start.add_argument("--allow-dirty", action="store_true", help="start although the preflight refuses; the report says so")
    for name, said in (("guide", "in a second terminal: what to say, and when"), ("report", "the run, in tables")):
        commands.add_parser(name, help=said).add_argument("run", nargs="?", default="", help="default: the newest")
    return parser.parse_args(argv)


def _check(_: argparse.Namespace) -> int:
    found = preflight.check()
    print(preflight.said(found))
    return EXIT_REFUSED if found["refusals"] else EXIT_OK


def _start(args: argparse.Namespace) -> int:
    from backend.core import measured_run

    guide.phases(args.profile)                           # a profile that does not exist is refused before anything
    found = preflight.check()
    print(preflight.said(found))
    if found["refusals"] and not args.allow_dirty:
        raise Refused("the machine is not clean. Restart the Mac, or pass --allow-dirty to measure anyway")
    run = runs.create({"profile": args.profile, "pid": os.getpid(), "began": time.time(), "preflight": found,
                       "commit": host.commit(), "machine": host.machine(host.os_reader())})
    print(f"\nRun {run.name}. Now, in a SECOND terminal:\n  python3 -m scripts.benchmarks.body guide\n", flush=True)
    kernel = Path(__file__).resolve().parents[3] / KERNEL
    os.chdir(kernel.parent)
    os.execve(sys.executable, [sys.executable, str(kernel)], {**os.environ, measured_run.ENV: str(run)})


def _guide(args: argparse.Namespace) -> int:
    run = runs.find(args.run)
    head, reader = runs.head(run), host.os_reader()

    def capture() -> "Path | None":
        return next(iter(report.capture_of(head["pid"], head["began"])), None)
    alive = guide.Alive(run, lambda: reader.usage(head["pid"]) is not None)
    done = guide.Guide(run, alive=alive, booted=guide.booted(capture)).walk(guide.phases(head["profile"]))
    print("\nDone. Press Ctrl-C in the JARVIS terminal, wait for it to stop, then:\n"
          "  python3 -m scripts.benchmarks.body report" if done
          else f"\nJARVIS stopped before the run was over: {alive.why}.")
    return EXIT_OK if done else EXIT_STOPPED


def _report(args: argparse.Namespace) -> int:
    from backend.core.sovereign_observer.capture import create_private

    run = runs.find(args.run)
    said = report.text(report.measure(run), report.baseline())
    kept = run / f"report-{time.strftime('%H%M%S')}.txt"
    fd = create_private(str(kept))
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(said)
    print(f"{said}\nKept: {kept}")
    return EXIT_OK


def main(argv: List[str]) -> int:
    args = _arguments(argv)
    try:
        return {"preflight": _check, "start": _start, "guide": _guide, "report": _report}[args.command](args)
    except (Refused, ValueError) as exc:
        print(f"[body] refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except KeyboardInterrupt:
        return EXIT_STOPPED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
