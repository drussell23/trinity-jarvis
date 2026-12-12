"""Re-emission fidelity — a whole-file rewrite must reach the original's end.

Why this exists (2026-10-20)
----------------------------
A served model that is "full_content only" answers every edit by re-emitting
the whole file, and a re-emission can simply stop early. Two landings did:

* ``08c8ea415b`` (bt-2026-10-19-213358, 30B): asked to narrow three bare
  ``except:`` clauses in ``test_stereo_vision.py``, it reproduced 413 of the
  file's 415 lines. The last two -- ``import traceback`` /
  ``traceback.print_exc()``, the fatal-error handler's body -- were gone, and
  its rationale claimed it was "maintaining existing error handling".
* ``7f8c686ce0`` (2026-09-17): ``sse_contract.py`` lost its trailing
  ``__all__`` the same way (operator repair ``ff214d7b2c``).

Generation finished normally both times (3827 of ~3900 tokens, no cut-off),
so no truncation signal fired, and the parser's only content-loss guard is a
50% length floor that a 2-line loss sails under. Every test stayed green:
nothing in a suite asserts that a file still ends where it used to.

Across all 61 distinct Python file changes O+V had landed by then, a pure
deletion running to the original's EOF occurred exactly in those two, and
both were damage. A deliberate edit of a file's ending is something a model
SAYS it is doing; an early stop is something it does not notice.

Contract
--------
:func:`tail_loss` compares ORIGINAL with CANDIDATE and returns a
:class:`TailLoss` when the candidate's last change is a pure deletion of
code reaching the original's last line -- the shape of a re-emission that
stopped -- else None. Trailing blank lines are not content and are ignored
on both sides; for Python a span holding only comments is not code.

:meth:`TailLoss.accounted_by` asks whether a stated rationale names what was
removed. The names it accepts are the identifiers that vanish with the span
(no longer anywhere in the candidate) -- ``traceback``, ``__all__`` -- so a
rationale cannot account for the loss by mentioning ``e`` or ``print``. Only
when the span removes nothing unique (dropping a trailing ``main()`` call
whose ``def`` stays) does any identifier in it count.

Pure functions, standard library only, NEVER raise: a fault returns None,
which leaves every caller's pre-existing behaviour in place.
"""
from __future__ import annotations

import builtins
import difflib
import io
import keyword
import logging
import os
import re
import tokenize
from dataclasses import dataclass
from typing import FrozenSet, List, Optional, Tuple

logger = logging.getLogger("Ouroboros.ReemissionFidelity")

_ENV_ENABLED = "JARVIS_REEMISSION_TAIL_GUARD_ENABLED"
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: Names a rationale can say without referring to any particular code.
_GENERIC_NAMES: FrozenSet[str] = frozenset(
    n.casefold() for n in (
        *keyword.kwlist, *getattr(keyword, "softkwlist", ()), *dir(builtins),
    )
)
#: Token types that carry no code: layout, comments, encoding markers.
_NON_CODE_TOKENS: FrozenSet[int] = frozenset({
    tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
    tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER,
})


def guard_enabled() -> bool:
    return os.environ.get(_ENV_ENABLED, "true").strip().lower() not in (
        "0", "false", "no", "off",
    )


@dataclass(frozen=True)
class TailLoss:
    """A candidate that stops before the original does."""

    kept_through: int                # last original line (1-indexed) the candidate reproduces
    original_end: int                # the original's last non-blank line
    dropped: Tuple[str, ...]         # the original lines the candidate is missing
    vanished: FrozenSet[str]         # identifiers gone from the file with them
    present: FrozenSet[str]          # every identifier the span holds

    @property
    def count(self) -> int:
        return self.original_end - self.kept_through

    @property
    def first_dropped(self) -> str:
        return next((ln.strip() for ln in self.dropped if ln.strip()), "")

    @property
    def last_dropped(self) -> str:
        return next((ln.strip() for ln in reversed(self.dropped) if ln.strip()), "")

    def describe(self) -> str:
        span = (f"line {self.original_end}" if self.count == 1
                else f"lines {self.kept_through + 1}-{self.original_end}")
        return (f"the candidate ends at original line {self.kept_through} of "
                f"{self.original_end}; {span} ({self.count} line(s)) are missing, "
                f"starting `{self.first_dropped}`")

    def accounted_by(self, *texts: str) -> bool:
        """True when any of *texts* names what the span removed."""
        names = self.vanished or self.present
        if not names:
            return False
        said = {w.casefold() for t in texts if t for w in _IDENT.findall(t)}
        return any(n.casefold() in said for n in names)


def _content_lines(text: str) -> List[str]:
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _python_code_lines(source: str) -> Optional[FrozenSet[int]]:
    """1-indexed lines holding a code token, or None when *source* does not
    tokenize (then every non-blank line is treated as code)."""
    rows = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type in _NON_CODE_TOKENS:
                continue
            rows.update(range(tok.start[0], tok.end[0] + 1))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    return frozenset(rows)


def _python_names(source: str, rows: range) -> FrozenSet[str]:
    """NAME tokens of *source* on *rows* (whole-file tokenize, so a span that
    starts mid-block still tokenizes), minus keywords and builtins."""
    out = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.NAME and tok.start[0] in rows:
                out.add(tok.string)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        out = {w for i in rows for w in _IDENT.findall(source.splitlines()[i - 1])}
    return frozenset(n for n in out if n.casefold() not in _GENERIC_NAMES)


def tail_loss(file_path: str, original: str, candidate: str) -> Optional[TailLoss]:
    """The trailing code *candidate* dropped from *original*, or None."""
    try:
        old = _content_lines(original or "")
        new = _content_lines(candidate or "")
        if not old or not new:
            return None
        opcodes = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
        tag, i1, i2, j1, j2 = opcodes[-1]
        if tag != "delete" or i2 != len(old) or j1 != len(new):
            return None
        span = range(i1 + 1, i2 + 1)
        is_python = str(file_path).endswith((".py", ".pyi"))
        code_rows = _python_code_lines(original) if is_python else None
        if code_rows is not None:
            if not any(r in code_rows for r in span):
                return None
        elif not any(old[r - 1].strip() for r in span):
            return None
        if is_python:
            present = _python_names(original, span)
            remaining = _python_names(candidate, range(1, len(new) + 1))
        else:
            present = frozenset(w for r in span for w in _IDENT.findall(old[r - 1]))
            remaining = frozenset(w for ln in new for w in _IDENT.findall(ln))
        return TailLoss(
            kept_through=i1, original_end=i2, dropped=tuple(old[i1:i2]),
            vanished=present - remaining, present=present,
        )
    except Exception:  # noqa: BLE001 — a fidelity fault must not invent a loss
        logger.debug("[ReemissionFidelity] tail_loss faulted for %s", file_path,
                     exc_info=True)
        return None


__all__ = ["TailLoss", "guard_enabled", "tail_loss"]
