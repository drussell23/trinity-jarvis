"""``python -m scripts.benchmarks.sight`` -- the sight benchmark's command line (package docstring)."""
from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any, Awaitable, Callable, Dict, List

from . import budget, endtoend, guards, host, level0, level1, level2, level3, observe, rows, settings, summary, validity
from .phase0 import run as phase0
from .settings import Refused

EXIT_OK, EXIT_USAGE, EXIT_REFUSED, EXIT_FAILED, EXIT_CAPPED, EXIT_INVALID = 0, 2, 3, 1, 4, 5


def _arguments(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scripts.benchmarks.sight")
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("level0", help="capture: rates held and what each costs")
    capture.add_argument("--fps", action="append", type=int, help="a capture rate (repeat; default: the policy's)")
    notice = commands.add_parser("level1", help="notice: how fast Python learns the screen changed, and the cost")
    reading = commands.add_parser("level2", help="read: how long reading the text takes, and how right it is")
    asking = commands.add_parser("level3", help="understand: a model's answer about the test window (paid, capped)")
    for name in ("path", "shape", "question"):
        asking.add_argument(f"--{name}", action="append", help=f"a {name} to ask (repeat; default: the policy's)")
    whole = commands.add_parser("end-to-end", help="notice, read and understand a changing test window "
                                                   "(paid, capped): how far behind the screen is the model?")
    whole.add_argument("--path", action="append", help="a path of the cascade, in the order asked "
                                                       "(repeat; default: the policy's)")
    whole.add_argument("--design", default="today", help="today (one look at a time through the cascade) or "
                                                         "phase2b (sight's understand stage)")
    for level in (capture, notice, reading, asking, whole):
        level.add_argument("--scene", action="append", help="a scene to run (repeat; default: the level's)")
        level.add_argument("--theme", help="the test window's theme (default: the policy's first)")
        level.add_argument("--condition", required=True, help="what the machine is doing (the policy's conditions)")
        level.add_argument("--seed", type=int, help="the scenes' seed (default: the policy's)")
    for level in (capture, notice, reading):             # level 3 has no such flag: its pictures leave the machine
        level.add_argument("--allow-full-display", action="store_true",
                           help="capture the whole display instead of the test window (local levels only)")
    phase0.arguments(commands)
    commands.add_parser("summary", help="read a run back").add_argument("runs", nargs="+")
    return parser.parse_args(argv)


LEVELS = {"level0": (0, level0), "level1": (1, level1), "level2": (2, level2), "level3": (3, level3),
          "end-to-end": (4, endtoend)}


def _cases(args: argparse.Namespace, theme: str) -> Any:
    if args.command == "level2":
        return level2.plan(args.scene, theme)
    if args.command == "level3":
        return level3.plan(args.scene, theme, args.path, args.shape, args.question)
    if args.command == "end-to-end":
        return endtoend.plan(args.scene, theme, args.path, args.design)
    names = args.scene or settings.scene_names()
    if args.command == "level0":
        rates = args.fps or [int(fps) for fps in settings.numbers("capture", "fps")]
        return level0.plan(names, rates, theme)
    return level1.plan(names, theme)


def _plan(args: argparse.Namespace) -> Any:
    """Everything a run needs, decided before anything starts; :class:`Refused` says why not."""
    if args.condition not in settings.names("conditions"):
        raise Refused(f"--condition is one of {', '.join(settings.names('conditions'))}, not {args.condition!r}")
    os_reader = host.os_reader()
    guards.check_ready(os_reader)
    target = guards.check_target(LEVELS[args.command][0], getattr(args, "allow_full_display", False))
    cases = _cases(args, args.theme or settings.names("window", "themes")[0])
    asyncio.run(level0.extension())                      # current before anything starts (built if not)
    asyncio.run(_askable(cases))                         # every brain path it will ask can be asked here
    seed = args.seed if args.seed is not None else int(settings.number("seed"))
    return os_reader, target, cases, seed


async def _askable(cases: Any) -> None:
    from backend.core.env_bootstrap import load_env_once

    if validity.planned_paths(cases):
        load_env_once()                                  # the lanes' switches and keys, as the run will read them
        await validity.preflight(cases)


def _header(module: Any, target: str, cases: Any, seed: int, recorder: str) -> dict:
    from backend.core import policy_file

    policy = {settings.SECTION: settings.section(),
              "vision_loop.capture": policy_file.section("vision_loop").get("capture")}
    return host.header(policy, top_apps=int(settings.number("header", "top_apps")),
                       more={"target": target, "seed": seed, "cases": module.describe(cases),
                             "memory_recorder": recorder})


def _own_state() -> None:
    """What a run's streams learn stays with the benchmark: never in the cadence a live session learned."""
    import os

    from backend.core import thread_names

    os.environ["JARVIS_STREAM_LIVENESS_STATE_PATH"] = str(rows.folder() / "stream_cadence.json")
    os.environ.setdefault("VISION_LEAN_TMP_DIR", str(rows.folder() / "helper"))    # where the OCR helper is compiled
    thread_names.install()                               # threads say their names to the OS (level 1 reads one)


def run_level(args: argparse.Namespace) -> int:
    level, module = LEVELS[args.command]
    try:
        os_reader, target, cases, seed = _plan(args)
    except Refused as exc:
        print(f"[sight_bench] refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    return _measured(level, args.condition, lambda recorder: _header(module, target, cases, seed, recorder),
                     lambda run: module.run_cases(run, cases, seed=seed, target=target, os_reader=os_reader))


def _measured(level: int, condition: str, header: Callable[[str], Dict[str, Any]],
              body: Callable[[rows.Run], Awaitable[None]]) -> int:
    """One run: its file opened, its header written (*header*, given the memory recorder's state),
    *body* run, and its end said -- however it ends."""
    _own_state()
    run = rows.Run.open(level=level, condition=condition, commit=host.commit())
    run.row("run", **header(observe.start()))
    code = EXIT_OK
    try:
        asyncio.run(body(run))
        code = _judged(run)
    except budget.Capped as exc:                         # (a Refused: said first) the money is spent, not a fault
        run.end("capped", str(exc))
        code = EXIT_CAPPED
    except Refused as exc:
        run.end("refused", str(exc))
        code = EXIT_REFUSED
    except KeyboardInterrupt:
        run.end("stopped", "interrupted")
        code = EXIT_FAILED
    except Exception as exc:  # noqa: BLE001 -- the run's file says how it ended, then the error is shown
        run.end("failed", f"{type(exc).__name__}: {exc}")
        raise
    finally:
        observe.stop()
    print(summary.text(rows.load(run.path), str(run.path)))
    return code


def _judged(run: rows.Run) -> int:
    """The run's end, by what its rows show it measured (:mod:`validity`)."""
    verdict = validity.evaluate_run_validity(rows.load(run.path))
    if verdict is None:
        run.end("ok")
        return EXIT_OK
    run.end(verdict.name, verdict.why)
    print(f"[sight_bench] {verdict.name}: {verdict.why}", file=sys.stderr)
    return EXIT_INVALID


def main(argv: List[str]) -> int:
    args = _arguments(argv)
    if args.command == "summary":
        return summary.main(args.runs)
    if args.command == "phase0":
        return phase0.main(args, _measured, _header, EXIT_REFUSED)
    return run_level(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
