"""Memory readings from the macOS kernel, with no subprocess.

``memory_pressure`` and ``vm_stat`` only format numbers the kernel already
exposes, so running them costs a fork per reading and adds nothing:

* the free percentage ``memory_pressure`` prints is ``kern.memorystatus_level``;
* the page counts ``vm_stat`` prints are what psutil reads with
  ``host_statistics64``.

Everything here is cheap enough to call on an event loop, and returns None when
the reading doesn't exist on this platform. Callers fall back on their own.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import logging
import mmap
import os
import sys
from functools import lru_cache
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

_FREE_PCT_SYSCTL = b"kern.memorystatus_level"
_PRESSURE_SYSCTL = b"kern.memorystatus_vm_pressure_level"
_KERNEL_CRITICAL = 4  # DISPATCH_MEMORYPRESSURE_CRITICAL


def _env_pct(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def warn_free_pct() -> float:
    return _env_pct("JARVIS_MACOS_PRESSURE_WARN_FREE_PCT", 25.0)


def critical_free_pct() -> float:
    return _env_pct("JARVIS_MACOS_PRESSURE_CRITICAL_FREE_PCT", 10.0)


@lru_cache(maxsize=1)
def _libc() -> Optional[ctypes.CDLL]:
    try:
        return ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    except OSError as exc:
        logger.debug("libc unavailable: %s", exc)
        return None


def _sysctl_int(name: bytes) -> Optional[int]:
    if sys.platform != "darwin":
        return None
    libc = _libc()
    if libc is None:
        return None
    value = ctypes.c_int32(0)
    size = ctypes.c_size_t(ctypes.sizeof(value))
    try:
        failed = libc.sysctlbyname(
            name, ctypes.byref(value), ctypes.byref(size), None, ctypes.c_size_t(0),
        )
    except (AttributeError, OSError, ctypes.ArgumentError) as exc:
        logger.debug("sysctl %r failed: %s", name, exc)
        return None
    if failed or size.value != ctypes.sizeof(value):
        return None
    return int(value.value)


def macos_free_pct() -> Optional[int]:
    """System-wide free memory percentage, or None."""
    level = _sysctl_int(_FREE_PCT_SYSCTL)
    return level if level is not None and 0 <= level <= 100 else None


def macos_pressure_level() -> Optional[str]:
    """``critical``, ``warn`` or ``normal``, or None if unreadable.

    The kernel's own ``warn`` is deliberately not used. macOS holds that level
    with plenty of memory free (seen at 46% free), and acting on it would turn on
    memory shedding and GCP shift recommendations on a healthy machine. Its
    ``critical`` is rare and real, so it always counts.
    """
    free_pct = macos_free_pct()
    critical = _sysctl_int(_PRESSURE_SYSCTL) == _KERNEL_CRITICAL
    if free_pct is None:
        return "critical" if critical else None
    if critical or free_pct < critical_free_pct():
        return "critical"
    return "warn" if free_pct < warn_free_pct() else "normal"


def macos_page_counts() -> Optional[Tuple[int, int]]:
    """Cumulative (pageins, pageouts) in pages since boot, or None."""
    if sys.platform != "darwin":
        return None
    try:
        import psutil
        swap = psutil.swap_memory()
        return int(swap.sin) // mmap.PAGESIZE, int(swap.sout) // mmap.PAGESIZE
    except Exception as exc:  # noqa: BLE001 — absent, or OSError under a sandbox
        logger.debug("page counts unavailable: %s", exc)
        return None
