"""What a test session derives from files it does not change, kept between sessions.

Every pytest process used to re-derive two things from the same unchanged
files before it ran one test: the state variables read from 1,700 source files
(``tests/conftest.py``) and the paid providers' hosts read by importing their
clients (``tests/network_guard.py``). Together that was more than half of a
session's startup.

A derived value is kept under a key made from what it was derived from (a
file's size and modification time, a package's version, a setting). A reader
that presents another key gets nothing and derives again, so a value is never
served for inputs it was not derived from.

The folder is this user's alone (0700, owned by this user, not a link), inside
the system's temporary folder: outside any checkout and outside ``~/.jarvis``.
A folder that is not this user's alone is not used. Each file is written
whole and moved into place, so a reader never sees half of one.

Nothing here is trusted beyond its key: a file that is missing, unreadable or
not of the expected shape is the same as no file.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, List, Optional

#: Names another folder (a test's own); ``off`` keeps nothing.
ENV = "JARVIS_TEST_DERIVED_CACHE_DIR"
OFF = "off"


def _default() -> Path:
    user = str(os.getuid()) if hasattr(os, "getuid") else "user"
    return Path(tempfile.gettempdir()) / f"jarvis-test-derived-{user}"


def _mine(path: Path) -> bool:
    """Whether *path* is a real folder only this user can change."""
    found = path.lstat()
    if not stat.S_ISDIR(found.st_mode):
        return False
    if not hasattr(os, "getuid"):
        return True                      # a per-user temporary folder (Windows)
    return found.st_uid == os.getuid() and not found.st_mode & 0o022


def folder() -> Optional[Path]:
    """Where derived values are kept, or ``None`` when there is nowhere safe."""
    named = (os.environ.get(ENV, "") or "").strip()
    if named.lower() == OFF:
        return None
    path = Path(named) if named else _default()
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path if _mine(path) else None
    except OSError:
        return None


def digest(*parts: Any) -> str:
    """A short name for *parts* (a checkout's root, say), safe in a file name."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def stamp(path: Path) -> List[int]:
    """A file's size and modification time: what says it has not changed."""
    found = path.stat()
    return [found.st_size, found.st_mtime_ns]


def content(path: Path) -> str:
    """A file's own digest: for the code that derives, where a wrong answer costs most."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(name: str, key: Any) -> Any:
    """The value kept as *name* under exactly *key*, else ``None``."""
    base = folder()
    if base is None:
        return None
    try:
        kept = json.loads((base / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(kept, dict) or kept.get("key") != json.loads(json.dumps(key)):
        return None
    return kept.get("value")


def store(name: str, key: Any, value: Any) -> bool:
    """Keep *value* as *name* under *key*. Never raises: a value not kept is derived again."""
    base = folder()
    if base is None:
        return False
    try:
        handle, temp = tempfile.mkstemp(dir=str(base), prefix=f".{name}-")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump({"key": key, "value": value}, out)
            os.replace(temp, base / f"{name}.json")
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
        return True
    except (OSError, TypeError, ValueError):
        return False
