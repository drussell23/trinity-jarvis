"""Path protection form -- the single authority for protected-path matching.

Every protected-path decision (the tool layer's ``_is_protected_path``, the
ChangeEngine's immutable-governance and protected-path guard at APPLY, and
CLASSIFY's self-protection sentinels) compares a path against a list of
substrings. Those comparisons must be made on the same normalised form, or
two names for one file get two answers.

Root cause this module closes (paper §110.6, defect 1): the comparisons were
case-sensitive, and neither ``Path.resolve()`` nor ``os.path.realpath`` folds
case on a case-insensitive file system (macOS's default APFS volume, NTFS on
Windows). ``.GIT/config``, ``.Env`` and ``governance/Risk_Engine.py`` named
the protected files and matched nothing.

Choice: case is ALWAYS folded for protection purposes, on every file system.
Probing whether the file system at a path is case-insensitive is not
reliable for a path that does not exist yet (the usual case for a write),
differs per mount point, and adds I/O to a pure check. Folding always fails
closed: on a case-sensitive file system (WSL2/Linux) ``.Env`` is a different
file from ``.env``, but a file a model names ``.Env`` is just as much a
secrets file, and refusing it costs nothing legitimate. Nothing is loosened:
every path that matched before still matches.

The fold is Unicode caseless matching (NFD, ``casefold``, NFC), so the
Kelvin sign or a long s cannot stand in for an ASCII letter either.

``..`` and ``.`` segments and repeated separators are collapsed lexically,
and the raw (unnormalised) form is matched as well, so normalising can only
add matches, never remove one. Symlinks are NOT resolved here: resolution
needs the file system and a root, and the write paths already resolve
(``os.path.realpath`` in ``change_engine.assert_write_path_allowed``,
``Path.resolve`` in the tool layer) before asking this module.

Pure functions, standard library only, so every guard can import it.
"""
from __future__ import annotations

import posixpath
import unicodedata
from typing import Iterable, Optional, Tuple

__all__ = [
    "fold",
    "protection_forms",
    "first_match",
    "matches_at_boundary",
]


def fold(text: object) -> str:
    """POSIX separators plus Unicode caseless form of *text*.

    Applied to both sides of every protected-path comparison: to the path
    and to the pattern.
    """
    s = str(text).replace("\\", "/")
    return unicodedata.normalize(
        "NFC", unicodedata.normalize("NFD", s).casefold(),
    )


def protection_forms(path: object) -> Tuple[str, ...]:
    """The folded forms of *path* that a protected-path test must check.

    The raw folded form, plus the lexically normalised one (``..``, ``.`` and
    ``//`` collapsed) when it differs. A trailing separator is kept, because
    directory patterns such as ``node_modules/`` rely on it.
    """
    raw = fold(path)
    if not raw:
        return ("",)
    norm = posixpath.normpath(raw)
    if raw.endswith("/") and not norm.endswith("/"):
        norm += "/"
    return (raw,) if norm == raw else (raw, norm)


def first_match(path: object, patterns: Iterable[str]) -> Optional[str]:
    """Return the first pattern found as a substring of any form of *path*.

    The pattern is returned as written (not folded), for error messages.
    """
    forms = protection_forms(path)
    for pat in patterns:
        if not pat:
            continue
        key = fold(pat)
        if any(key in f for f in forms):
            return pat
    return None


def matches_at_boundary(path: object, sentinel: str) -> bool:
    """True when *sentinel* occurs in a form of *path* at a component boundary.

    The character after the match must be ``'.'``, ``'/'`` or the end of the
    string, so ``risk_engine`` matches ``risk_engine.py`` and
    ``risk_engine/x.py`` but not ``risk_engine_helpers.py``.
    """
    key = fold(sentinel)
    if not key:
        return False
    for form in protection_forms(path):
        idx = form.find(key)
        while idx != -1:
            after = idx + len(key)
            if after >= len(form) or form[after] in (".", "/"):
                return True
            idx = form.find(key, idx + 1)
    return False
