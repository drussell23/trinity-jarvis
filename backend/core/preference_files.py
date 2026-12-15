"""preference_files - the user-preference store's files: where they are and how they are read.

O+V's ``UserPreferenceStore`` keeps each memory as one markdown file with a
small frontmatter block (``---`` delimited ``key: value`` lines, scalars and
inline lists) in the developer workspace's ``user_preferences`` folder. The
desktop engine needs ONE thing from those files -- the apps the user
declared off limits (``forbidden_app`` memories) -- and a consumer build
carries no O+V (docs/architecture/desktop_distribution.md D2;
reports/ferrari-pr2-audit-2026-11-25.md §4). So the format lives here, and
O+V's store reads and names its folder through it: one parser, one folder.

The engine reads the files themselves, not the store: the store exists only
where O+V's harness built one, and the assistant's own process never does --
so until now the engine's protected-app check never saw the user's entries.

Stdlib only; nothing here imports O+V.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import logging
import os
import re
import threading
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: The store's folder inside the developer workspace (``state_dirs.workspace_dir``).
FOLDER = "user_preferences"
#: The human-readable index the store writes beside the memories (not a memory).
INDEX = "MEMORY.md"
#: A memory file's suffix.
SUFFIX = ".md"
#: The memory type whose ``apps`` the desktop engine must never read or keep.
FORBIDDEN_APP = "forbidden_app"

#: A memory file: a frontmatter block, then its body.
FRONTMATTER = re.compile(r"^---\s*\n(?P<body>.*?)\n---\s*\n?(?P<content>.*)$", re.DOTALL)


def folder(root: Optional[os.PathLike] = None) -> Path:
    """The store's folder for the checkout at *root* (default: the working
    folder): ``user_preferences`` in the developer workspace, which
    ``JARVIS_OV_STATE_DIR`` may place elsewhere. Nothing is made."""

    return state_dirs.workspace_dir(root) / FOLDER


def parse_frontmatter_body(body: str) -> Dict[str, str]:
    """Extract ``key: value`` pairs from a YAML-ish frontmatter block.

    Intentionally simple — we only support scalars and the inline-list
    form ``[a, b, c]``. No multiline, no anchors, no nested maps.
    """
    out: Dict[str, str] = {}
    for raw_line in body.splitlines():
        line = raw_line.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if value.startswith("\"") and value.endswith("\"") and len(value) >= 2:
            value = value[1:-1].replace("\\\"", "\"").replace("\\\\", "\\")
        out[key] = value
    return out


def parse_list_value(raw: str) -> List[str]:
    """Parse an inline list like ``[a, b, "c d"]``."""
    if not raw:
        return []
    stripped = raw.strip()
    if not (stripped.startswith("[") and stripped.endswith("]")):
        # Allow a bare comma-separated fallback for hand-edited files.
        return [s.strip() for s in stripped.split(",") if s.strip()]
    inner = stripped[1:-1]
    if not inner.strip():
        return []
    out: List[str] = []
    buf: List[str] = []
    in_quote = False
    for ch in inner:
        if ch == "\"":
            in_quote = not in_quote
            continue
        if ch == "," and not in_quote:
            piece = "".join(buf).strip()
            if piece:
                out.append(piece)
            buf = []
            continue
        buf.append(ch)
    piece = "".join(buf).strip()
    if piece:
        out.append(piece)
    return out


def header_of(raw: str) -> Optional[Dict[str, str]]:
    """A memory file's frontmatter, or None when *raw* has none."""
    match = FRONTMATTER.match(raw)
    return parse_frontmatter_body(match.group("body")) if match else None


def memory_files(where: Path) -> List[Path]:
    """The memory files in folder *where*, in name order (the index left out);
    none when the folder is not there."""
    try:
        entries = sorted(where.iterdir())
    except OSError:
        return []
    return [p for p in entries if p.suffix == SUFFIX and p.name != INDEX and p.is_file()]


_CACHE: Dict[str, Tuple[Tuple, FrozenSet[str]]] = {}
_CACHE_LOCK = threading.Lock()


def _stamp(files: List[Path]) -> Tuple:
    out = []
    for path in files:
        try:
            seen = path.stat()
        except OSError:
            continue
        out.append((path.name, seen.st_mtime_ns, seen.st_size))
    return tuple(out)


def forbidden_apps(root: Optional[os.PathLike] = None) -> FrozenSet[str]:
    """Every app (a bundle id, lowercased) a ``forbidden_app`` memory in the
    store's folder names. Read again only when a file changed (names, times,
    sizes), so a caller on a hot path pays a directory listing. An unreadable
    or malformed file is skipped and logged: one bad memory never hides the
    others. NEVER raises."""
    where = folder(root)
    files = memory_files(where)
    stamp = _stamp(files)
    key = str(where)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
    apps = set()
    for path in files:
        try:
            header = header_of(path.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            logger.warning("[PreferenceFiles] %s is not readable: %s", path, exc)
            continue
        if header is None:
            logger.warning("[PreferenceFiles] %s has no frontmatter: skipped", path)
            continue
        if (header.get("type") or "").strip().lower() == FORBIDDEN_APP:
            apps.update(a.strip().lower() for a in parse_list_value(header.get("apps", "")) if a.strip())
    found = frozenset(apps)
    with _CACHE_LOCK:
        _CACHE[key] = (stamp, found)
    return found


def reset_for_tests() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


__all__ = ["FOLDER", "FORBIDDEN_APP", "FRONTMATTER", "INDEX", "SUFFIX", "folder", "forbidden_apps", "header_of",
           "memory_files", "parse_frontmatter_body", "parse_list_value", "reset_for_tests"]
