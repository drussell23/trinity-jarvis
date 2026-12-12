"""Exercise 14.7 — fitting a training prompt into a token budget without cutting a section (§93.11).

Source: ``reactor-core/reactor_core/training/prompt_budget.py`` and ``task_group_key`` in
``reactor-core/reactor_core/training/grpo_pipeline.py:191-249`` (Reactor ``ea646a6``).
Fill in the functions below. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xiv -k ex_14_7
Use only the standard library.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, List, Tuple

#: The task-bearing H2 headings (prompt_budget.py:64-85), copied verbatim.
PROTECTED_HEADINGS: Tuple[str, ...] = (
    "Human Instructions", "Task", "Target", "Source Snapshot", "File", "Structural Index",
    "Fault Localization", "Recent Changes", "Available Tools", "Output Schema", "Output",
    "NEGATIVE CONSTRAINTS", "Auto-Generated Code Documentation", "Function-level analysis",
    "Documentation Gaps", "Operation Advisory",
)
PROTECTED = frozenset(p.lower() for p in PROTECTED_HEADINGS)

CountTokens = Callable[[str], int]


def words(text: str) -> int:
    """A stand-in token counter for the tests: whitespace-separated words."""
    return len(text.split())


@dataclass
class FitReport:
    budget: int
    before: int
    after: int
    kept: List[str] = field(default_factory=list)
    dropped: List[str] = field(default_factory=list)
    refused: bool = False


def norm(heading_text: str) -> str:
    """The heading key EXACTLY as the real ``_norm`` computes it (prompt_budget.py:117-121):
    strip, cut at the first match of ``\\s*[:\\(\\[—–-]`` (optional whitespace, then one of colon,
    open paren, open bracket, em dash, en dash, hyphen), strip again, lower-case.
    ``"Target: backend/x.py [SHA-256: ...]"`` -> ``"target"``. O(len).
    """
    raise NotImplementedError


def is_protected(heading_text: str) -> bool:
    """``norm(heading_text) in PROTECTED``."""
    raise NotImplementedError


def split_sections(text: str) -> Tuple[str, List[Tuple[str, str]]]:
    """``(preamble, [(heading_text, section_text), ...])`` at H2 boundaries (:128-145).

    Split before every line that starts with ``"## "`` (two hashes and a space; ``###`` does not
    split). Anything before the first such line is the preamble (``""`` if none). A part that is
    only whitespace is skipped. ``heading_text`` is what follows ``##`` and any whitespace on the
    section's first line; ``section_text`` is the whole part, heading line included, unchanged.
    Concatenating the preamble and every section_text gives back ``text`` minus skipped parts.
    """
    raise NotImplementedError


def fit_prompt(text: str, budget: int, count: CountTokens) -> Tuple[str, FitReport]:
    """Fit ``text`` into ``budget`` tokens by dropping whole ambient sections (:158-200).

    1. ``before = count(text)``. If ``before <= budget``: return ``text`` unchanged with
       ``after = before`` and ``kept = ["## " + h for every heading_text h]``.
    2. Otherwise each section costs ``count(section_text)``; the core is ``count(preamble)``
       (0 when the preamble is empty) plus the cost of every protected section. If the core
       exceeds the budget: return ``text`` UNCHANGED with ``refused=True``, ``after = core``,
       ``kept`` = labels of the protected sections, ``dropped`` = labels of the others.
    3. Otherwise walk the sections in document order with ``used = core``: a protected section is
       always kept; an ambient one is kept iff ``used + cost <= budget`` (then ``used += cost``).
       The result is the preamble plus the kept sections in order; ``after = count(result)``.
    In steps 2 and 3 a section's label is ``("## " + heading_text).rstrip()``.
    O(n) calls to ``count`` for n sections, plus one on the result.
    """
    raise NotImplementedError


def task_group_key(prompt: str, grouping: bool = True) -> str:
    """The key two draws of the same task share (grpo_pipeline.py:191-249).

    With ``grouping`` off: ``prompt.strip()``. Otherwise the concatenation of the section_texts
    of the protected sections, in order, stripped; the preamble never enters the key. A prompt
    with no protected section falls back to ``prompt.strip()``.
    """
    raise NotImplementedError


def norm_fixed(heading_text: str) -> str:
    """The normalisation the allowlist evidently intends.

    Like ``norm``, but a dash cuts the heading only when whitespace precedes it and whitespace
    or the end of the text follows it (``"Output Schema — 2b.1"``, ``"Recent Changes - last 3"``);
    a colon, open paren or open bracket still cuts anywhere. So every entry of
    PROTECTED_HEADINGS, with or without a ``": suffix"`` or ``" (suffix)"``, normalises to itself
    in lower case. O(len).
    """
    raise NotImplementedError


def non_monotone_example() -> Tuple[str, int, int]:
    """A prompt and two budgets ``small < large`` such that, with ``count=words``, neither fit
    is refused, both trim, and some section kept at ``small`` is DROPPED at ``large``."""
    raise NotImplementedError
