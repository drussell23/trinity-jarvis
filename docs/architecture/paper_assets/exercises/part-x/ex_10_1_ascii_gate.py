"""Exercise 10.1 — the ASCII gate: auto-repair, a token-aware scan, and an excusal that cannot be gamed (§58.5).

Gate 5 of the Iron Gate is ``AsciiStrictGate`` (``backend/core/ouroboros/governance/ascii_strict_gate.py``),
called once per candidate at the post-GENERATE checkpoint (``phase_runners/generate_runner.py:1603-1607``)
with ``original`` = the target file's text on disk. Rebuild it as pure functions:

* ``repair_content`` (real ``repair_content``, ``ascii_strict_gate.py:211-260``) applies the punctuation
  safe-list ``REPAIR_MAP``, leaving untouched every line the original already contains;
* ``scan_text`` (``scan_content``, ``:373-435``) reports every non-ASCII codepoint;
* ``scan_python`` (``scan_content_token_aware``, ``:438-548``) reports them only in code tokens;
* ``check`` (``AsciiStrictGate.check``, ``:793-842``) repairs, scans and excuses what the original carried.

Two things are deliberately DIFFERENT from the real code (Exercise 10.2 asks why): lines are always
counted by ``"\\n"`` (``split_lines``) on both sides of the excusal, and offenders are excused BEFORE the
sample cap is applied. Everywhere else the behaviour is the real one.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-x -k ex_10_1
Use only the standard library.
"""
from __future__ import annotations

import io
import tokenize
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

#: The punctuation safe-list, copied from ``_UNICODE_REPAIR_MAP`` (ascii_strict_gate.py:109-204).
REPAIR_MAP: Dict[int, str] = {
    0x00A0: ' ', 0x00A7: 'S', 0x00A9: '(c)', 0x00AB: '"', 0x00AE: '(r)', 0x00B0: 'deg',
    0x00B1: '+/-', 0x00B6: 'P', 0x00B7: '.', 0x00BB: '"', 0x00D7: 'x', 0x00F7: '/',
    0x02B9: "'", 0x02BC: "'", 0x2002: ' ', 0x2003: ' ', 0x2004: ' ', 0x2005: ' ',
    0x2006: ' ', 0x2007: ' ', 0x2008: ' ', 0x2009: ' ', 0x200A: ' ', 0x200B: '',
    0x200C: '', 0x200D: '', 0x2010: '-', 0x2011: '-', 0x2012: '-', 0x2013: '-',
    0x2014: '-', 0x2015: '-', 0x2018: "'", 0x2019: "'", 0x201A: "'", 0x201B: "'",
    0x201C: '"', 0x201D: '"', 0x201E: '"', 0x201F: '"', 0x2020: '+', 0x2021: '++',
    0x2022: '*', 0x2023: '>', 0x2026: '...', 0x202F: ' ', 0x2030: '/1000', 0x2032: "'",
    0x2033: '"', 0x2036: '"', 0x2043: '-', 0x2044: '/', 0x205F: ' ', 0x2060: '',
    0x2122: '(tm)', 0x2190: '<-', 0x2191: '^', 0x2192: '->', 0x2193: 'v', 0x2194: '<->',
    0x21D0: '<=', 0x21D2: '=>', 0x2212: '-', 0x2248: '~=', 0x2260: '!=', 0x2264: '<=',
    0x2265: '>=', 0x25E6: 'o', 0x2713: 'v', 0x2714: 'v', 0x2717: 'x', 0x2718: 'x',
    0x3000: ' ', 0xFEFF: '',
}
DEFAULT_MAX_SAMPLES = 5                 # _DEFAULT_MAX_SAMPLES, ascii_strict_gate.py:66
MAX_SCAN_CHARS = 10 * 1024 * 1024       # _MAX_SCAN_BYTES, :72 (it caps characters, not bytes)

#: Token types in which non-ASCII is allowed (:471-489). FSTRING_* exist from Python 3.12 only.
ALLOWED_TOKEN_TYPES = frozenset(
    {tokenize.STRING, tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
     tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER}
    | {getattr(tokenize, a) for a in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END")
       if hasattr(tokenize, a)}
)


class Bad(NamedTuple):
    """One offending codepoint. ``offset`` is 0-based in the scanned string; ``line`` and ``column``
    are 1-based, lines counted by ``"\\n"`` only."""
    file_path: str
    offset: int
    codepoint: int
    line: int
    column: int


def split_lines(text: str) -> List[str]:
    """Split on ``"\\n"`` ONLY (never on ``\\r``, ``\\x0c``, ``\\x1c``-``\\x1e``, ``\\x85``, U+2028 or U+2029,
    all of which ``str.splitlines`` also treats as line breaks). Strip one trailing ``"\\r"`` from each
    line, so ``"\\r\\n"`` endings work. A final ``"\\n"`` does not produce an extra empty line, and
    ``""`` gives ``[]``. Line ``k`` of the result is the line a scanner that counts ``"\\n"`` calls line
    ``k + 1``. O(n)."""
    raise NotImplementedError


def repair_content(content: str, original: Optional[str] = None) -> Tuple[str, int]:
    """Apply ``REPAIR_MAP``. Returns ``(repaired, number_of_codepoints_repaired)``.

    * Non-string or empty ``content``, or pure-ASCII content: returned unchanged with 0.
    * ``original`` None or empty: translate the whole string; the count is the number of
      characters of ``content`` that are keys of ``REPAIR_MAP``.
    * Otherwise, line by line (lines as in ``split_lines``, line endings preserved exactly): a line
      whose text (without its ``"\\n"`` and one ``"\\r"``) is pure ASCII or is one of
      ``split_lines(original)`` is kept verbatim; every other line is translated and its mapped
      characters are counted.
    Unicode letters are never in the map, so they survive and the scan rejects them. O(n).
    """
    raise NotImplementedError


def scan_text(content: str, file_path: str = "?", limit: int = -1) -> List[Bad]:
    """Every codepoint above 127 in ``content[:MAX_SCAN_CHARS]``, earliest first. ``limit`` > 0 stops
    after that many, 0 returns ``[]``, a negative limit is unbounded. Non-string or empty content
    gives ``[]``. The column of a character is its 1-based position after the last ``"\\n"``. O(n)."""
    raise NotImplementedError


def scan_python(content: str, file_path: str = "?", limit: int = -1) -> List[Bad]:
    """Token-aware scan of Python source with ``tokenize.generate_tokens``.

    Non-ASCII is allowed in tokens whose type is in ``ALLOWED_TOKEN_TYPES`` (strings, comments,
    layout); any other token (NAME, OP, NUMBER, ERRORTOKEN, ...) is scanned character by character.
    ``offset`` must be the true index into ``content`` (compute line starts from ``"\\n"``-split lines;
    tokenize rows are 1-based, columns 0-based characters). On ``tokenize.TokenError`` or
    ``IndentationError`` fall back to ``scan_text`` on the whole content (a broken file must not hide a
    homoglyph). Pure-ASCII, empty or non-string content gives ``[]``. ``limit`` as in ``scan_text``.
    """
    raise NotImplementedError


def scan_file(content: str, file_path: str, limit: int = -1) -> List[Bad]:
    """``scan_python`` when ``file_path`` ends with ``.py``, else ``scan_text`` (:551-567)."""
    raise NotImplementedError


def check(candidate: Dict[str, Any], original: Optional[str] = None, *,
          max_samples: int = DEFAULT_MAX_SAMPLES, auto_repair: bool = True) -> Tuple[bool, List[Bad]]:
    """The gate. Returns ``(ok, samples)``; ``samples`` holds at most ``max_samples`` offenders.

    1. Repair, in place, when ``auto_repair``: for each dict entry of a non-empty ``candidate["files"]``
       list, its ``full_content`` and ``raw_content`` strings; then the top-level ``full_content`` and
       ``raw_content``. Each string is repaired with ``repair_content(value, original)``. If anything was
       repaired, set ``candidate["_ascii_repair_count"]`` to the total.
    2. Collect ALL offenders (no cap), like ``scan_candidate`` (:570-636): when ``files`` is a non-empty
       list, scan each dict entry (path ``str(entry.get("file_path") or "?")``, content ``full_content``,
       or ``raw_content`` when that is missing or empty) with ``scan_file``; if that found any, they are
       the offenders. Otherwise scan the single-file shape (``full_content``, else ``raw_content``, path
       ``file_path`` or ``"?"``).
    3. Excusal, only when ``original`` is not None and the candidate has no non-empty ``files``: drop
       every offender whose line ``split_lines(content)[line - 1]`` (content = the scanned single-file
       string, after repair) is one of ``split_lines(original)``.
    4. Only now truncate to ``max_samples`` (a value <= 0 means no truncation). ``ok`` is True iff no
       offender is left, whatever the truncation.
    O(total content length).
    """
    raise NotImplementedError
