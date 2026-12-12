"""protocol -- what the kernel and the observer say to each other.

Two pipes the kernel makes: on the READY pipe the observer writes :data:`READY`
once its first sample is on disk; on the CONTROL pipe the kernel writes lines:
``MARK <stage> <mono_ns>`` when its boot enters a stage (:func:`mark_line`;
the observer writes it into the capture as a ``marker`` row, on the same
monotonic clock as every sample), and :data:`STOP` when it shuts down. An
observer that exits before it is ready says why by its exit code
(:data:`EXIT_REASONS`)."""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

READY = b"R"
STOP = b"STOP\n"
MARK = b"MARK"
#: The longest control line read; anything longer is not this protocol and is dropped.
MAX_LINE = 256
_STAGE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def mark_line(stage: str, mono_ns: int) -> Optional[bytes]:
    """The control line for *stage* entered at *mono_ns*; None for a stage
    name this protocol cannot carry (spaces, newlines, too long)."""
    if not isinstance(stage, str) or not _STAGE.fullmatch(stage):
        return None
    return b"%s %s %d\n" % (MARK, stage.encode(), int(mono_ns))


def split_lines(pending: bytes) -> Tuple[List[bytes], bytes]:
    """Complete lines in *pending*, and what is left of an unfinished one
    (dropped once longer than :data:`MAX_LINE`)."""
    *lines, rest = pending.split(b"\n")
    return [line for line in lines if len(line) <= MAX_LINE], (rest if len(rest) <= MAX_LINE else b"")


def parse_mark(line: bytes) -> Optional[Tuple[str, int]]:
    """``(stage, mono_ns)`` from a MARK line; None for anything else."""
    parts = line.split(b" ")
    if len(parts) != 3 or parts[0] != MARK or not parts[2].isdigit():
        return None
    stage = parts[1].decode("ascii", "replace")
    return (stage, int(parts[2])) if _STAGE.fullmatch(stage) else None

EXIT_OK = 0
EXIT_BAD_SETTINGS = 3
EXIT_NO_BACKEND = 4
EXIT_DUPLICATE = 5
EXIT_FAULT = 6

EXIT_REASONS = {
    EXIT_BAD_SETTINGS: "its settings were refused",
    EXIT_NO_BACKEND: "this OS has no observer backend yet",
    EXIT_DUPLICATE: "another observer holds the lock",
    EXIT_FAULT: "it failed before its first sample",
}
