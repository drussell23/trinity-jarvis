"""windows -- the observer's Windows backend.

Every reading is one documented Win32 call through ``ctypes`` (Toolhelp,
psapi, kernel32, PDH, the registry), never a child process: the same rule as
``darwin`` and ``linux``. Structure layouts and constants are Windows's ABI
(the SDK headers named at each), not settings.

The interface is ``darwin``'s (``platform_backend``). What Windows does not
keep is said as ``None``, never estimated:

* **footprint** is the process's private commit (``PrivateUsage``): the
  memory only it holds, in RAM or the page file -- macOS's
  ``phys_footprint`` counts the same pages. **lifetime_max** is its peak
  (``PeakPagefileUsage``).
* **pageins** and **wakeups** per process are ``None``: Windows counts a
  process's page faults soft and hard together, and its context switches
  only per thread in an undocumented table.
* the machine's **pageins** / **pageouts** are the Memory object's
  cumulative counters (PDH, raw); swap-ins and swap-outs are not kept apart
  from them, so they are ``None``.
* **pressure_level** and **thermal_state** are ``None``: no kernel level
  exists that matches macOS's.
* **mapped_files** are the process's loaded modules (DLLs and the exe).
* no ``gpu_memory``: no driver-neutral count exists.

The kernel-exit watch waits on the process handle; the control pipe cannot
be waited on (an anonymous pipe is not a waitable object), so one thread
reads it and signals an event the same wait includes (:class:`Watch`).
"""
from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes
from typing import Any, Dict, List, NamedTuple, Optional, Set

NAME = "windows"

# -- the ABI (winnt.h, tlhelp32.h, psapi.h, winbase.h, pdh.h) ----------------------------------------------
_PROCESS_QUERY_LIMITED_INFORMATION, _PROCESS_QUERY_INFORMATION, _PROCESS_VM_READ = 0x1000, 0x0400, 0x0010
_SYNCHRONIZE, _THREAD_QUERY_LIMITED_INFORMATION = 0x00100000, 0x0800
_TH32CS_SNAPPROCESS, _TH32CS_SNAPTHREAD = 0x2, 0x4
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_WAIT_OBJECT_0, _WAIT_TIMEOUT = 0x0, 0x102
_LIST_MODULES_ALL = 0x3
_PROCESS_COMMAND_LINE_INFORMATION, _PAGEFILE_INFORMATION_CLASS = 60, 18
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
_EPOCH_AS_FILETIME = 116444736000000000           # 1970-01-01 in 100 ns units since 1601-01-01
_BOOT_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management\PrefetchParameters"
_PAGES_INPUT, _PAGES_OUTPUT = r"\Memory\Pages Input/sec", r"\Memory\Pages Output/sec"
_MB = 1024 * 1024


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


class _THREADENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
                ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", wintypes.LONG),
                ("tpDeltaPri", wintypes.LONG), ("dwFlags", wintypes.DWORD)]


class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                *((name, ctypes.c_size_t) for name in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                    "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage",
                    "PeakPagefileUsage", "PrivateUsage"))]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                *((name, ctypes.c_uint64) for name in (
                    "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                    "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual"))]


class _PERFORMANCE_INFORMATION(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD),
                *((name, ctypes.c_size_t) for name in (
                    "CommitTotal", "CommitLimit", "CommitPeak", "PhysicalTotal", "PhysicalAvailable",
                    "SystemCache", "KernelTotal", "KernelPaged", "KernelNonpaged", "PageSize")),
                ("HandleCount", wintypes.DWORD), ("ProcessCount", wintypes.DWORD), ("ThreadCount", wintypes.DWORD)]


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]


class _SYSTEM_PAGEFILE_INFORMATION(ctypes.Structure):
    _fields_ = [("NextEntryOffset", wintypes.ULONG), ("TotalSize", wintypes.ULONG),
                ("TotalInUse", wintypes.ULONG), ("PeakUsage", wintypes.ULONG), ("PageFileName", _UNICODE_STRING)]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]


class _PDH_RAW_COUNTER(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("TimeStamp", wintypes.FILETIME), ("FirstValue", ctypes.c_int64),
                ("SecondValue", ctypes.c_int64), ("MultiCount", wintypes.DWORD)]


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
    pageins: Optional[int]          # None: Windows does not count a process's hard faults apart
    wakeups: Optional[int]          # None: no per-process context-switch count is documented
    read_bytes: int
    written_bytes: int


class Thread(NamedTuple):
    handle: int
    cpu_ns: int
    name: str


# -- pure conversions (tested on every OS) -------------------------------------------------------------------

def filetime_ns(value: int) -> int:
    """A FILETIME span (100 ns units) in nanoseconds."""
    return value * 100


def filetime_epoch_us(value: int) -> int:
    """A FILETIME instant (since 1601) in microseconds since 1970."""
    return (value - _EPOCH_AS_FILETIME) // 10


def _u64(time: Any) -> int:
    return (time.dwHighDateTime << 32) | time.dwLowDateTime


def system_ticks(idle: int, kernel: int, user: int) -> Dict[str, int]:
    """``GetSystemTimes``'s three counters as ticks per state: its kernel
    time includes the idle time, which is taken out."""
    return {"user": user, "system": kernel - idle, "idle": idle}


def pagefile_pages(buffer: bytes) -> Dict[str, int]:
    """Total and in-use pages over every page file, from a
    ``SYSTEM_PAGEFILE_INFORMATION`` chain."""
    total = used = at = 0
    while at + ctypes.sizeof(_SYSTEM_PAGEFILE_INFORMATION) <= len(buffer):
        entry = _SYSTEM_PAGEFILE_INFORMATION.from_buffer_copy(buffer, at)
        total, used = total + entry.TotalSize, used + entry.TotalInUse
        if not entry.NextEntryOffset:
            break
        at += entry.NextEntryOffset
    return {"total": total, "used": used}


def as_c_string(text: str) -> str:
    """*text* up to its first null, as every C program reads it. Some
    processes have one inside their command line, and ctypes refuses it."""
    return text.split("\0", 1)[0]


# -- the libraries, loaded on first use ----------------------------------------------------------------------

_dll: Dict[str, Any] = {}
#: Calls that return a handle or pointer: ctypes would otherwise take a C int and cut a 64-bit value.
_POINTER_RESULTS = {"kernel32": ("OpenProcess", "OpenThread", "CreateToolhelp32Snapshot", "CreateEventW", "LocalFree")}
#: Calls handed a pointer read as a plain number: without its type, ctypes refuses one past 32 bits.
_POINTER_ARGUMENTS = {"psapi": {"GetModuleFileNameExW": (wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR,
                                                         wintypes.DWORD)}}


def _lib(name: str) -> Any:
    if name not in _dll:
        dll = ctypes.WinDLL(name, use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]
        for function in _POINTER_RESULTS.get(name, ()):
            getattr(dll, function).restype = wintypes.HANDLE
        for function, types in _POINTER_ARGUMENTS.get(name, {}).items():
            getattr(dll, function).argtypes = types
        _dll[name] = dll
    return _dll[name]


def _open(pid: int, access: int) -> Optional[int]:
    handle = _lib("kernel32").OpenProcess(access, False, pid)
    return handle or None


def _close(handle: Optional[int]) -> None:
    if handle:
        _lib("kernel32").CloseHandle(handle)


# -- processes -------------------------------------------------------------------------------------------

_snapshot: Dict[int, _PROCESSENTRY32W] = {}


def _processes() -> Dict[int, _PROCESSENTRY32W]:
    """Every process now (one Toolhelp snapshot), kept for this sample's lookups."""
    k32 = _lib("kernel32")
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snap in (None, _INVALID_HANDLE):
        raise ctypes.WinError(ctypes.get_last_error())  # pyright: ignore[reportAttributeAccessIssue]
    found: Dict[int, _PROCESSENTRY32W] = {}
    try:
        entry = _PROCESSENTRY32W(dwSize=ctypes.sizeof(_PROCESSENTRY32W))
        more = k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            found[entry.th32ProcessID] = _PROCESSENTRY32W.from_buffer_copy(entry)
            more = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _close(snap)
    _snapshot.clear()
    _snapshot.update(found)
    return found


def _entry(pid: int) -> Optional[_PROCESSENTRY32W]:
    return _snapshot.get(pid) or _processes().get(pid)


def all_pids() -> List[int]:
    return sorted(_processes())


def child_pids(pid: int) -> List[int]:
    return sorted(other for other, entry in (_snapshot or _processes()).items() if entry.th32ParentProcessID == pid)


def _times(handle: int) -> Optional[List[int]]:
    """(creation, exit, kernel, user) of a process, as FILETIME integers."""
    times = [wintypes.FILETIME() for _ in range(4)]
    if not _lib("kernel32").GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
        return None
    return [_u64(t) for t in times]


def info(pid: int) -> Optional[Info]:
    entry, handle = _entry(pid), _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
    try:
        times = _times(handle) if handle else None
    finally:
        _close(handle)
    if entry is None or times is None:
        return None
    return Info(pid, entry.th32ParentProcessID, filetime_epoch_us(times[0]), entry.szExeFile)


def _command_line(handle: int) -> Optional[str]:
    """The process's command line (``ProcessCommandLineInformation``)."""
    query, size = _lib("ntdll").NtQueryInformationProcess, wintypes.ULONG(0)
    query(handle, _PROCESS_COMMAND_LINE_INFORMATION, None, 0, ctypes.byref(size))
    if not size.value:
        return None
    buffer = ctypes.create_string_buffer(size.value)
    if query(handle, _PROCESS_COMMAND_LINE_INFORMATION, buffer, size, ctypes.byref(size)) != 0:
        return None
    text = _UNICODE_STRING.from_buffer(buffer)
    return ctypes.wstring_at(text.Buffer, text.Length // 2) if text.Buffer else ""


def _split(line: str) -> List[str]:
    """*line* split as the C runtime splits it (``CommandLineToArgvW``)."""
    line = as_c_string(line)
    if not line:                            # an empty one would name this process's own program
        return []
    shell32, count = _lib("shell32"), ctypes.c_int(0)
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    words = shell32.CommandLineToArgvW(line, ctypes.byref(count))
    if not words:
        return []
    try:
        return [words[i] for i in range(count.value)]
    finally:
        _lib("kernel32").LocalFree(words)


def argv(pid: int) -> Optional[List[str]]:
    handle = _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
    if handle is None:
        return None
    try:
        line = _command_line(handle)
    finally:
        _close(handle)
    return _split(line) if line else None


def exe_path(pid: int) -> str:
    handle = _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
    if handle is None:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        ok = _lib("kernel32").QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        return buffer.value if ok else ""
    finally:
        _close(handle)


def _usage_of(handle: int) -> Optional[Usage]:
    memory, io = _PROCESS_MEMORY_COUNTERS_EX(), _IO_COUNTERS()
    memory.cb = ctypes.sizeof(memory)
    if not _lib("psapi").GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
        return None
    times = _times(handle)
    if times is None or not _lib("kernel32").GetProcessIoCounters(handle, ctypes.byref(io)):
        return None
    return Usage(footprint=memory.PrivateUsage, resident=memory.WorkingSetSize,
                 lifetime_max=memory.PeakPagefileUsage, cpu_ns=float(filetime_ns(times[2] + times[3])),
                 pageins=None, wakeups=None, read_bytes=io.ReadTransferCount, written_bytes=io.WriteTransferCount)


def usage(pid: int) -> Optional[Usage]:
    handle = _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_VM_READ)
    if handle is None:
        return None
    try:
        return _usage_of(handle)
    finally:
        _close(handle)


def _thread_name(handle: int) -> str:
    describe = getattr(_lib("kernel32"), "GetThreadDescription", None)   # Windows 10 1607 and later
    text = wintypes.LPWSTR()
    if describe is None or describe(handle, ctypes.byref(text)) < 0:
        return ""
    try:
        return text.value or ""
    finally:
        _lib("kernel32").LocalFree(text)


def _thread(tid: int) -> Optional[Thread]:
    k32 = _lib("kernel32")
    handle = k32.OpenThread(_THREAD_QUERY_LIMITED_INFORMATION, False, tid)
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not k32.GetThreadTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        return Thread(tid, filetime_ns(_u64(times[2]) + _u64(times[3])), _thread_name(handle))
    finally:
        _close(handle)


def _thread_ids(pid: int) -> List[int]:
    k32 = _lib("kernel32")
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
    if snap in (None, _INVALID_HANDLE):
        return []
    tids: List[int] = []
    try:
        entry = _THREADENTRY32(dwSize=ctypes.sizeof(_THREADENTRY32))
        more = k32.Thread32First(snap, ctypes.byref(entry))
        while more:
            if entry.th32OwnerProcessID == pid:
                tids.append(entry.th32ThreadID)
            more = k32.Thread32Next(snap, ctypes.byref(entry))
    finally:
        _close(snap)
    return sorted(tids)


def threads(pid: int) -> Optional[List[Thread]]:
    if _entry(pid) is None:
        return None
    return [found for tid in _thread_ids(pid) if (found := _thread(tid)) is not None]


def mapped_files(pid: int, max_regions: int) -> Optional[Set[str]]:
    """The modules loaded into *pid* (DLLs and its exe); at most *max_regions*."""
    handle = _open(pid, _PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ)
    if handle is None:
        return None
    try:
        modules, needed = (wintypes.HMODULE * max(1, max_regions))(), wintypes.DWORD(0)
        psapi = _lib("psapi")
        if not psapi.EnumProcessModulesEx(handle, modules, ctypes.sizeof(modules), ctypes.byref(needed),
                                          _LIST_MODULES_ALL):
            return None
        found: Set[str] = set()
        name = ctypes.create_unicode_buffer(32768)
        for module in modules[:min(max_regions, needed.value // ctypes.sizeof(wintypes.HMODULE))]:
            if psapi.GetModuleFileNameExW(handle, module, name, len(name)):
                found.add(name.value)
        return found
    finally:
        _close(handle)


# -- the machine ----------------------------------------------------------------------------------------------

def _pagefile() -> Dict[str, int]:
    size = wintypes.ULONG(0)
    query = _lib("ntdll").NtQuerySystemInformation
    buffer = ctypes.create_string_buffer(ctypes.sizeof(_SYSTEM_PAGEFILE_INFORMATION))
    while (status := query(_PAGEFILE_INFORMATION_CLASS, buffer, len(buffer), ctypes.byref(size))
           & 0xFFFFFFFF) == _STATUS_INFO_LENGTH_MISMATCH:
        buffer = ctypes.create_string_buffer(max(size.value, 2 * len(buffer)))
    return pagefile_pages(buffer.raw) if status == 0 else {"total": 0, "used": 0}


_pdh: Dict[str, Any] = {}


def _paging_counters() -> Dict[str, Optional[int]]:
    """The Memory object's cumulative page-in / page-out counts (PDH raw values)."""
    pdh = _lib("pdh")
    if not _pdh:
        query = wintypes.HANDLE()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
            return {"pageins": None, "pageouts": None}
        _pdh["query"] = query
        for key, path in (("pageins", _PAGES_INPUT), ("pageouts", _PAGES_OUTPUT)):
            counter = wintypes.HANDLE()
            if pdh.PdhAddEnglishCounterW(query, path, 0, ctypes.byref(counter)) == 0:
                _pdh[key] = counter
    pdh.PdhCollectQueryData(_pdh["query"])
    found: Dict[str, Optional[int]] = {}
    for key in ("pageins", "pageouts"):
        raw = _PDH_RAW_COUNTER()
        ok = key in _pdh and pdh.PdhGetRawCounterValue(_pdh[key], None, ctypes.byref(raw)) == 0
        found[key] = raw.FirstValue if ok and raw.CStatus == 0 else None
    return found


def memory() -> Dict[str, Any]:
    status, perf = _MEMORYSTATUSEX(), _PERFORMANCE_INFORMATION()
    status.dwLength, perf.cb = ctypes.sizeof(status), ctypes.sizeof(perf)
    if not _lib("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
        raise ctypes.WinError(ctypes.get_last_error())  # pyright: ignore[reportAttributeAccessIssue]
    if not _lib("psapi").GetPerformanceInfo(ctypes.byref(perf), perf.cb):
        raise ctypes.WinError(ctypes.get_last_error())  # pyright: ignore[reportAttributeAccessIssue]
    page, swap = perf.PageSize, _pagefile()
    return {"available_mb": round(status.ullAvailPhys / _MB, 1), "total_mb": round(status.ullTotalPhys / _MB, 1),
            "cached_mb": round(perf.SystemCache * page / _MB, 1),
            "commit_mb": round(perf.CommitTotal * page / _MB, 1),
            "commit_limit_mb": round(perf.CommitLimit * page / _MB, 1),
            "swap_total_mb": round(swap["total"] * page / _MB, 1), "swap_used_mb": round(swap["used"] * page / _MB, 1),
            "compressor_mb": None,                         # no documented call tells it
            "pressure_level": None, "free_pct": 100 - status.dwMemoryLoad,
            "counters": {**_paging_counters(), "swapins": None, "swapouts": None}}


def cpu_ticks() -> Dict[str, int]:
    idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
    if not _lib("kernel32").GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        raise ctypes.WinError(ctypes.get_last_error())  # pyright: ignore[reportAttributeAccessIssue]
    return system_ticks(_u64(idle), _u64(kernel), _u64(user))


def power() -> Dict[str, Any]:
    """Whether battery saver is on (``SystemStatusFlag``); no thermal state matches macOS's."""
    status = _SYSTEM_POWER_STATUS()
    if not _lib("kernel32").GetSystemPowerStatus(ctypes.byref(status)):
        return {"low_power": None, "thermal_state": None}
    return {"low_power": status.SystemStatusFlag == 1, "thermal_state": None}


def boot_session() -> str:
    """This boot's number (``BootId``, one higher at every boot), as text: the
    verdict's writer and its readers ask the same question."""
    import winreg  # pyright: ignore -- Windows only
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _BOOT_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, "BootId")
    except OSError:
        return ""
    return f"windows-boot-{int(value)}"


# -- waiting ----------------------------------------------------------------------------------------------------

class Watch:
    """Wakes for the kernel's exit and for the control pipe through one
    ``WaitForMultipleObjects``. The pipe is read by one thread (nothing on
    Windows can wait on an anonymous pipe), which keeps what it read for
    :meth:`read` and signals an event; the end of the pipe is an empty read."""

    def __init__(self, kernel_pid: Optional[int], control_fd: Optional[int]) -> None:
        k32 = _lib("kernel32")
        self._process = _open(kernel_pid, _SYNCHRONIZE) if kernel_pid is not None else None
        self._gone = kernel_pid is not None and self._process is None
        self._event = k32.CreateEventW(None, True, False, None) if control_fd is not None else None
        self._lock, self._held, self._ended = threading.Lock(), bytearray(), False
        if control_fd is not None:
            threading.Thread(target=self._pump, args=(control_fd,), name="sovereign-control", daemon=True).start()

    def _pump(self, fd: int) -> None:
        while True:
            try:
                data = os.read(fd, 4096)
            except OSError:
                data = b""
            with self._lock:
                self._held += data
                self._ended = self._ended or not data
                _lib("kernel32").SetEvent(self._event)
            if not data:
                return

    def read(self, _size: int) -> bytes:
        """What the pipe has said since the last read; b"" once it has ended,
        after which the pipe is no longer waited on."""
        with self._lock:
            data, ended = bytes(self._held), self._ended
            self._held.clear()
            if not ended:
                _lib("kernel32").ResetEvent(self._event)
            elif not data:
                _close(self._event)
                self._event = None
        return data

    def wait(self, timeout_s: float) -> Set[str]:
        if self._gone:
            self._gone = False
            return {"exit"}
        handles = [h for h in (self._process, self._event) if h]
        if not handles:
            threading.Event().wait(max(0.0, timeout_s))
            return set()
        array = (wintypes.HANDLE * len(handles))(*handles)
        got = _lib("kernel32").WaitForMultipleObjects(len(handles), array, False, int(max(0.0, timeout_s) * 1000))
        if got == _WAIT_TIMEOUT or not _WAIT_OBJECT_0 <= got < _WAIT_OBJECT_0 + len(handles):
            return set()
        return {"exit" if handles[got - _WAIT_OBJECT_0] == self._process else "readable"}

    def close(self) -> None:
        _close(self._process)
        _close(self._event)
        self._process = self._event = None
