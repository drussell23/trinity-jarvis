"""
host_platform - how prompts and user-facing text name the machine JARVIS runs on
(and the day it runs on).

Model prompts said "a macOS desktop assistant" / "native macOS application"
on every host, so a model on Windows resolved Spotify to a ``.app`` bundle
and was told to emit ``open -a``. Prompts ask here instead.
"""
from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def os_display_name(platform: str = "") -> str:
    """The running OS (or *platform*, a ``sys.platform`` value) as a person
    would name it."""
    return {"darwin": "macOS", "win32": "Windows"}.get(platform or sys.platform, "Linux")


def native_app_noun() -> str:
    """What an installed desktop application is called on this OS."""
    return {"darwin": "macOS application (.app)", "win32": "Windows application"}.get(
        sys.platform, "Linux desktop application")


def today_display() -> str:
    """Today's date as prompts state it: a model knows nothing newer than its
    training, so "this year" / "latest" mean nothing to it without this."""
    from datetime import datetime

    return datetime.now().strftime("%A, %B %d, %Y")


def now_display() -> str:
    """The date, local time and time zone as prompts state them, read from this
    host's clock at each call: a model asked "what time is it" or "how long
    until midnight" has no clock of its own, so without this it can only
    decline (2026-11-08: "I don't have access to your clock")."""
    from datetime import datetime

    now = datetime.now().astimezone()
    offset = now.strftime("%z")
    zone = now.tzname() or ""
    return (f"{today_display()}, {now.strftime('%I:%M %p').lstrip('0')} {zone} "
            f"(UTC{offset[:3]}:{offset[3:]})").replace("  ", " ")


def account_full_name() -> str:
    """The signed-in account's full (display) name as the OS records it, or "".

    Never the login name: an account called "Jarvis" or "admin" names an
    account, not a person, and greeting with it addressed the operator as
    "Jarvis". macOS: Directory Services RealName. Windows: the account's Full
    Name (GetUserNameExW display name, else NetUserGetInfo). Elsewhere: GECOS.
    Read once per process: it is a directory lookup, and it does not change
    while JARVIS runs.
    """
    global _account_full_name
    if _account_full_name is None:
        _account_full_name = _read_account_full_name()
    return _account_full_name


_account_full_name = None


def _read_account_full_name() -> str:
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            size = wintypes.ULONG(256)
            buf = ctypes.create_unicode_buffer(size.value)
            name_display = 3  # EXTENDED_NAME_FORMAT.NameDisplay
            if ctypes.windll.secur32.GetUserNameExW(name_display, buf, ctypes.byref(size)):
                if buf.value.strip():
                    return buf.value.strip()
            # Local accounts: the Full Name field of the user record.
            class _UserInfo10(ctypes.Structure):  # USER_INFO_10
                _fields_ = [("name", wintypes.LPWSTR), ("comment", wintypes.LPWSTR),
                            ("usr_comment", wintypes.LPWSTR), ("full_name", wintypes.LPWSTR)]

            login = os.environ.get("USERNAME", "")
            info = ctypes.POINTER(_UserInfo10)()
            if login and ctypes.windll.netapi32.NetUserGetInfo(None, login, 10, ctypes.byref(info)) == 0:
                try:
                    return (info.contents.full_name or "").strip()
                finally:
                    ctypes.windll.netapi32.NetApiBufferFree(info)
            return ""
        if sys.platform == "darwin":
            import subprocess

            login = os.environ.get("USER") or os.getlogin()
            out = subprocess.run(["dscl", ".", "-read", f"/Users/{login}", "RealName"],
                                 capture_output=True, text=True, timeout=5)
            lines = [line.strip() for line in out.stdout.splitlines()]
            if out.returncode == 0:
                value = lines[0].partition(":")[2].strip() or (lines[1] if len(lines) > 1 else "")
                return value.strip()
            return ""
        import pwd

        return pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
    except Exception:  # noqa: BLE001 -- no directory service answer means no name
        return ""


def remote_session() -> bool:
    """True when this desktop is being driven remotely (RDP, VNC).

    Then the microphone, speakers and screen belong to the CLIENT machine: a
    browser here sees a microphone only if the client redirects one, and "no
    microphone" means the client's redirection is off, not a missing device.

    One authority, ``operator_session``: on Windows it is asked directly
    (cheap and live); elsewhere -- a WSL guest, a Mac under VNC -- the answer
    needs a subprocess, so this reads the host topology's last reading and
    is False until one exists. NEVER raises.
    """
    try:
        from backend.core import operator_session

        if sys.platform == "win32":
            return operator_session.probe_windows_native().kind == operator_session.REMOTE_HOST
        from backend.core.host_topology import get_host_topology

        reading = get_host_topology().cached
        return reading is not None and reading.operator.kind == operator_session.REMOTE_HOST
    except Exception:  # noqa: BLE001
        return False


@dataclass(frozen=True)
class OsDirs:
    """This OS's own conventions for an application's folders -- the ONE
    place they are written down (``backend.core.state_dirs`` builds JARVIS's
    layout on it; :func:`log_dir` is its ``logs``). Nothing is created here."""
    config: Path
    data: Path
    cache: Path
    models: Path
    logs: Path
    runtime: Path


def _env_dir(name: str) -> Optional[Path]:
    """An OS base-directory variable, only when it is an absolute path (the
    XDG specification: a relative value is invalid and ignored)."""
    raw = (os.environ.get(name) or "").strip()
    if raw and os.path.isabs(os.path.expanduser(raw)):
        return Path(os.path.expanduser(raw))
    return None


def _per_user_temp() -> Path:
    """A temporary folder of this user's own (``/tmp`` may be shared)."""
    who = os.getuid() if hasattr(os, "getuid") else (os.environ.get("USERNAME") or "user")
    return Path(tempfile.gettempdir()) / f"jarvis-{who}"


def os_dirs(platform: Optional[str] = None) -> OsDirs:
    r"""The conventional folders for JARVIS on this OS (or *platform*):

    - macOS: ``~/Library/Application Support/JARVIS/{config,data,models}``,
      ``~/Library/Caches/JARVIS``, ``~/Library/Logs/JARVIS``, and a per-user
      folder under ``$TMPDIR``.
    - Windows: ``%APPDATA%\JARVIS`` (config, which roams);
      ``%LOCALAPPDATA%\JARVIS\{data,models,cache,logs,run}`` (never roams:
      models and voice data are large and this machine's own).
    - Linux and the rest: ``$XDG_CONFIG_HOME``, ``$XDG_DATA_HOME``,
      ``$XDG_CACHE_HOME``, ``$XDG_STATE_HOME`` (logs), ``$XDG_RUNTIME_DIR``,
      each ``/jarvis``, with the specification's defaults.
    """
    platform = platform or sys.platform
    home = Path.home()
    if platform == "darwin":
        support = home / "Library" / "Application Support" / "JARVIS"
        return OsDirs(config=support / "config", data=support / "data", models=support / "models",
                      cache=home / "Library" / "Caches" / "JARVIS", logs=home / "Library" / "Logs" / "JARVIS",
                      runtime=_per_user_temp())
    if platform == "win32":
        roaming = _env_dir("APPDATA") or home / "AppData" / "Roaming"
        local = (_env_dir("LOCALAPPDATA") or home / "AppData" / "Local") / "JARVIS"
        return OsDirs(config=roaming / "JARVIS", data=local / "data", models=local / "models",
                      cache=local / "cache", logs=local / "logs", runtime=local / "run")
    data = (_env_dir("XDG_DATA_HOME") or home / ".local" / "share") / "jarvis"
    runtime_base = _env_dir("XDG_RUNTIME_DIR")
    return OsDirs(config=(_env_dir("XDG_CONFIG_HOME") or home / ".config") / "jarvis",
                  data=data, models=data / "models",
                  cache=(_env_dir("XDG_CACHE_HOME") or home / ".cache") / "jarvis",
                  logs=(_env_dir("XDG_STATE_HOME") or home / ".local" / "state") / "jarvis" / "logs",
                  runtime=runtime_base / "jarvis" if runtime_base else _per_user_temp())


def log_dir() -> Path:
    r"""Where JARVIS's logs live on this OS -- where an operator looks for them.

    ``JARVIS_LOG_DIR`` overrides. Otherwise this OS's convention
    (:func:`os_dirs`): ``~/Library/Logs/JARVIS`` (macOS),
    ``%LOCALAPPDATA%\JARVIS\logs`` (Windows, where scripts/windows/jarvis.ps1
    writes), and ``$XDG_STATE_HOME/jarvis/logs`` (Linux). Not created here.
    """
    explicit = os.environ.get("JARVIS_LOG_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return os_dirs().logs


def user_folders() -> list:
    """The user's own folders on this machine, as existing absolute paths.

    What "my documents", "the desktop" or "downloads" mean here is a fact of
    this machine -- Documents is often redirected to OneDrive on Windows --
    so it is read from the OS, never assumed: on Windows the shell's
    registered user folders (where redirections are recorded), and on every
    OS the visible folders directly in the home directory (XDG's and macOS's
    standard folders live there). A model told these paths names the right
    one by its leaf; nothing maps "documents" to a path in code.
    """
    found: list = []
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                                r"\User Shell Folders") as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    _name, value, _kind = winreg.EnumValue(key, i)
                    if isinstance(value, str) and value.strip():
                        found.append(Path(os.path.expandvars(value)))
        except OSError:
            pass
    home = Path.home()
    try:
        found.extend(p for p in home.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        pass
    seen: set = set()
    folders: list = []
    home = home.resolve()
    for path in found:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        key = str(resolved).casefold()
        # Only the user's own: inside the home folder (where redirections
        # such as OneDrive also land), existing, and visible to the user --
        # the registry also lists AppData's caches, cookies and history.
        if key in seen or not resolved.is_dir() or home not in resolved.parents \
                or not _visible_below(resolved, home):
            continue
        seen.add(key)
        folders.append(resolved)
    return folders


def _visible_below(path: Path, home: Path) -> bool:
    """No folder from *home* down to *path* is hidden from the user: a dot
    name, or (Windows) the hidden or system attribute."""
    for part in (path, *path.parents):
        if part == home:
            return True
        if part.name.startswith("."):
            return False
        attributes = getattr(part.stat(), "st_file_attributes", 0)
        if attributes & 0x6:   # FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM
            return False
    return True


__all__ = ["account_full_name", "log_dir", "native_app_noun", "os_display_name", "remote_session",
           "today_display", "user_folders"]
