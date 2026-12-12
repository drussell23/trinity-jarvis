"""One key opens the latest summary: the cockpit's ``/expand`` cursor.

Every collapsed thing in the transcript names its way back --
``⎿ Read 404 lines · /expand t-1``, ``⎿ Done. … · 2 steps · /expand o-3``.
Typing the ref works; Claude Code makes it one key. This is that key's
memory: the refs THIS cockpit has shown, newest last, and a cursor that
walks back through them on repeated presses.

Why the cockpit and not the daemon's transcript spine: the spine holds every
ref the daemon minted, including those of an op that ran out of focus and
was never drawn. "The latest summary" means the latest one the operator
SAW, and only the surface that drew it knows that.

The ref vocabularies are the stores' own (``transcript_spine.known_prefixes``),
so a new kind of ref is recognised the moment its store declares a prefix.
Bounded (``JARVIS_EXPAND_CURSOR_MEMORY``). Thread-safe. NEVER raises.
"""
from __future__ import annotations

import os
import re
import threading
from collections import deque
from typing import Deque, Optional, Pattern

MEMORY_ENV = "JARVIS_EXPAND_CURSOR_MEMORY"
_DEFAULT_MEMORY = 200


def _memory() -> int:
    try:
        return max(8, int(os.environ.get(MEMORY_ENV, "") or _DEFAULT_MEMORY))
    except ValueError:
        return _DEFAULT_MEMORY


def _pattern() -> Optional[Pattern[str]]:
    try:
        from backend.core.ouroboros.battle_test.transcript_spine import known_prefixes
        prefixes = sorted(known_prefixes(), key=len, reverse=True)
    except Exception:  # noqa: BLE001
        return None
    if not prefixes:
        return None
    alt = "|".join(re.escape(p) for p in prefixes)
    return re.compile(rf"/expand\s+((?:{alt})\d+)\b")


class ExpandCursor:
    """The refs shown, and where repeated presses have walked to."""

    def __init__(self, memory: Optional[int] = None) -> None:
        self._refs: Deque[str] = deque(maxlen=memory or _memory())
        self._back = 0                 # presses since the newest ref landed
        self._lock = threading.Lock()
        self._re = _pattern()

    def note(self, line: object) -> None:
        """A transcript line landed; remember any ref it offers. A new ref
        resets the walk, so the next press opens it."""
        try:
            if self._re is None:
                return
            plain = str(line or "")
            if "/expand" not in plain:
                return
            try:
                from rich.text import Text
                plain = Text.from_markup(plain).plain
            except Exception:  # noqa: BLE001
                pass
            found = self._re.findall(plain)
            if not found:
                return
            with self._lock:
                for ref in found:
                    if ref in self._refs:
                        self._refs.remove(ref)
                    self._refs.append(ref)
                self._back = 0
        except Exception:  # noqa: BLE001
            return

    def step(self) -> str:
        """The ref this press opens: the newest on the first press, one
        older on each press after, staying at the oldest. "" when none."""
        with self._lock:
            if not self._refs:
                return ""
            idx = max(0, len(self._refs) - 1 - self._back)
            self._back = min(self._back + 1, len(self._refs) - 1)
            return self._refs[idx]

    def __len__(self) -> int:
        return len(self._refs)


_DEFAULT: Optional[ExpandCursor] = None
_DEFAULT_LOCK = threading.Lock()


def get_expand_cursor() -> ExpandCursor:
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = ExpandCursor()
        return _DEFAULT


def reset_for_tests() -> None:
    global _DEFAULT
    with _DEFAULT_LOCK:
        _DEFAULT = None


__all__ = ["ExpandCursor", "MEMORY_ENV", "get_expand_cursor", "reset_for_tests"]
