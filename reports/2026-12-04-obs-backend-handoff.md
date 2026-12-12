# Memory observer: Linux and Windows backends (handoff, 2026-12-04)

Where: `backend/core/sovereign_observer/` (branch `feat/sovereign-observer`, once merged: main).
The macOS backend is `darwin.py`; copy its shape. Register a new one in `platform_backend.BACKENDS`
(`"linux": "linux_proc"`, `"win32": "windows"`). Until one exists the kernel prints
"no memory observer backend for <os> yet" and boots normally.

Rules the backend must keep (tests enforce them on macOS; add the same for yours):
- Standard library only (the observer runs as `python -I -S`; no psutil, no pywin32). ctypes is fine.
- Never start a process: no `ps`, `tasklist`, `wmic`, PowerShell. The zero-fork audit-hook test
  (`test_zero_forks_and_report.py`) must pass on your OS.
- Every function returns None (or raises, for `memory`/`power`) when it cannot read; never hangs.

The interface (module-level, see `darwin.py` for exact types):
| name | macOS | Linux | Windows |
|---|---|---|---|
| `NAME` | "darwin" | "linux" | "windows" |
| `all_pids()` (developer `scan` only) | proc_listallpids | `os.listdir("/proc")` digits | `EnumProcesses` (psapi) |
| `child_pids(pid)` (consumer `tree`) | proc_listchildpids | `/proc/<pid>/task/*/children` | `CreateToolhelp32Snapshot` filtered by `th32ParentProcessID` (the snapshot names every process: keep only children, read nothing else) |
| `info(pid)` -> Info(pid, ppid, started_us, comm) | proc_pidinfo BSDINFO | `/proc/<pid>/stat` fields 4, 22 (+ btime from `/proc/stat`), `comm` | `CreateToolhelp32Snapshot` ppid + `GetProcessTimes` creation |
| `argv(pid)` | KERN_PROCARGS2 | `/proc/<pid>/cmdline` split on NUL | PEB read is fragile: use `QueryFullProcessImageNameW` and return `[path]` |
| `exe_path(pid)` | proc_pidpath | `os.readlink("/proc/<pid>/exe")` | `QueryFullProcessImageNameW` |
| `usage(pid)` -> Usage(footprint, resident, lifetime_max, cpu_ns, pageins, wakeups, read_bytes, written_bytes) | proc_pid_rusage V4 | footprint = `Pss_Anon + Pss_File`... simplest honest: `/proc/<pid>/smaps_rollup` Pss; resident VmRSS, lifetime VmHWM (`status`); cpu utime+stime (`stat`, clock ticks); majflt as pageins; `io` read/write_bytes; wakeups: voluntary_ctxt_switches | `GetProcessMemoryInfo` PrivateUsage (footprint), WorkingSetSize, PeakWorkingSetSize; `GetProcessTimes`; PageFaultCount; `GetProcessIoCounters` |
| `memory()` | host_statistics64 + sysctl | `/proc/meminfo`, `/proc/vmstat` (pgmajfault, pswpin/out), `/proc/pressure/memory` (PSI some avg10 -> level) | `GlobalMemoryStatusEx`, `GetPerformanceInfo` |
| `power()` | NSProcessInfo | `/sys/class/power_supply`, `/sys/class/thermal` | `GetSystemPowerStatus` (saver flag) |
| `mapped_files(pid, max)` | region paths | `/proc/<pid>/maps` path column | `EnumProcessModulesEx` + `GetModuleFileNameExW` |
| `Watch(kernel_pid, control_fd)` | kqueue NOTE_EXIT + pipe | `os.pidfd_open` + `select.poll` on pidfd and the pipe | `OpenProcess(SYNCHRONIZE)` + `WaitForMultipleObjects`; the control pipe needs `msvcrt.get_osfhandle` and a pipe handle the wait can use (or a thread reading it into an event) |

`memory()` keys the readings use: `pressure_level` (1 normal, 2 warn, 4 critical: map PSI / available %),
`free_pct`, the `*_mb` sizes you have, `swap_total_mb`, `swap_used_mb`, and
`counters` = {pageins, pageouts, swapins, swapouts} (cumulative).

Also POSIX-only today, needed on Windows: `lock.py` (fcntl flock -> `msvcrt.locking`),
`capture.create_private` (`os.fchmod` -> skip; ACLs default to the user profile),
the launcher's `pass_fds` + `select` on the READY pipe (Windows: `subprocess.STARTUPINFO` handle
list + a thread with a deadline). Each needs its own test run on that OS.

Privacy rule for `child_pids` (the consumer profile, `discovery: tree`): the
observer must never name, describe or read a process outside the kernel's
tree. On Windows the snapshot lists every process; take only the parent ids,
never open or read another process. `test_the_consumer_profile_asks_the_os_about_jarvis_processes_only`
(tests/core/sovereign_observer/test_darwin_backend.py) shows the shape of the
test each OS needs.

Every row the observer writes carries `mono_ns` (`time.monotonic_ns()`): one
system-wide clock on macOS, Linux (CLOCK_MONOTONIC) and Windows
(QueryPerformanceCounter), so kernel event markers written with it line up
with samples exactly. Keep that true in your backend: never stamp rows with
a per-process clock.

Policy (`memory_sovereign.observer` in brain_selection_policy.yaml):
`backend`, `fallback_backend`, `profile`, `profiles.<name>.{discovery, readings}`.
Nothing in the policy names an OS; your backend is chosen by `sys.platform`
(`platform_backend.BACKENDS`).
