"""footprints -- what a process holds, another user's included.

This user's processes are read through the OS reader. The window server and the system's own services
belong to other users, whom only a privileged reader may read; ``top`` is one, and gives the same
figure to a megabyte (the body benchmark's guide reads it the same way). Names and sizes only.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence

_MB = 1024 * 1024


class Held(NamedTuple):
    mb: Optional[float]              # None: it runs, and could not be read
    processes: int                   # how many run under the name (0: none, holding nothing)


def pids_of(reader: Any, names: Sequence[str]) -> Dict[str, List[int]]:
    """name -> the pids running an executable of that name."""
    found: Dict[str, List[int]] = {name: [] for name in names}
    for pid in reader.all_pids():
        name = os.path.basename(reader.exe_path(pid))
        if name in found:
            found[name].append(pid)
    return found


async def by_top(timeout_s: float) -> Dict[int, float]:
    """pid -> MB for every process, by one reading of ``top``; {} when it will not say."""
    from scripts.benchmarks.body.guide import parse_top

    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/top", "-l", "1", "-stats", "pid,mem,cmprs,command",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        said, _err = await asyncio.wait_for(proc.communicate(), timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return {}
    return {row["pid"]: row["mem_mb"] for row in parse_top(said.decode(errors="replace"))}


def held(reader: Any, pids: Mapping[str, Sequence[int]], top: Mapping[int, float]) -> Dict[str, Held]:
    """What each name's processes hold together: by the OS reader, else by *top*."""
    out: Dict[str, Held] = {}
    for name, those in pids.items():
        usages = {pid: reader.usage(pid) for pid in those}
        sizes = [usage.footprint / _MB if usage is not None else top.get(pid) for pid, usage in usages.items()]
        whole = None if any(size is None for size in sizes) else round(sum(sizes), 1)      # type: ignore[arg-type]
        out[name] = Held(whole, len(those))
    return out


async def read(reader: Any, own: Mapping[str, int], names: Sequence[str], timeout_s: float) -> Dict[str, Held]:
    """*own* (name -> pid) and every process running under one of *names*, now."""
    top = await by_top(timeout_s)
    return held(reader, {**pids_of(reader, names), **{name: [pid] for name, pid in own.items()}}, top)


__all__ = ["Held", "by_top", "held", "pids_of", "read"]
