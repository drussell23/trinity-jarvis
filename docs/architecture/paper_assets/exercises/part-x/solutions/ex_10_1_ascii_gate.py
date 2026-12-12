"""Reference solution for Exercise 10.1 — the ASCII gate: auto-repair, a token-aware scan, and an excusal that cannot be gamed (§58.5).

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
    file_path: str
    offset: int
    codepoint: int
    line: int
    column: int


def split_lines(text: str) -> List[str]:
    if not text:
        return []
    parts = text.split("\n")
    if parts and parts[-1] == "":
        parts.pop()                       # a final newline ends the last line, it does not start one
    return [p[:-1] if p.endswith("\r") else p for p in parts]


def repair_content(content: str, original: Optional[str] = None) -> Tuple[str, int]:
    if not isinstance(content, str) or not content or content.isascii():
        return content, 0
    total = sum(1 for ch in content if ord(ch) in REPAIR_MAP)
    if total == 0:
        return content, 0
    if not isinstance(original, str) or not original:
        return content.translate(REPAIR_MAP), total
    keep = frozenset(split_lines(original))
    pieces = content.split("\n")          # "\n" only: the boundaries the scan and the excusal use
    result: List[str] = []
    repaired = 0
    for i, line in enumerate(pieces):
        end = "\n" if i < len(pieces) - 1 else ""
        bare = line[:-1] if line.endswith("\r") else line
        if bare.isascii() or bare in keep:
            result.append(line + end)
            continue
        repaired += sum(1 for ch in line if ord(ch) in REPAIR_MAP)
        result.append(line.translate(REPAIR_MAP) + end)
    return "".join(result), repaired


def scan_text(content: str, file_path: str = "?", limit: int = -1) -> List[Bad]:
    if not isinstance(content, str) or not content or limit == 0:
        return []
    out: List[Bad] = []
    line, col = 1, 0
    for idx, ch in enumerate(content[:MAX_SCAN_CHARS]):
        col += 1
        if ch == "\n":
            line, col = line + 1, 0
            continue
        if ord(ch) > 127:
            out.append(Bad(file_path, idx, ord(ch), line, col))
            if limit > 0 and len(out) >= limit:
                break
    return out


def scan_python(content: str, file_path: str = "?", limit: int = -1) -> List[Bad]:
    if not isinstance(content, str) or not content or content.isascii() or limit == 0:
        return []
    # Line starts by "\n", which is also how StringIO.readline (and so tokenize) counts rows.
    starts = [0]
    for i, ch in enumerate(content):
        if ch == "\n":
            starts.append(i + 1)
    out: List[Bad] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(content).readline):
            if tok.type in ALLOWED_TOKEN_TYPES or not tok.string or tok.string.isascii():
                continue
            row, col = tok.start
            base = (starts[row - 1] if row - 1 < len(starts) else len(content)) + col
            cur_line, cur_col = row, col
            for i, ch in enumerate(tok.string):
                if ord(ch) > 127:
                    out.append(Bad(file_path, base + i, ord(ch), cur_line, cur_col + 1))
                    if limit > 0 and len(out) >= limit:
                        return out
                if ch == "\n":
                    cur_line, cur_col = cur_line + 1, 0
                else:
                    cur_col += 1
    except (tokenize.TokenError, IndentationError):
        return scan_text(content, file_path, limit)   # fail closed: judge every character
    return out


def scan_file(content: str, file_path: str, limit: int = -1) -> List[Bad]:
    if isinstance(file_path, str) and file_path.endswith(".py"):
        return scan_python(content, file_path, limit)
    return scan_text(content, file_path, limit)


def _primary(candidate: Dict[str, Any]) -> str:
    c = candidate.get("full_content", "")
    if not isinstance(c, str) or not c:
        c = candidate.get("raw_content", "") or ""
    return c if isinstance(c, str) else ""


def check(candidate: Dict[str, Any], original: Optional[str] = None, *,
          max_samples: int = DEFAULT_MAX_SAMPLES, auto_repair: bool = True) -> Tuple[bool, List[Bad]]:
    if not isinstance(candidate, dict):
        return True, []
    files = candidate.get("files")
    multi = isinstance(files, list) and bool(files)
    # 1. repair in place
    if auto_repair:
        total = 0
        holders = [e for e in files if isinstance(e, dict)] if multi else []
        for holder in holders + [candidate]:
            for key in ("full_content", "raw_content"):
                val = holder.get(key)
                if isinstance(val, str) and val:
                    fixed, n = repair_content(val, original)
                    if n:
                        holder[key] = fixed
                        total += n
        if total:
            candidate["_ascii_repair_count"] = total
    # 2. every offender, uncapped
    offenders: List[Bad] = []
    if multi:
        for entry in files:
            if not isinstance(entry, dict):
                continue
            fc = entry.get("full_content", "")
            if not isinstance(fc, str) or not fc:
                fc = entry.get("raw_content", "") or ""
            if isinstance(fc, str):
                offenders.extend(scan_file(fc, str(entry.get("file_path", "") or "?")))
    if not offenders:
        content = _primary(candidate)
        if content:
            offenders = scan_file(content, str(candidate.get("file_path", "") or "?"))
        # 3. excuse what the original already carried -- same line numbering on both sides
        if offenders and original is not None and not multi:
            keep = frozenset(split_lines(original))
            lines = split_lines(content)
            offenders = [o for o in offenders
                         if not (1 <= o.line <= len(lines) and lines[o.line - 1] in keep)]
    # 4. the cap shapes the message, never the verdict
    samples = offenders[:max_samples] if max_samples > 0 else offenders
    return (not offenders), samples
