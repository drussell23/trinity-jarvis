"""observe -- the memory recorder beside a run.

The memory observer (``backend.core.sovereign_observer``) records the
processes whose command line matches one of its roles, and a benchmark run
is none of JARVIS's: with the policy's roles alone it would not be seen. So
a run starts a recorder of its own -- the same program, the policy's own
settings -- with one role added (``sight_bench.observer.role``), its own
lock (it never contends with a kernel's recorder) and its captures beside
the run's rows. Each case is marked in it, on the same monotonic clock as
every row. Fail-open, as for the kernel: a run without a recorder still
runs, and its header says so.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import dataclasses
from typing import Any

from . import rows, settings

ROLE = "sight_bench"


def recorder_settings() -> Any:
    """The policy's observer settings with the benchmark's role, folder and lock."""
    from backend.core.sovereign_observer import launch

    base = launch.configured()
    lock = state_dirs.get().ensure("runtime", "locks") / "sight_bench_observer.lock"
    return dataclasses.replace(base, roles={**base.roles, ROLE: str(settings.get("observer", "role"))},
                               out_dir=str(rows.folder() / "observer"), lock_path=str(lock))


def start() -> str:
    """Start the recorder; what happened, in words (the run's header keeps them)."""
    from backend.core.sovereign_observer import launch

    try:
        made = recorder_settings()
        (rows.folder() / "observer").mkdir(mode=0o700, exist_ok=True)
    except Exception as exc:  # noqa: BLE001 -- FAIL-OPEN: the run goes on unrecorded, and says so
        return f"not started ({type(exc).__name__}: {exc}); the run is not recorded"
    return launch.start(made)


def mark(stage: str) -> bool:
    """Tell the recorder a case began now. False when there is none to tell."""
    from backend.core.sovereign_observer import launch

    return launch.mark(stage)


def stop() -> str:
    from backend.core.sovereign_observer import launch

    return launch.stop()
