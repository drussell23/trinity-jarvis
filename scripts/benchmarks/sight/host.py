"""host -- what a run's header says about the machine it ran on.

Every reading is a direct OS call through the memory observer's own backend
for this OS (``backend.core.sovereign_observer``): no child process is
started, and an OS without a backend says so instead of guessing. Other
apps are named with their size only -- never a window title, a document or
a command line.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import platform
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

_MB = 1024 * 1024
_REPO = Path(__file__).resolve().parents[3]


def os_reader() -> Any:
    """The OS reader, or None with nothing readable on this OS yet."""
    from backend.core.sovereign_observer import platform_backend

    return platform_backend.load()[0]


def commit() -> str:
    """The commit the harness ran from, with ``+`` when the tree has changes; "" outside a checkout."""
    def git(*args: str) -> str:
        done = subprocess.run(["git", "-C", str(_REPO), *args], capture_output=True, text=True, timeout=30)
        return done.stdout.strip() if done.returncode == 0 else ""
    head = git("rev-parse", "HEAD")
    return f"{head}+" if head and git("status", "--porcelain", "--untracked-files=no") else head


def _sysctl_text(name: str) -> str:
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    size = ctypes.c_size_t(0)
    if libc.sysctlbyname(name.encode(), None, ctypes.byref(size), None, 0) != 0:
        return ""
    raw = ctypes.create_string_buffer(size.value)
    if libc.sysctlbyname(name.encode(), raw, ctypes.byref(size), None, 0) != 0:
        return ""
    return raw.value.decode(errors="replace")


def machine(reader: Any) -> Dict[str, Any]:
    said: Dict[str, Any] = {"os": sys.platform, "os_version": platform.mac_ver()[0] or platform.release(),
                            "arch": platform.machine(), "cpus": os.cpu_count()}
    if sys.platform == "darwin":
        said["model"] = _sysctl_text("hw.model")
        said["chip"] = _sysctl_text("machdep.cpu.brand_string")
    if reader is not None:
        said["memory_mb"] = reader.memory()["total_mb"]
    return said


def power_source() -> Optional[str]:
    """What the Mac is running on ("AC Power", "Battery Power", ...); None where it cannot be asked."""
    if sys.platform != "darwin":
        return None
    try:
        iokit = ctypes.CDLL(ctypes.util.find_library("IOKit"))
        core = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        iokit.IOPSCopyPowerSourcesInfo.restype = ctypes.c_void_p
        iokit.IOPSGetProvidingPowerSourceType.restype = ctypes.c_void_p
        iokit.IOPSGetProvidingPowerSourceType.argtypes = [ctypes.c_void_p]
        core.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        core.CFRelease.argtypes = [ctypes.c_void_p]
        blob = iokit.IOPSCopyPowerSourcesInfo()
        text = ctypes.create_string_buffer(64)
        utf8 = 0x08000100
        named = core.CFStringGetCString(iokit.IOPSGetProvidingPowerSourceType(blob), text, len(text), utf8)
        core.CFRelease(blob)
        return text.value.decode() if named else None
    except (OSError, AttributeError, TypeError):
        return None


def power(reader: Any) -> Dict[str, Any]:
    said: Dict[str, Any] = {"source": power_source()}
    if reader is not None:
        said.update(reader.power())                      # low_power, thermal_state
    return said


def screen() -> Dict[str, Optional[bool]]:
    """Whether the screen is showing: ``locked`` (the session is behind the lock screen) and ``asleep`` (the main
    display is off). None for what cannot be asked: another OS, or no window session."""
    if sys.platform != "darwin":
        return {"locked": None, "asleep": None}
    import Quartz

    session = Quartz.CGSessionCopyCurrentDictionary()
    locked = bool(session.get("CGSSessionScreenIsLocked", False)) if session is not None else None
    return {"locked": locked, "asleep": bool(Quartz.CGDisplayIsAsleep(Quartz.CGMainDisplayID()))}


def apps(reader: Any, top: int) -> List[Dict[str, Any]]:
    """The *top* apps by memory: a name and a size each, nothing else."""
    from backend.core.sovereign_observer.readings import app_name

    sizes: Dict[str, float] = defaultdict(float)
    for pid in reader.all_pids() if reader is not None else []:
        used = reader.usage(pid)
        path = reader.exe_path(pid) if used is not None else ""
        if used is not None and path:
            sizes[app_name(path)] += used.footprint / _MB
    ranked = sorted(sizes.items(), key=lambda item: -item[1])[:top]
    return [{"name": name, "footprint_mb": round(size, 1)} for name, size in ranked]


def header(policy: Mapping[str, Any], *, top_apps: int, more: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The fields of a run's ``run`` row."""
    reader = os_reader()
    return {"machine": machine(reader), "power": power(reader), "screen": screen(), "apps": apps(reader, top_apps),
            "memory": {k: v for k, v in (reader.memory() if reader is not None else {}).items() if k != "counters"},
            "policy": dict(policy), "python": platform.python_version(), **dict(more or {})}
