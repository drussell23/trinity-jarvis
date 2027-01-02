"""run -- the ``phase0`` command: one probe planned, guarded, run, and written as a run of rows.

A probe's module is loaded only when it is the one asked for. The probes that
take no picture (``ax``, ``browser``, ``observers``, ``overlays``) name no capture code at all:
a test reads their source and fails if one ever does. ``desktop`` captures the
whole display, and runs only when the operator says so (``--allow-full-display``).
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
from typing import Any, Awaitable, Callable, Dict, List, Tuple

from .. import guards, host, rows, settings
from ..settings import Refused

PROBES = ("coords", "layouts", "ocr", "ax", "browser", "desktop", "observers", "memory", "overlays")
VERDICT = "private-verdict"
LEVEL = 5                                            # after the benchmark's levels 0-4: its rows' ``level``
Measured = Callable[[int, str, Callable[[str], Dict[str, Any]], Callable[[rows.Run], Awaitable[None]]], int]


def arguments(commands: Any) -> None:
    """The command's own arguments, added to the benchmark's parser."""
    parser = commands.add_parser("phase0", help="what Tier 1 sight is built on, measured first (one probe a run)")
    parser.add_argument("probe", choices=[*PROBES, VERDICT])
    parser.add_argument("runs", nargs="*", help=f"{VERDICT}: the browser runs to judge together")
    parser.add_argument("--condition", help="what the machine is doing (the policy's conditions)")
    parser.add_argument("--theme", help="the test window's theme (default: the policy's first)")
    parser.add_argument("--seed", type=int, help="the scenes' seed (default: the policy's)")
    parser.add_argument("--app", action="append", help="ocr / browser: one of the policy's names (repeat)")
    parser.add_argument("--private-window", choices=["yes", "no"],
                        help="browser: whether the window in front is a private one (you say; it is then judged)")
    parser.add_argument("--allow-full-display", action="store_true",
                        help="desktop: capture everything on the display (nothing is written or sent)")


def target(module: Any, allow_full_display: bool) -> str:
    """What the probe looks at: ``nothing``, the test ``window``, or the whole ``display`` -- that last
    only for the probe that is about it, and only when the operator said so."""
    if not getattr(module, "FULL_DISPLAY", False):
        if allow_full_display:
            raise Refused("--allow-full-display is for the desktop probe: no other looks past the test window")
        return "window" if module.CAPTURES else "nothing"
    if not allow_full_display:
        raise Refused("this probe captures the whole display, everything on it included (nothing is written or "
                      "sent): say so with --allow-full-display")
    return guards.check_target(LEVEL, True)


def probe(name: str) -> Any:
    return importlib.import_module(f"{__package__}.{name}")


def _plan(module: Any, args: argparse.Namespace) -> Tuple[Any, List[Any], int]:
    if args.condition not in settings.names("conditions"):
        raise Refused(f"--condition is one of {', '.join(settings.names('conditions'))}, not {args.condition!r}")
    os_reader = host.os_reader()
    if module.CAPTURES:
        guards.check_ready(os_reader)                    # alone, and the screen showing
    else:
        guards.check_alone(os_reader)
    cases = module.plan(args)
    if not cases:
        raise Refused("the policy and the arguments leave nothing to measure")
    return os_reader, cases, args.seed if args.seed is not None else int(settings.number("seed"))


def _verdict(paths: List[str]) -> int:
    found = [row for path in paths for row in rows.load(path)]
    print(json.dumps(probe("browser").private_verdict(found), indent=2, sort_keys=True))
    return 0


def main(args: argparse.Namespace, measured: Measured, header: Callable[..., Dict[str, Any]], refused: int) -> int:
    """Run the probe asked for through the benchmark's own run (*measured*) and header."""
    if args.probe == VERDICT:
        return _verdict(args.runs)
    try:
        module = probe(args.probe)
        looked_at = target(module, args.allow_full_display)
        os_reader, cases, seed = _plan(module, args)
    except Refused as exc:
        print(f"[sight_bench] refused: {exc}", file=sys.stderr)
        return refused
    return measured(LEVEL, args.condition, lambda recorder: {**header(module, looked_at, cases, seed, recorder),
                                                             "probe": args.probe},
                    lambda run: module.run_cases(run, cases, seed=seed, os_reader=os_reader))


__all__ = ["LEVEL", "PROBES", "VERDICT", "arguments", "main", "probe", "target"]
