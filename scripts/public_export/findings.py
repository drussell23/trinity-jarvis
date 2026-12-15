"""What a gate found: where and by which rule, never the text itself."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Finding:
    gate: str            #: the gate that found it (``blobs``, ...)
    rule: str            #: the policy's name for what it is (``sqlite``, ``oversize``, ...)
    path: str
    line: int = 0        #: 0: the file as a whole
    note: str = ""       #: sizes and counts only
    digest: str = ""     #: the line's fingerprint (allowlist.fingerprint); never the line

    def render(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{self.gate}/{self.rule} {where}" + (f" ({self.note})" if self.note else "")
