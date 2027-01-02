"""stall_lengths -- how long each freeze of an event loop lasted, one line when it is over.

``stall_ledger`` keeps WHERE the kernel's loop was held, and how long it had been gone when that was caught: a lower
bound. This keeps the whole length, for the memory recorder (``sovereign_observer``) to set beside what JARVIS held at
that moment. The stall sampler's thread writes it, in the kernel and in O+V alike, never the loop.

``loop-stalls.jsonl`` beside ``gc-pauses.jsonl`` in the log folder: ``{"kind": "stall", "t": when it ended, "pid",
"ms"}``, owner-only, started anew past the policy's ``stall_lengths.max_bytes`` (one older file is kept). The length is
from the loop's last tick before the freeze to the newest one when the sampler next looked: never too short, and too
long by at most one tick interval and one look (a quarter of the sampler's trigger); a 1.50 s freeze was written as
1.75 s. A freeze that never ended (the process was killed in
it) is not here. NEVER raises.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

logger = logging.getLogger(__name__)

SECTION = "stall_lengths"
_said = False


def path() -> Path:
    from backend.core.host_platform import log_dir

    return log_dir() / "loop-stalls.jsonl"


def keep(seconds: float) -> None:
    """Write down a freeze of this process's loop that has just ended. BLOCKS for one short append."""
    global _said
    try:
        from backend.core import gc_timing, policy_file
        from backend.core.measured_run import positive

        most = int(positive(policy_file.section(SECTION), "max_bytes")["max_bytes"])
        row = {"kind": "stall", "t": round(time.time(), 3), "pid": os.getpid(), "ms": round(seconds * 1000.0, 1)}
        gc_timing.append(path(), [row], most)
    except Exception as exc:  # noqa: BLE001
        if not _said:
            _said = True
            logger.warning("[StallLengths] a freeze was not written down (%s: %s)", type(exc).__name__, exc)


__all__ = ["SECTION", "keep", "path"]
