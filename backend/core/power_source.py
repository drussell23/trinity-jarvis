"""power_source - what the Mac runs on, and every change to it as it happens.

The power source (mains or battery), the battery's charge, whether Low Power
Mode is on and how hot macOS says the machine is: each read natively, once,
when it changes. Nothing here polls.

* **Reading** (:func:`read_native`): IOKit's power-source snapshot
  (``IOPSCopyPowerSourcesInfo``) for the source and the internal battery;
  ``NSProcessInfo`` for Low Power Mode and the thermal state, which on Apple
  Silicon is the operating system's own verdict.
* **Changes** (:class:`Events`): one thread runs a Core Foundation run loop
  holding IOKit's power-source notification
  (``IOPSNotificationCreateRunLoopSource``: plugged in, unplugged, the
  charge moved), and two Foundation observers
  (``NSProcessInfoThermalStateDidChangeNotification``,
  ``NSProcessInfoPowerStateDidChangeNotification``). Each wakes it; it reads
  once and hands on a reading only when something in it changed.

What a reading cannot say is ``None`` (or ``"unknown"``), never a guess:
a Mac with no battery has no charge, and a machine that is not a Mac has no
reading at all. Off macOS nothing is loaded and :class:`Events` does not
start. NEVER raises.

How long the Mac was ASLEEP is :mod:`backend.core.host_power`'s: this module
is about the power it runs on while it is awake.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional, Tuple

logger = logging.getLogger(__name__)

AC, BATTERY, UPS, UNKNOWN = "ac", "battery", "ups", "unknown"
NOMINAL, FAIR, SERIOUS, CRITICAL = "nominal", "fair", "serious", "critical"
THERMAL_STATES = (NOMINAL, FAIR, SERIOUS, CRITICAL)

#: IOKit's names for the providing power source (IOPSKeys.h).
_SOURCES = {"AC Power": AC, "Battery Power": BATTERY, "UPS Power": UPS}
_INTERNAL_BATTERY = "InternalBattery"
_UTF8 = 0x08000100


@dataclass(frozen=True)
class PowerReading:
    """The Mac's power at one moment. ``at`` is ``time.monotonic()``."""

    source: str = UNKNOWN                  # ac | battery | ups | unknown
    battery_pct: Optional[int] = None      # the internal battery's charge; None: there is none, or unread
    charging: Optional[bool] = None
    low_power_mode: Optional[bool] = None
    thermal: str = UNKNOWN                 # nominal | fair | serious | critical | unknown
    at: float = field(default=0.0, compare=False)

    def key(self) -> Tuple[Any, ...]:
        """What a change is made of (the moment it was read is not)."""
        return (self.source, self.battery_pct, self.charging, self.low_power_mode, self.thermal)

    def said(self) -> str:
        parts = [{AC: "on mains power", BATTERY: "on battery", UPS: "on a UPS"}.get(self.source, "power source unknown")]
        if self.battery_pct is not None:
            parts.append(f"battery {self.battery_pct}%" + (", charging" if self.charging else ""))
        if self.low_power_mode:
            parts.append("Low Power Mode on")
        if self.thermal not in (UNKNOWN, NOMINAL):
            parts.append(f"thermal {self.thermal}")
        return ", ".join(parts)


# -- the native libraries --------------------------------------------------------------------------------------------

_LIBS: List[Any] = []


def _libs() -> Optional[Tuple[Any, Any]]:
    """IOKit and CoreFoundation with the signatures this module calls, once;
    None off macOS or when they cannot be loaded."""
    if _LIBS:
        return _LIBS[0]
    found = None
    if sys.platform == "darwin":
        try:
            paths = [ctypes.util.find_library(name) for name in ("IOKit", "CoreFoundation")]
            if not all(paths):
                raise OSError(f"not found: {paths}")
            iokit, cf = (ctypes.cdll.LoadLibrary(str(path)) for path in paths)
            vp = ctypes.c_void_p
            for name, res, args in (
                ("IOPSCopyPowerSourcesInfo", vp, []),
                ("IOPSCopyPowerSourcesList", vp, [vp]),
                ("IOPSGetPowerSourceDescription", vp, [vp, vp]),
                ("IOPSGetProvidingPowerSourceType", vp, [vp]),
                ("IOPSNotificationCreateRunLoopSource", vp, [vp, vp]),
                ("IOPMAssertionCreateWithDescription", ctypes.c_int,
                 [vp, vp, vp, vp, vp, ctypes.c_double, vp, ctypes.POINTER(ctypes.c_uint32)]),
                ("IOPMAssertionRelease", ctypes.c_int, [ctypes.c_uint32]),
            ):
                fn = getattr(iokit, name)
                fn.restype, fn.argtypes = res, args
            for name, res, args in (
                ("CFStringCreateWithCString", vp, [vp, ctypes.c_char_p, ctypes.c_uint32]),
                ("CFRelease", None, [vp]),
                ("CFRunLoopGetCurrent", vp, []),
                ("CFRunLoopAddSource", None, [vp, vp, vp]),
                ("CFRunLoopRun", None, []),
                ("CFRunLoopStop", None, [vp]),
                ("CFRunLoopSourceInvalidate", None, [vp]),
            ):
                fn = getattr(cf, name)
                fn.restype, fn.argtypes = res, args
            found = (iokit, cf)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[PowerSource] IOKit could not be loaded (%s: %s): no power readings",
                           type(exc).__name__, exc)
    _LIBS.append(found)
    return found


def cf_string(text: str) -> Optional[int]:
    """A new CFString (the caller releases it), or None."""
    libs = _libs()
    if libs is None:
        return None
    return libs[1].CFStringCreateWithCString(None, text.encode("utf-8"), _UTF8) or None


def cf_release(ref: Optional[int]) -> None:
    libs = _libs()
    if libs is not None and ref:
        libs[1].CFRelease(ref)


def _process_info() -> Tuple[Optional[bool], str]:
    try:
        from Foundation import NSProcessInfo
        info = NSProcessInfo.processInfo()
        low = bool(info.isLowPowerModeEnabled()) if hasattr(info, "isLowPowerModeEnabled") else None
        raw = int(info.thermalState())
        return low, THERMAL_STATES[raw] if 0 <= raw < len(THERMAL_STATES) else UNKNOWN
    except Exception:  # noqa: BLE001
        return None, UNKNOWN


def _sources() -> Tuple[str, Optional[int], Optional[bool]]:
    libs = _libs()
    if libs is None:
        return UNKNOWN, None, None
    iokit = libs[0]
    blob = iokit.IOPSCopyPowerSourcesInfo()
    if not blob:
        return UNKNOWN, None, None
    listed = None
    try:
        import objc
        providing = iokit.IOPSGetProvidingPowerSourceType(blob)
        source = _SOURCES.get(str(objc.objc_object(c_void_p=providing)), UNKNOWN) if providing else UNKNOWN
        pct, charging = None, None
        listed = iokit.IOPSCopyPowerSourcesList(blob)
        for each in (objc.objc_object(c_void_p=listed) if listed else ()):
            described = iokit.IOPSGetPowerSourceDescription(blob, objc.pyobjc_id(each))
            if not described:
                continue
            desc = objc.objc_object(c_void_p=described)
            if str(desc.get("Type") or "") != _INTERNAL_BATTERY or not desc.get("Is Present", True):
                continue
            now, most = desc.get("Current Capacity"), desc.get("Max Capacity")
            if now is not None and most:
                pct = max(0, min(100, round(int(now) * 100 / int(most))))
            charging = bool(desc.get("Is Charging")) if desc.get("Is Charging") is not None else None
            break
        return source, pct, charging
    finally:
        cf_release(listed)
        cf_release(blob)


def read_native(*, clock: Callable[[], float] = time.monotonic) -> PowerReading:
    """The Mac's power now, read once. NEVER raises: what cannot be read is unknown."""
    try:
        source, pct, charging = _sources()
    except Exception:  # noqa: BLE001
        source, pct, charging = UNKNOWN, None, None
    low, thermal = _process_info()
    return PowerReading(source, pct, charging, low, thermal, at=float(clock()))


# -- changes, as they happen -------------------------------------------------------------------------------------------

_CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p)


class Events:
    """Hands *on_change* every reading that differs from the last one, from
    the moment :meth:`start` returns True. *on_change* runs on this class's
    thread (or the thread macOS posts its notification on): it must only
    hand the reading on. NEVER raises."""

    def __init__(self, on_change: Callable[[PowerReading], None], *,
                 read: Callable[[], PowerReading] = read_native, stop_wait_s: float) -> None:
        self._on_change = on_change
        self._read = read
        self._stop_wait_s = float(stop_wait_s)
        self._last: Optional[PowerReading] = None
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._loop_ref: Optional[int] = None
        self._source_ref: Optional[int] = None
        self._callback: Any = None
        self._observers: List[Any] = []
        self._ready = threading.Event()
        self._started = False

    @property
    def last(self) -> Optional[PowerReading]:
        return self._last

    def changed(self) -> Optional[PowerReading]:
        """Read now; hand the reading on when it differs. The reading when it
        did, else None. Also what each notification calls."""
        try:
            reading = self._read()
            with self._lock:
                if self._last is not None and self._last.key() == reading.key():
                    return None
                self._last = reading
            self._on_change(reading)
            return reading
        except Exception:  # noqa: BLE001
            logger.debug("[PowerSource] a change could not be handed on", exc_info=True)
            return None

    def start(self) -> bool:
        """Begin listening. False (said) when macOS's sources cannot be had:
        the caller then has only what it reads itself."""
        if self._started:
            return True
        if _libs() is None:
            return False
        self._thread = threading.Thread(target=self._run, name="power-source-events", daemon=True)
        self._thread.start()
        self._ready.wait(self._stop_wait_s)
        self._started = self._source_ref is not None
        if not self._started:
            logger.warning("[PowerSource] macOS's power notifications could not be registered: "
                           "changes to the power source are not seen as they happen")
        return self._started

    def _run(self) -> None:
        libs = _libs()
        try:
            iokit, cf = libs  # type: ignore[misc]
            self._callback = _CALLBACK(lambda _context: self.changed())
            source = iokit.IOPSNotificationCreateRunLoopSource(self._callback, None)
            if not source:
                return
            loop = cf.CFRunLoopGetCurrent()
            cf.CFRunLoopAddSource(loop, source, ctypes.c_void_p.in_dll(cf, "kCFRunLoopDefaultMode"))
            self._loop_ref, self._source_ref = loop, source
            self._observe()
        except Exception:  # noqa: BLE001
            logger.debug("[PowerSource] registration failed", exc_info=True)
            return
        finally:
            self._ready.set()
        self.changed()                                     # the state at the start is the first change
        cf.CFRunLoopRun()                                  # until stop(): no timer, no poll

    def _observe(self) -> None:
        try:
            import Foundation
            from backend.core.objc_boundary import objc_void_callback
            center = Foundation.NSNotificationCenter.defaultCenter()
            for name in (getattr(Foundation, "NSProcessInfoThermalStateDidChangeNotification",
                                 "NSProcessInfoThermalStateDidChangeNotification"),
                         getattr(Foundation, "NSProcessInfoPowerStateDidChangeNotification",
                                 "NSProcessInfoPowerStateDidChangeNotification")):
                # queue None: delivered on the posting thread, which needs no run loop of ours.
                # The block is void: changed() hands back the reading it handed on, and a
                # value returned into Objective-C aborts the process (objc_boundary).
                self._observers.append(center.addObserverForName_object_queue_usingBlock_(
                    name, None, None, objc_void_callback(lambda _note: self.changed(),
                                                         name=f"PowerSource.{name}")))
        except Exception:  # noqa: BLE001
            logger.warning("[PowerSource] thermal and Low Power Mode changes are not observed "
                           "(Foundation unavailable); they are read with each power-source change")

    def stop(self) -> None:
        try:
            if self._observers:
                import Foundation
                center = Foundation.NSNotificationCenter.defaultCenter()
                for token in self._observers:
                    center.removeObserver_(token)
                self._observers.clear()
        except Exception:  # noqa: BLE001
            pass
        libs = _libs()
        if libs is not None and self._loop_ref:
            if self._source_ref:
                libs[1].CFRunLoopSourceInvalidate(self._source_ref)
            libs[1].CFRunLoopStop(self._loop_ref)
        if self._thread is not None:
            self._thread.join(self._stop_wait_s)
            if self._thread.is_alive():
                logger.warning("[PowerSource] the events thread did not stop within %.1f s", self._stop_wait_s)
        if libs is not None and self._source_ref:
            cf_release(self._source_ref)
        self._thread, self._loop_ref, self._source_ref, self._started = None, None, None, False


__all__ = ["AC", "BATTERY", "CRITICAL", "Events", "FAIR", "NOMINAL", "PowerReading", "SERIOUS", "THERMAL_STATES",
           "UNKNOWN", "UPS", "cf_release", "cf_string", "read_native"]
