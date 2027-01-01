"""darwin -- the observer's macOS backend.

Every reading is one call into the system's own libraries -- libproc,
Mach, sysctl, kqueue, the Objective-C runtime -- never a child process: the
recorder it replaces forked ``ps``, ``vm_stat``, ``sysctl``, ``pmset`` and an
``lsof`` per process, each fork a copy of page tables on a Mac already in
swap. The struct layouts and numbers below are the OS's ABI
(``<sys/proc_info.h>``, ``<sys/resource.h>``, ``<mach/host_info.h>``,
``<sys/sysctl.h>``), not settings.

The interface every backend offers (``platform_backend``): ``all_pids``,
``child_pids``, ``info``, ``argv``, ``exe_path``, ``usage``, ``threads``, ``memory``,
``power``, ``mapped_files``, ``Watch``. Two more read the calling process alone, for the per-turn memory
attribution of a measured run (``memory_attribution``): ``own_memory`` and ``regions``.
"""
from __future__ import annotations

import ctypes
import select
import struct
import os
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Set

NAME = "darwin"

_SYSTEM_LIBRARY = "/usr/lib/libSystem.B.dylib"
_OBJC_LIBRARY = "/usr/lib/libobjc.A.dylib"
_FOUNDATION = "/System/Library/Frameworks/Foundation.framework/Foundation"
_IOKIT = "/System/Library/Frameworks/IOKit.framework/IOKit"
_CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_CF_UTF8 = 0x08000100                                    # kCFStringEncodingUTF8
_CF_SINT64 = 4                                           # kCFNumberSInt64Type
#: The GPU driver's own count of the unified memory it has in use
#: (IOAccelerator's PerformanceStatistics; the number ``ioreg`` shows).
_GPU_STATS, _GPU_IN_USE = b"PerformanceStatistics", b"In use system memory"

_PIDTBSDINFO, _BSDINFO_SIZE = 3, 136                    # proc_bsdinfo
_BSD_PPID_AT, _BSD_COMM_AT, _BSD_START_AT = 16, 48, 120
_COMM_LEN = 16
_PIDREGIONPATHINFO2 = 22                                # file-backed regions only
_PIDLISTTHREADS, _PIDTHREADINFO = 6, 5                  # a process's thread handles; one thread's proc_threadinfo
_THREADINFO_FORMAT = "QQ8i64s"                          # user ns, system ns, eight ints, the thread's name
_THREADINFO_SIZE = struct.calcsize(_THREADINFO_FORMAT)
_HANDLE_SIZE = 8
_REGION_SIZE, _REGION_SPAN_AT, _REGION_PATH_AT = 1272, 80, 248
_PATH_MAX = 4096
_RUSAGE_INFO_V4 = 4
_RUSAGE_V4 = (
    "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size",
    "resident_size", "phys_footprint", "proc_start_abstime", "proc_exit_abstime",
    "child_user_time", "child_system_time", "child_pkg_idle_wkups", "child_interrupt_wkups",
    "child_pageins", "child_elapsed_abstime", "diskio_bytesread", "diskio_byteswritten",
    "cpu_time_qos_default", "cpu_time_qos_maintenance", "cpu_time_qos_background",
    "cpu_time_qos_utility", "cpu_time_qos_legacy", "cpu_time_qos_user_initiated",
    "cpu_time_qos_user_interactive", "billed_system_time", "serviced_system_time",
    "logical_writes", "lifetime_max_phys_footprint", "instructions", "cycles", "billed_energy",
    "serviced_energy", "interval_max_phys_footprint", "runnable_time",
)
_RUSAGE_FORMAT = "16x" + "Q" * len(_RUSAGE_V4)          # a uuid, then the counters
_HOST_VM_INFO64, _VM_INFO64_COUNT = 4, 38
_VM_FORMAT = "4I9Q2I4Q4IQ"                              # vm_statistics64
_VM_FIELDS = (
    "free", "active", "inactive", "wired", "zero_fill", "reactivations", "pageins", "pageouts",
    "faults", "cow_faults", "lookups", "hits", "purges", "purgeable", "speculative",
    "decompressions", "compressions", "swapins", "swapouts", "compressor", "throttled",
    "external", "internal", "uncompressed",
)
_CTL_KERN, _KERN_PROCARGS2 = 1, 49
_TASK_VM_INFO, _TASK_VM_WORDS = 22, 128                 # task_vm_info, asked for with room for a longer one
_TASK_VM_FORMAT = "Qii17Q"                              # through phys_footprint (its revision 1)
_TASK_VM_FIELDS = (
    "virtual_size", "region_count", "page_size", "resident_size", "resident_size_peak", "device",
    "device_peak", "internal", "internal_peak", "external", "external_peak", "reusable", "reusable_peak",
    "purgeable_volatile_pmap", "purgeable_volatile_resident", "purgeable_volatile_virtual", "compressed",
    "compressed_peak", "compressed_lifetime", "phys_footprint",
)
_PIDREGIONINFO, _REGIONINFO_SIZE = 7, 96                # proc_regioninfo: every region, with who asked for it
_REGIONINFO_FORMAT = "4IQ14IQQ"
_REGION_TAG_AT, _REGION_RESIDENT_AT, _REGION_SWAPPED_AT, _REGION_DIRTIED_AT = 7, 8, 10, 11
#: VM_MEMORY_* of <mach/vm_statistics.h>: the tag a region was asked for under. One not named here
#: is reported by its number.
_REGION_TAGS = {
    0: "untagged", 1: "malloc", 2: "malloc_small", 3: "malloc_large", 4: "malloc_huge", 7: "malloc_tiny",
    8: "malloc_large_reusable", 9: "malloc_large_reused", 11: "malloc_nano", 12: "malloc_medium",
    21: "iokit", 30: "stack", 32: "shared_pmap", 33: "dylib", 35: "unshared_pmap", 40: "appkit",
    41: "foundation", 42: "coregraphics", 52: "cgimage", 54: "coregraphics_data", 57: "cg_backingstores",
    60: "dyld", 61: "dyld_malloc", 62: "sqlite", 68: "coreimage", 70: "imageio", 73: "os_alloc_once",
    74: "libdispatch", 75: "accelerate", 82: "swift_runtime", 83: "swift_metadata", 88: "iosurface",
    90: "audio", 100: "ioaccelerator",
}
_HOST_CPU_LOAD_INFO, _CPU_STATE_MAX = 3, 4
_CPU_STATES = ("user", "system", "idle", "nice")      # host_cpu_load_info, in CPU_STATE_* order
_MB = 1024 * 1024


class Info(NamedTuple):
    pid: int
    ppid: int
    started_us: int
    comm: str


class Usage(NamedTuple):
    footprint: int
    resident: int
    lifetime_max: int
    cpu_ns: float
    pageins: int
    wakeups: int
    read_bytes: int
    written_bytes: int


class Thread(NamedTuple):
    handle: int             # the kernel's handle: the same for as long as the thread lives
    cpu_ns: int             # user + system, in nanoseconds (this struct's times are not Mach units)
    name: str               # what the thread called itself (pthread_setname_np); "" when it did not


_cache: Dict[str, Any] = {}


def _libc() -> Any:
    lib = _cache.get("libc")
    if lib is None:
        lib = ctypes.CDLL(_SYSTEM_LIBRARY, use_errno=True)
        lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        lib.mach_host_self.restype = ctypes.c_uint32
        _cache["libc"] = lib
    return lib


def _libc_holding_the_lock() -> Any:
    """The same library through a handle that KEEPS the interpreter lock for
    the call. For a call of a few microseconds: a ``CDLL`` call offers the
    lock to any thread waiting for it, so a caller that asks often (the
    import ledger: twice an import, thousands in a boot) is parked that
    often behind whoever took it. On 2026-12-27 the event loop's thread was
    found here 17 times, 0.5 to 1.8 s each, behind threads loading torch and
    transformers -- for a read that takes 3.5 us.

    This removes the offer, not the wait: a thread that keeps the lock in
    native code still parks every other thread at its next switch point."""
    lib = _cache.get("libc_held")
    if lib is None:
        lib = ctypes.PyDLL(_SYSTEM_LIBRARY)
        lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        _cache["libc_held"] = lib
    return lib


def ns_per_tick() -> float:
    """Nanoseconds per Mach time unit (CPU times are kept in these)."""
    if "ns_per_tick" not in _cache:
        base = (ctypes.c_uint32 * 2)()
        _libc().mach_timebase_info(base)
        _cache["ns_per_tick"] = base[0] / base[1] if base[1] else 1.0
    return _cache["ns_per_tick"]


def all_pids() -> List[int]:
    """Every process's id, from the kernel's table (no ``ps``): one call,
    into a table sized from the last count (grown when it came back full)."""
    lib = _libc()
    while True:
        table = _cache.get("pids")
        if table is None:
            table = _cache["pids"] = (ctypes.c_int * (2 * max(1, lib.proc_listallpids(None, 0))))()
        got = lib.proc_listallpids(table, ctypes.sizeof(table))
        if got < len(table):
            return [pid for pid in table[:max(0, got)] if pid > 0]
        del _cache["pids"]


def child_pids(pid: int) -> List[int]:
    """The ids of *pid*'s children: the OS filters its table by parent, so
    nothing about any other process is returned."""
    lib = _libc()
    while True:
        table = _cache.setdefault("children", (ctypes.c_int * 64)())
        got = lib.proc_listchildpids(pid, table, ctypes.sizeof(table))
        if got < len(table):
            return [child for child in table[:max(0, got)] if child > 0]
        _cache["children"] = (ctypes.c_int * (2 * len(table)))()     # it came back full: grow


def info(pid: int) -> Optional[Info]:
    """Parent, start time and short name; None for a process that is gone."""
    raw = ctypes.create_string_buffer(_BSDINFO_SIZE)
    if _libc().proc_pidinfo(pid, _PIDTBSDINFO, 0, raw, _BSDINFO_SIZE) != _BSDINFO_SIZE:
        return None
    ppid = struct.unpack_from("I", raw.raw, _BSD_PPID_AT)[0]
    seconds, micros = struct.unpack_from("QQ", raw.raw, _BSD_START_AT)
    comm = raw.raw[_BSD_COMM_AT:_BSD_COMM_AT + _COMM_LEN].split(b"\0")[0]
    return Info(pid, ppid, seconds * 1_000_000 + micros, comm.decode(errors="replace"))


def parse_procargs(raw: bytes) -> Optional[List[str]]:
    """``KERN_PROCARGS2``: argc, the executable's path, then the arguments."""
    if len(raw) < 4:
        return None
    argc = struct.unpack_from("i", raw)[0]
    parts = [part for part in raw[4:].split(b"\0") if part]
    return [part.decode(errors="replace") for part in parts[1:1 + argc]]


def argv(pid: int) -> Optional[List[str]]:
    """The process's arguments (this user's processes only); None when unreadable."""
    lib = _libc()
    mib = (ctypes.c_int * 3)(_CTL_KERN, _KERN_PROCARGS2, pid)
    size = ctypes.c_size_t(0)
    if lib.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value < 4:
        return None
    raw = ctypes.create_string_buffer(size.value)
    if lib.sysctl(mib, 3, raw, ctypes.byref(size), None, 0) != 0:
        return None
    return parse_procargs(raw.raw[:size.value])


def exe_path(pid: int) -> str:
    raw = ctypes.create_string_buffer(_PATH_MAX)
    got = _libc().proc_pidpath(pid, raw, _PATH_MAX)
    return raw.value.decode(errors="replace") if got > 0 else ""


def usage(pid: int) -> Optional[Usage]:
    """Footprint (what Activity Monitor calls Memory), resident size, CPU,
    page-ins, wake-ups and disk; None when the process is gone or not ours."""
    raw = ctypes.create_string_buffer(struct.calcsize(_RUSAGE_FORMAT))
    if _libc_holding_the_lock().proc_pid_rusage(pid, _RUSAGE_INFO_V4, raw) != 0:
        return None
    f = dict(zip(_RUSAGE_V4, struct.unpack_from(_RUSAGE_FORMAT, raw.raw)))
    if f["proc_exit_abstime"]:
        return None                         # exited, not yet reaped: not running
    return Usage(footprint=f["phys_footprint"], resident=f["resident_size"],
                 lifetime_max=f["lifetime_max_phys_footprint"],
                 cpu_ns=(f["user_time"] + f["system_time"]) * ns_per_tick(), pageins=f["pageins"],
                 wakeups=f["pkg_idle_wkups"] + f["interrupt_wkups"],
                 read_bytes=f["diskio_bytesread"], written_bytes=f["diskio_byteswritten"])


def _thread_handles(pid: int) -> Optional[bytes]:
    """The handles of *pid*'s threads, packed; None when the process is gone
    or is not this user's (no task port is asked for: the kernel answers
    only for processes this user may inspect)."""
    lib = _libc()
    while True:
        table = _cache.setdefault("threads", ctypes.create_string_buffer(_HANDLE_SIZE * 64))
        got = lib.proc_pidinfo(pid, _PIDLISTTHREADS, 0, table, len(table))
        if got <= 0:
            return None
        if got < len(table):
            return table.raw[:got - got % _HANDLE_SIZE]
        _cache["threads"] = ctypes.create_string_buffer(2 * len(table))      # it came back full: grow


def threads(pid: int) -> Optional[List[Thread]]:
    """Each thread of *pid*: its handle, the CPU time it has used and its
    name. Two calls into libproc per thread, no fork, no task port. None for
    a process that is gone or not this user's; a thread that ended between
    the two calls is left out."""
    handles = _thread_handles(pid)
    if handles is None:
        return None
    lib, raw, found = _libc(), ctypes.create_string_buffer(_THREADINFO_SIZE), []
    for (handle,) in struct.iter_unpack("Q", handles):
        if lib.proc_pidinfo(pid, _PIDTHREADINFO, handle, raw, _THREADINFO_SIZE) != _THREADINFO_SIZE:
            continue
        fields = struct.unpack(_THREADINFO_FORMAT, raw.raw)
        name = fields[10].split(b"\0", 1)[0].decode("utf-8", "replace")
        found.append(Thread(handle, fields[0] + fields[1], name))
    return found


def _sysctl(name: str, size: int) -> bytes:
    raw = ctypes.create_string_buffer(size)
    length = ctypes.c_size_t(size)
    if _libc().sysctlbyname(name.encode(), raw, ctypes.byref(length), None, 0) != 0:
        raise OSError(ctypes.get_errno(), f"sysctl {name}")
    return raw.raw[:length.value]


def _constant(name: str) -> int:
    """A 64-bit value fixed while the machine runs (page size, memory size)."""
    if name not in _cache:
        _cache[name] = struct.unpack("Q", _sysctl(name, 8))[0]
    return _cache[name]


def _vm_counts() -> Dict[str, int]:
    lib = _libc()
    raw = (ctypes.c_uint32 * _VM_INFO64_COUNT)()
    count = ctypes.c_uint32(_VM_INFO64_COUNT)
    if lib.host_statistics64(lib.mach_host_self(), _HOST_VM_INFO64, raw, ctypes.byref(count)) != 0:
        raise OSError("host_statistics64 refused")
    return dict(zip(_VM_FIELDS, struct.unpack_from(_VM_FORMAT, bytes(raw))))


def cpu_ticks() -> Dict[str, int]:
    """The whole machine's cumulative CPU ticks per state (``host_statistics``,
    ``HOST_CPU_LOAD_INFO``): their deltas give system CPU use without a
    process, a sleep or a shared "last call" (``psutil.cpu_percent``)."""
    lib = _libc()
    raw = (ctypes.c_uint32 * _CPU_STATE_MAX)()
    count = ctypes.c_uint32(_CPU_STATE_MAX)
    if lib.host_statistics(lib.mach_host_self(), _HOST_CPU_LOAD_INFO, raw, ctypes.byref(count)) != 0:
        raise OSError("host_statistics refused")
    return dict(zip(_CPU_STATES, raw))


def memory() -> Dict[str, Any]:
    """The machine's memory: sizes in MB, the kernel's pressure level
    (1 normal, 2 warn, 4 critical) and cumulative paging counters."""
    pages, page = _vm_counts(), _constant("hw.pagesize")
    swap_total, _, swap_used = struct.unpack_from("QQQ", _sysctl("vm.swapusage", 32))
    mb = {name: round(pages[name] * page / _MB, 1)
          for name in ("free", "active", "inactive", "wired", "compressor", "speculative", "purgeable")}
    return {**{f"{name}_mb": value for name, value in mb.items()},
            "total_mb": round(_constant("hw.memsize") / _MB, 1),
            "swap_total_mb": round(swap_total / _MB, 1), "swap_used_mb": round(swap_used / _MB, 1),
            "pressure_level": struct.unpack("i", _sysctl("kern.memorystatus_vm_pressure_level", 4))[0],
            "free_pct": struct.unpack("i", _sysctl("kern.memorystatus_level", 4))[0],
            "counters": {name: pages[name] for name in ("pageins", "pageouts", "swapins", "swapouts")}}


def boot_session() -> str:
    """This boot's id (``kern.bootsessionuuid``): a new one at every boot."""
    return _sysctl("kern.bootsessionuuid", 64).split(b"\0", 1)[0].decode("ascii")


def _iokit() -> Any:
    """IOKit and CoreFoundation with the calls :func:`gpu_memory` makes, typed once."""
    if "iokit" not in _cache:
        io, cf, ptr = ctypes.CDLL(_IOKIT), ctypes.CDLL(_CORE_FOUNDATION), ctypes.c_void_p
        io.IOServiceMatching.restype = ptr
        io.IOServiceGetMatchingServices.argtypes = [ctypes.c_uint32, ptr, ctypes.POINTER(ctypes.c_uint32)]
        io.IOIteratorNext.restype = ctypes.c_uint32
        io.IORegistryEntryCreateCFProperty.argtypes = [ctypes.c_uint32, ptr, ptr, ctypes.c_uint32]
        io.IORegistryEntryCreateCFProperty.restype = ptr
        cf.CFStringCreateWithCString.argtypes, cf.CFStringCreateWithCString.restype = [ptr, ctypes.c_char_p,
                                                                                        ctypes.c_uint32], ptr
        cf.CFDictionaryGetValue.argtypes, cf.CFDictionaryGetValue.restype = [ptr, ptr], ptr
        cf.CFNumberGetValue.argtypes = [ptr, ctypes.c_int, ptr]
        cf.CFRelease.argtypes = [ptr]
        keys = [cf.CFStringCreateWithCString(None, key, _CF_UTF8) for key in (_GPU_STATS, _GPU_IN_USE)]
        _cache["iokit"] = (io, cf, keys)
    return _cache["iokit"]


def _in_use(io: Any, cf: Any, keys: List[int], service: int) -> int:
    stats = io.IORegistryEntryCreateCFProperty(service, keys[0], None, 0)
    if not stats:
        return 0
    try:
        number, value = cf.CFDictionaryGetValue(stats, keys[1]), ctypes.c_int64(0)
        return value.value if number and cf.CFNumberGetValue(number, _CF_SINT64, ctypes.byref(value)) else 0
    finally:
        cf.CFRelease(stats)


def gpu_memory() -> Dict[str, float]:
    """The unified memory the GPU drivers have in use, in MB (wired: not
    reclaimable while in use, and not in any process's footprint)."""
    io, cf, keys = _iokit()
    found = ctypes.c_uint32(0)
    if io.IOServiceGetMatchingServices(0, io.IOServiceMatching(b"IOAccelerator"), ctypes.byref(found)) != 0:
        raise OSError("IOServiceGetMatchingServices refused")
    total = 0
    try:
        while service := io.IOIteratorNext(found):
            total += _in_use(io, cf, keys, service)
            io.IOObjectRelease(service)
    finally:
        io.IOObjectRelease(found)
    return {"gpu_in_use_mb": round(total / _MB, 1)}


def _process_info() -> Any:
    """``NSProcessInfo.processInfo`` and a message sender, made once."""
    if "objc" not in _cache:
        objc = ctypes.CDLL(_OBJC_LIBRARY)
        ctypes.CDLL(_FOUNDATION)
        objc.objc_getClass.restype = objc.sel_registerName.restype = ctypes.c_void_p
        send = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        as_object = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(send)
        as_long = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(send)
        shared = as_object(objc.objc_getClass(b"NSProcessInfo"), objc.sel_registerName(b"processInfo"))
        _cache["objc"] = (objc, as_long, shared)
    return _cache["objc"]


def power() -> Dict[str, Any]:
    """Low Power Mode and the thermal state (0 nominal .. 3 critical)."""
    objc, as_long, shared = _process_info()
    return {"low_power": bool(as_long(shared, objc.sel_registerName(b"isLowPowerModeEnabled"))),
            "thermal_state": int(as_long(shared, objc.sel_registerName(b"thermalState")))}


def own_memory() -> Optional[Dict[str, int]]:
    """This process's own ``footprint``, ``compressed`` and ``internal`` bytes; None when the task will
    not say. A process may read its own compressed size (TASK_VM_INFO); another's needs a privilege."""
    lib = _libc()
    lib.task_info.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    raw, words = ctypes.create_string_buffer(_TASK_VM_WORDS * 4), ctypes.c_uint32(_TASK_VM_WORDS)
    task = ctypes.c_uint32.in_dll(lib, "mach_task_self_").value
    if lib.task_info(task, _TASK_VM_INFO, raw, ctypes.byref(words)) != 0:
        return None
    if words.value * 4 < struct.calcsize(_TASK_VM_FORMAT):
        return None                                     # a kernel older than the footprint field
    f = dict(zip(_TASK_VM_FIELDS, struct.unpack_from(_TASK_VM_FORMAT, raw.raw)))
    return {"footprint": f["phys_footprint"], "compressed": f["compressed"], "internal": f["internal"]}


def _past(asked: int, start: int, span: int, page: int) -> int:
    """Where a walk over regions goes on: past the region just read, and always forward by a page at
    least -- a region the OS reports with no size, or one that starts below where it was asked, is
    never read twice. (A region unmapped meanwhile needs nothing: the OS answers with the next one
    at or above the address, and with nothing at the end.)"""
    return max(start + span, asked + page)


def regions(max_regions: int) -> Optional[Dict[str, Dict[str, int]]]:
    """This process's memory by who asked for it (``malloc_large``, ``iosurface`` ...): bytes ``dirty``
    (written, in memory), ``swapped`` (written, compressed or paged out) and ``virtual``, with the
    ``count`` of regions. None when it cannot be read. One call a region into libproc: never a child
    process (``vmmap`` would stop this one while it read)."""
    found: Dict[str, Dict[str, int]] = {}
    raw, address, lib, page = ctypes.create_string_buffer(_REGIONINFO_SIZE), 0, _libc(), os.sysconf("SC_PAGE_SIZE")
    for walked in range(max_regions):
        if lib.proc_pidinfo(os.getpid(), _PIDREGIONINFO, address, raw, _REGIONINFO_SIZE) <= 0:
            return found if walked else None
        f = struct.unpack_from(_REGIONINFO_FORMAT, raw.raw)
        _tally(found, f, page)
        address = _past(address, f[-2], f[-1], page)
    return found


def _tally(found: Dict[str, Dict[str, int]], f: Sequence[int], page: int) -> None:
    """Add one region (the fields of its ``proc_regioninfo``) to its kind in *found*."""
    kind = found.setdefault(_REGION_TAGS.get(f[_REGION_TAG_AT], f"tag_{f[_REGION_TAG_AT]}"),
                            {"dirty": 0, "swapped": 0, "virtual": 0, "count": 0})
    kind["dirty"] += f[_REGION_DIRTIED_AT] * page
    kind["swapped"] += f[_REGION_SWAPPED_AT] * page
    kind["virtual"] += f[-1]
    kind["count"] += 1


def mapped_files(pid: int, max_regions: int) -> Optional[Set[str]]:
    """The files mapped into *pid* (libraries, model weights), read from its
    file-backed regions; None when it cannot be read. At most *max_regions*."""
    found: Set[str] = set()
    raw, address, lib, page = ctypes.create_string_buffer(_REGION_SIZE), 0, _libc(), os.sysconf("SC_PAGE_SIZE")
    for walked in range(max_regions):
        if lib.proc_pidinfo(pid, _PIDREGIONPATHINFO2, address, raw, _REGION_SIZE) <= 0:
            return found if walked else None
        start, span = struct.unpack_from("QQ", raw.raw, _REGION_SPAN_AT)
        path = raw.raw[_REGION_PATH_AT:].split(b"\0")[0]
        if path:
            found.add(path.decode(errors="replace"))
        address = _past(address, start, span, page)
    return found


class Watch:
    """Wakes for the kernel's exit (``NOTE_EXIT``) and for the control pipe,
    through one kqueue: no polling of either."""

    def __init__(self, kernel_pid: Optional[int], control_fd: Optional[int]) -> None:
        self._queue = select.kqueue()
        self._gone = False
        if control_fd is not None:
            self._queue.control([select.kevent(control_fd, select.KQ_FILTER_READ, select.KQ_EV_ADD)], 0, 0)
        if kernel_pid is not None:
            try:
                self._queue.control([select.kevent(kernel_pid, select.KQ_FILTER_PROC,
                                                   select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                                   select.KQ_NOTE_EXIT)], 0, 0)
            except ProcessLookupError:
                self._gone = True                   # already gone when we looked

    def wait(self, timeout_s: float) -> Set[str]:
        """What happened within *timeout_s*: ``exit``, ``readable``, or nothing."""
        if self._gone:
            self._gone = False
            return {"exit"}
        events = self._queue.control(None, 4, max(0.0, timeout_s))
        return {"exit" if event.filter == select.KQ_FILTER_PROC else "readable" for event in events}

    def close(self) -> None:
        self._queue.close()
