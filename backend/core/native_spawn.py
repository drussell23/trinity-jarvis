"""
native_spawn - a child made by the OS's own ``posix_spawn``, with the GIL released (PR 6c, L18/L19).

WHY
---
The spawn seam (``core.spawn_seam``) moved every child's creation off the
loop thread onto a worker, and measured each one. The live session of
2026-11-27 answered the question the seam was built to ask: 243 spawns kept
the loop waiting past its stall bound -- 241 of them ``screencapture``,
median 356 ms, p90 614 ms, worst 4.3 s -- all through the ``thread``
spawner (``Popen`` on a worker). The worker did not free the loop:
CPython's fork path holds the GIL while a large, mostly compressed process
is forked. The only reason a pure-Python ``os.posix_spawn`` could not have
made every one of those children was ``close_fds`` (the seam's
``posix_spawn_blockers``): only the native ``POSIX_SPAWN_CLOEXEC_DEFAULT``
keeps descriptors that native frameworks opened inheritable out of the child.

WHAT
----
:class:`NativeSpawner` makes the child with the C library's ``posix_spawn``
through ``ctypes`` -- which releases the GIL for the call -- and Darwin's
spawn never copies or walks the parent's address space:

* ``close_fds`` (Popen's default) -> ``POSIX_SPAWN_CLOEXEC_DEFAULT``: the
  child inherits its three standard streams and the ``pass_fds`` it was
  given (``addinherit_np``), nothing else;
* ``cwd`` -> ``posix_spawn_file_actions_addchdir``;
* ``start_new_session`` -> ``POSIX_SPAWN_SETSID``; ``process_group`` ->
  ``POSIX_SPAWN_SETPGROUP``; ``restore_signals`` -> ``POSIX_SPAWN_SETSIGDEF``
  over the signals CPython resets.

The child is a ``subprocess.Popen`` whose ``_execute_child`` is this: Popen's
own pipes, its file objects and its wait all stay CPython's -- only the
creation of the process changes. What it cannot express (``preexec_fn``,
``user``/``group``/``extra_groups``, a ``umask``, a pipe end that already
sits on a standard descriptor) it says (:meth:`NativeSpawner.blockers`), and
the seam makes that child with ``thread`` instead and records why.
The seam registers it (``spawn_seam``); the policy's ``spawn.prefer``
chooses it.

Darwin only: elsewhere the spawner is not registered and the seam's policy
falls back to ``thread`` (said once). The ``POSIX_SPAWN_*`` values are
Darwin's ABI (``<sys/spawn.h>``), not tunables.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import inspect
import logging
import os
import signal
import subprocess
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger("JARVIS.NativeSpawn")

NAME = "native_posix_spawn"

# <sys/spawn.h> (Darwin): the attribute flags this spawner uses.
_SETPGROUP = 0x0002
_SETSIGDEF = 0x0004
_SETSID = 0x0400
_CLOEXEC_DEFAULT = 0x4000

#: The signals CPython puts back to their defaults in a child when
#: ``restore_signals`` (``subprocess.Popen._posix_spawn`` uses the same set).
_RESTORED_SIGNALS = ("SIGPIPE", "SIGXFZ", "SIGXFSZ")

#: Popen keywords this spawner cannot express, by keyword: present and not
#: at Popen's default means the child is made by ``thread`` instead.
_CANNOT: Dict[str, Any] = {
    "preexec_fn": lambda v: v is not None,
    "user": lambda v: v is not None,
    "group": lambda v: v is not None,
    "extra_groups": lambda v: v is not None,
    "umask": lambda v: v is not None and v != -1,
    "startupinfo": lambda v: v is not None,
    "creationflags": lambda v: bool(v),
}

#: ``Popen._execute_child``'s parameters, read from this Python's own
#: subprocess (3.11 added ``process_group``): never retyped.
_CHILD_PARAMETERS: Tuple[str, ...] = tuple(
    p for p in inspect.signature(subprocess.Popen._execute_child).parameters if p != "self")


class _Libc:
    """The C library's spawn functions (Darwin), typed once."""

    def __init__(self) -> None:
        path = ctypes.util.find_library("c")
        if not path:
            raise OSError("no C library")
        # CDLL (not PyDLL): every call releases the GIL -- the point of this module.
        c = ctypes.CDLL(path)              # posix_spawn returns its error; errno is not read
        vp, ip, cp = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p
        arr = ctypes.POINTER(ctypes.c_char_p)
        self.spawn = c.posix_spawn
        self.spawn.argtypes = [ctypes.POINTER(ctypes.c_int), cp, ctypes.POINTER(vp), ctypes.POINTER(vp), arr, arr]
        self.spawn.restype = ip
        for name, args in (("posix_spawn_file_actions_init", [ctypes.POINTER(vp)]),
                           ("posix_spawn_file_actions_destroy", [ctypes.POINTER(vp)]),
                           ("posix_spawn_file_actions_adddup2", [ctypes.POINTER(vp), ip, ip]),
                           ("posix_spawn_file_actions_addinherit_np", [ctypes.POINTER(vp), ip]),
                           ("posix_spawn_file_actions_addchdir", [ctypes.POINTER(vp), cp]),
                           ("posix_spawnattr_init", [ctypes.POINTER(vp)]),
                           ("posix_spawnattr_destroy", [ctypes.POINTER(vp)]),
                           ("posix_spawnattr_setflags", [ctypes.POINTER(vp), ctypes.c_short]),
                           ("posix_spawnattr_setpgroup", [ctypes.POINTER(vp), ip]),
                           ("posix_spawnattr_setsigdefault", [ctypes.POINTER(vp), vp])):
            fn = getattr(c, name)
            fn.argtypes, fn.restype = args, ip
            setattr(self, name, fn)
        self.sigemptyset, self.sigaddset = c.sigemptyset, c.sigaddset
        self.sigemptyset.argtypes, self.sigemptyset.restype = [vp], ip
        self.sigaddset.argtypes, self.sigaddset.restype = [vp, ip], ip


_LIBC: Optional[_Libc] = None


def available() -> bool:
    """This host can make children natively (Darwin, with the C library's
    ``addinherit_np`` and ``addchdir``). NEVER raises."""
    global _LIBC
    if sys.platform != "darwin":
        return False
    if _LIBC is None:
        try:
            _LIBC = _Libc()
        except (OSError, AttributeError) as exc:
            logger.debug("[NativeSpawn] unavailable: %s", exc)
            return False
    return True


def _check(rc: int, what: str) -> None:
    if rc != 0:
        raise OSError(rc, f"{what}: {os.strerror(rc)}")


def _strings(values: Sequence[bytes]) -> "ctypes.Array[ctypes.c_char_p]":
    return (ctypes.c_char_p * (len(values) + 1))(*values, None)


def _resolve(executable: bytes, env: Optional[Mapping[Any, Any]]) -> List[bytes]:
    """Where *executable* may be, in the order Popen tries them: itself when
    it names a directory, else each entry of the child's ``PATH``."""
    if os.path.dirname(executable):
        return [executable]
    return [os.path.join(os.fsencode(d), executable) for d in os.get_exec_path(env)]


class NativePopen(subprocess.Popen):
    """A ``Popen`` whose child is made by :func:`posix_spawn` (module
    docstring); everything else is CPython's."""

    def _execute_child(self, *args: Any) -> None:  # type: ignore[override]
        a = dict(zip(_CHILD_PARAMETERS, args))
        argv = a["args"]
        if isinstance(argv, (str, bytes)):
            argv = [argv]
        elif isinstance(argv, os.PathLike):
            argv = [argv]
        else:
            argv = list(argv)
        if a["shell"]:
            unix_shell = "/system/bin/sh" if hasattr(sys, "getandroidapilevel") else "/bin/sh"
            argv = [unix_shell, "-c"] + argv
            if a["executable"]:
                argv[0] = a["executable"]
        executable = a["executable"] or argv[0]
        argv_b = [os.fsencode(x) for x in argv]
        env = a["env"]
        if env is not None:
            envp = [os.fsencode(k) + b"=" + os.fsencode(v) for k, v in env.items()]
        else:
            envp = [k + b"=" + v for k, v in os.environb.items()]
        libc = _LIBC
        assert libc is not None, "NativePopen used where native spawn is unavailable"
        p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite = (
            a["p2cread"], a["p2cwrite"], a["c2pread"], a["c2pwrite"], a["errread"], a["errwrite"])
        actions, attr = ctypes.c_void_p(), ctypes.c_void_p()
        sigset = ctypes.create_string_buffer(64)        # sigset_t: 4 bytes on Darwin, room to spare
        _check(libc.posix_spawn_file_actions_init(ctypes.byref(actions)), "file actions")
        try:
            _check(libc.posix_spawnattr_init(ctypes.byref(attr)), "attributes")
            try:
                for fd, target in ((p2cread, 0), (c2pwrite, 1), (errwrite, 2)):
                    if fd != -1 and fd != target:
                        _check(libc.posix_spawn_file_actions_adddup2(ctypes.byref(actions), fd, target), "dup2")
                flags = 0
                if a["close_fds"]:
                    flags |= _CLOEXEC_DEFAULT
                    for fd in (0, 1, 2, *sorted(a["pass_fds"] or ())):
                        _check(libc.posix_spawn_file_actions_addinherit_np(ctypes.byref(actions), int(fd)),
                               "inherit")
                if a["cwd"] is not None:
                    _check(libc.posix_spawn_file_actions_addchdir(ctypes.byref(actions), os.fsencode(a["cwd"])),
                           "chdir")
                if a["restore_signals"]:
                    libc.sigemptyset(sigset)
                    for name in _RESTORED_SIGNALS:
                        number = getattr(signal, name, None)
                        if number is not None:
                            libc.sigaddset(sigset, int(number))
                    _check(libc.posix_spawnattr_setsigdefault(ctypes.byref(attr), ctypes.cast(sigset, ctypes.c_void_p)),
                           "signal defaults")
                    flags |= _SETSIGDEF
                if a["start_new_session"]:
                    flags |= _SETSID
                group = a.get("process_group")
                if group is not None and group >= 0:
                    _check(libc.posix_spawnattr_setpgroup(ctypes.byref(attr), int(group)), "process group")
                    flags |= _SETPGROUP
                _check(libc.posix_spawnattr_setflags(ctypes.byref(attr), flags), "flags")
                self.pid = self._spawned(libc, os.fsencode(executable), _resolve(os.fsencode(executable), env),
                                         actions, attr, _strings(argv_b), _strings(envp), a["cwd"])
                self._child_created = True
            finally:
                libc.posix_spawnattr_destroy(ctypes.byref(attr))
        finally:
            libc.posix_spawn_file_actions_destroy(ctypes.byref(actions))
        self._close_pipe_fds(p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite)

    @staticmethod
    def _spawned(libc: _Libc, named: bytes, candidates: List[bytes], actions: Any, attr: Any, argv: Any,
                 envp: Any, cwd: Any) -> int:
        """Spawn the first candidate that exists, as Popen's exec walk does:
        a missing or non-directory entry moves on; any other error is the
        answer. Raised as Popen raises it: under the name the caller gave
        (*named*), or the working directory when that is what is missing."""
        pid = ctypes.c_int()
        code = errno.ENOENT
        for path in candidates:
            rc = libc.spawn(ctypes.byref(pid), path, ctypes.byref(actions), ctypes.byref(attr), argv, envp)
            if rc == 0:
                return pid.value
            code = rc
            if rc not in (errno.ENOENT, errno.ENOTDIR):
                break
        if code in (errno.ENOENT, errno.ENOTDIR) and cwd is not None and not os.path.isdir(cwd):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), os.fsdecode(cwd))
        # OSError(errno, ...) is the matching subclass (FileNotFoundError, PermissionError), as Popen raises.
        raise OSError(code, os.strerror(code), os.fsdecode(named))


class NativeSpawner:
    """The seam's ``native_posix_spawn`` spawner (module docstring)."""

    name = NAME

    def blockers(self, kwargs: Mapping[str, Any], *, stdin: Any = None, stdout: Any = None,
                 stderr: Any = None) -> Tuple[str, ...]:
        """Why this child cannot be made natively ("" none): the seam makes
        it with ``thread`` instead and says why."""
        reasons = [key for key, cannot in _CANNOT.items() if key in kwargs and cannot(kwargs[key])]
        for name, value, target in (("stdin", stdin, 0), ("stdout", stdout, 1), ("stderr", stderr, 2)):
            fd = value if isinstance(value, int) and value >= 0 else _fileno(value)
            # A descriptor that already sits on ANOTHER standard stream would be
            # overwritten by an earlier dup2 (Popen's fork path re-homes it first).
            if fd is not None and fd in (0, 1, 2) and fd != target:
                reasons.append(f"{name}_on_fd{fd}")
        return tuple(reasons)

    def spawn(self, args: Any, *, shell: bool, stdin: Any, stdout: Any, stderr: Any, bufsize: int,
              kwargs: Mapping[str, Any]) -> "subprocess.Popen[Any]":
        return NativePopen(args, shell=shell, stdin=stdin, stdout=stdout, stderr=stderr, bufsize=bufsize,
                           **dict(kwargs))


def _fileno(value: Any) -> Optional[int]:
    try:
        return int(value.fileno()) if value is not None and hasattr(value, "fileno") else None
    except (OSError, ValueError):
        return None


def spawner() -> Optional[NativeSpawner]:
    """The spawner, where this host can use it (None elsewhere: the seam
    keeps ``thread``). NEVER raises."""
    try:
        return NativeSpawner() if available() else None
    except Exception:  # noqa: BLE001
        logger.debug("[NativeSpawn] unavailable", exc_info=True)
        return None


__all__ = ["NAME", "NativePopen", "NativeSpawner", "available", "spawner"]
