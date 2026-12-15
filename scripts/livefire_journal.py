"""The run journal the live-fire scripts write, and where it goes.

``livefire_gap6``, ``livefire_gap6_clients`` and ``livefire_plan_approval``
each kept their own copy of this class and wrote into ``.livefire/`` at the
checkout's root, so every run left generated output in the source tree (nine
such journals were committed, recording the author's home folder).

A journal is a run record, so it lives in the log folder StateDirs names
(``backend/core/state_dirs.py``): ``<log>/livefire/<kind>-<timestamp>/``.
``--output-dir`` puts the run folder somewhere else instead. Paths recorded in
a journal are written relative to the checkout (or ``~``), so a journal
describes the run, not the machine it ran on.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:  # noqa: E402 -- after the checkout is on sys.path
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

#: The folder under the log role that holds every live-fire run.
LOG_SUBDIR = "livefire"


def portable(value: Any) -> Any:
    """``value`` with every absolute path inside this checkout written relative
    to it, and every other path in the user's home written from ``~``."""
    if isinstance(value, dict):
        return {k: portable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [portable(v) for v in value]
    if isinstance(value, pathlib.PurePath):
        value = str(value)
    if isinstance(value, str) and os.path.isabs(value):
        for base, shown in ((str(REPO_ROOT), "."), (os.path.expanduser("~"), "~")):
            if value == base or value.startswith(base.rstrip(os.sep) + os.sep):
                rest = os.path.relpath(value, base)
                return rest if shown == "." else os.path.join(shown, rest)
    return value


def run_dir(kind: str, output_dir: Optional[str] = None) -> pathlib.Path:
    """The folder this run's journal goes in: ``<output_dir or <log>/livefire>/
    <kind>-<timestamp>``. Not made here; :meth:`Journal.write` makes it."""
    name = "%s-%s" % (kind, time.strftime("%Y%m%d-%H%M%S"))
    if output_dir:
        return pathlib.Path(output_dir).expanduser().resolve() / name
    return state_dirs.get().path("log") / LOG_SUBDIR / name


def scratch_file(name: str) -> pathlib.Path:
    """A file a run writes for a helper process (made again every run), in the
    cache folder: never in the checkout."""
    return state_dirs.get().ensure("cache", LOG_SUBDIR) / name


def parse_args(description: str, argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--output-dir", default=None,
                        help="folder to put this run's journal folder in "
                             "(default: <log>/%s from backend/core/state_dirs.py)" % LOG_SUBDIR)
    return parser.parse_args(argv)


@dataclass
class Journal:
    """Append-only record of what happened during the run, written at the end
    so the closure artefact is auditable. ``tag`` prefixes what it prints."""

    tag: str = "livefire"
    steps: List[Dict[str, Any]] = field(default_factory=list)
    failures: List[str] = field(default_factory=list)

    def step(self, name: str, **kwargs: Any) -> None:
        kwargs = portable(kwargs)
        self.steps.append({"name": name, "ts": time.time(), **kwargs})
        shown = {k: v for k, v in kwargs.items() if k != "body"}
        print("[%s] %s  %s" % (self.tag, name, json.dumps(shown, default=str)))

    def fail(self, msg: str) -> None:
        self.failures.append(msg)
        print("[%s] FAIL: %s" % (self.tag, msg), file=sys.stderr)

    def write(self, path: pathlib.Path) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(json.dumps({"steps": self.steps, "failures": self.failures},
                                   indent=2, default=str))

    def finish(self, folder: pathlib.Path, exit_code: int) -> int:
        """Write ``folder/journal.json`` and say where it went."""
        out = folder / "journal.json"
        self.write(out)
        if exit_code == 0:
            print("[%s] PASS  journal=%s" % (self.tag, out))
        else:
            print("[%s] FAIL  journal=%s  failures=%d" % (self.tag, out, len(self.failures)),
                  file=sys.stderr)
        return exit_code
