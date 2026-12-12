"""Reference solution for Exercise 14.7."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, List, Tuple

PROTECTED_HEADINGS: Tuple[str, ...] = (
    "Human Instructions", "Task", "Target", "Source Snapshot", "File", "Structural Index",
    "Fault Localization", "Recent Changes", "Available Tools", "Output Schema", "Output",
    "NEGATIVE CONSTRAINTS", "Auto-Generated Code Documentation", "Function-level analysis",
    "Documentation Gaps", "Operation Advisory",
)
PROTECTED = frozenset(p.lower() for p in PROTECTED_HEADINGS)

CountTokens = Callable[[str], int]


def words(text: str) -> int:
    return len(text.split())


@dataclass
class FitReport:
    budget: int
    before: int
    after: int
    kept: List[str] = field(default_factory=list)
    dropped: List[str] = field(default_factory=list)
    refused: bool = False


_H2 = re.compile(r"(?m)^(?=## )")          # zero-width: split BEFORE each "## " line
_HEAD = re.compile(r"^##\s*(?P<name>[^\n]*)")
_CUT = re.compile(r"\s*[:\(\[—–-]")       # the real rule: any hyphen cuts
_CUT_FIXED = re.compile(r"[:\(\[]|\s+[—–-](?=\s|\Z)")   # a dash cuts only as a separator


def norm(heading_text: str) -> str:
    t = heading_text.strip()
    t = _CUT.split(t, maxsplit=1)[0]
    return t.strip().lower()


def is_protected(heading_text: str) -> bool:
    return norm(heading_text) in PROTECTED


def split_sections(text: str) -> Tuple[str, List[Tuple[str, str]]]:
    parts = _H2.split(text)
    preamble = ""
    if parts and not parts[0].startswith("## "):
        preamble = parts.pop(0)
    out: List[Tuple[str, str]] = []
    for part in parts:
        if not part.strip():
            continue
        m = _HEAD.match(part)
        out.append((m.group("name") if m else "", part))
    return preamble, out


def fit_prompt(text: str, budget: int, count: CountTokens) -> Tuple[str, FitReport]:
    before = count(text)
    preamble, raw = split_sections(text)
    if before <= budget:
        return text, FitReport(budget=budget, before=before, after=before,
                               kept=["## " + name for name, _ in raw])
    sections = [(("## " + name).rstrip(), body, count(body), is_protected(name)) for name, body in raw]
    core = (count(preamble) if preamble else 0) + sum(c for _, _, c, p in sections if p)
    if core > budget:
        # Refused, never clipped: a clipped prompt is a document shape inference never produces.
        return text, FitReport(budget=budget, before=before, after=core, refused=True,
                               kept=[h for h, _, _, p in sections if p],
                               dropped=[h for h, _, _, p in sections if not p])
    keep: List[bool] = []
    used = core
    for _, _, cost, protected in sections:
        if protected:
            keep.append(True)
        elif used + cost <= budget:        # first fit, in document order
            keep.append(True)
            used += cost
        else:
            keep.append(False)
    body = preamble + "".join(s[1] for s, k in zip(sections, keep) if k)
    return body, FitReport(budget=budget, before=before, after=count(body),
                           kept=[s[0] for s, k in zip(sections, keep) if k],
                           dropped=[s[0] for s, k in zip(sections, keep) if not k])


def task_group_key(prompt: str, grouping: bool = True) -> str:
    text = str(prompt or "")
    if not grouping:
        return text.strip()
    _, sections = split_sections(text)
    keep = [body for heading, body in sections if is_protected(heading)]
    if not keep:
        return text.strip()               # an unknown shape is never collapsed onto another
    return "".join(keep).strip()


def norm_fixed(heading_text: str) -> str:
    t = heading_text.strip()
    t = _CUT_FIXED.split(t, maxsplit=1)[0]
    return t.strip().lower()


def non_monotone_example() -> Tuple[str, int, int]:
    # words: Task 4, Memory 8, Posture 4; 16 in all.
    #   budget 8:  core 4; Memory 4+8 > 8 skipped; Posture 4+4 = 8 kept  -> {Task, Posture}
    #   budget 12: Memory 4+8 = 12 kept; Posture 12+4 > 12 skipped     -> {Task, Memory}
    text = ("## Task\ndo it\n"
            "## Memory\na b c d e f\n"
            "## Posture\ncalm steady\n")
    return text, 8, 12
