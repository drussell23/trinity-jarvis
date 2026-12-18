"""
coding_question - is a goal a coding task? (the SOP enforcer's first question)

Moved from ``backend.core.jarvis_prime_client`` (its detect split into one
helper per signal, same scores) when that client was
retired (2026-12-17): the SOP enforcer is its one user. It is a keyword and
pattern score, not a model's judgement.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple


class CodingQuestionDetector:
    """
    Intelligently detects if a prompt is a coding-related question.

    Uses multiple signals:
    - Keyword patterns (implement, fix, refactor, debug, etc.)
    - File references (.py, .ts, .js mentions)
    - Code symbol mentions (class names, function names)
    - Question structure analysis
    """

    # Coding-related keywords (weighted by relevance)
    CODING_KEYWORDS: Dict[str, float] = {
        # High relevance (0.8+)
        "implement": 0.9, "code": 0.85, "function": 0.85, "class": 0.85,
        "method": 0.85, "debug": 0.9, "fix": 0.8, "bug": 0.85, "error": 0.8,
        "refactor": 0.9, "optimize": 0.8, "test": 0.75, "api": 0.8,

        # Medium relevance (0.5-0.8)
        "variable": 0.7, "import": 0.7, "module": 0.7, "package": 0.65,
        "type": 0.6, "return": 0.7, "async": 0.8, "await": 0.75,
        "database": 0.6, "query": 0.55, "endpoint": 0.7, "route": 0.65,

        # Lower relevance (0.3-0.5)
        "file": 0.5, "folder": 0.4, "directory": 0.4, "project": 0.45,
        "architecture": 0.55, "pattern": 0.5, "structure": 0.45,
    }

    # File extension patterns
    FILE_PATTERNS = re.compile(
        r'\b[\w/-]+\.(py|ts|tsx|js|jsx|go|rs|java|cpp|c|h|hpp|rb|swift|kt|json|yaml|yml|toml|sql)\b',
        re.IGNORECASE
    )

    # Code symbol patterns (CamelCase, snake_case, SCREAMING_SNAKE)
    SYMBOL_PATTERNS = [
        re.compile(r'\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b'),  # CamelCase
        re.compile(r'\b[a-z]+(?:_[a-z]+)+\b'),  # snake_case
        re.compile(r'\b[A-Z]+(?:_[A-Z]+)+\b'),  # SCREAMING_SNAKE
        re.compile(r'\b(?:get|set|is|has|can|should|will|on|handle)_?\w+\b', re.IGNORECASE),  # Common function prefixes
    ]

    # Repo-specific patterns (detect which repos are relevant)
    REPO_PATTERNS: Dict[str, List[str]] = {
        "jarvis": [
            "jarvis", "voice", "unlock", "screen", "assistant", "backend",
            "computer_use", "vision", "audio", "supervisor", "transport",
        ],
        "jarvis_prime": [
            "prime", "orchestrat", "workflow", "llm", "gemini", "inference",
            "routing", "cloud_run", "tier-0", "brain",
        ],
        "reactor_core": [
            "reactor", "training", "learning", "experience", "dataset",
            "fine-tune", "lora", "scraping", "safe_scout",
        ],
    }

    def __init__(self):
        self._symbol_cache: Dict[str, Set[str]] = {}

    def detect(self, prompt: str) -> Tuple[bool, float, Dict[str, Any]]:
        """
        Detect if the prompt is a coding question.

        Returns:
            Tuple of (is_coding_question, confidence, metadata)
        """
        prompt_lower = prompt.lower()
        metadata: Dict[str, Any] = {
            "mentioned_files": [],
            "mentioned_symbols": [],
            "relevant_repos": [],
            "detected_keywords": [],
        }
        signals = [signal for signal in (
            self._keyword_signal(prompt_lower, metadata),   # 1. keywords
            self._file_signal(prompt, metadata),            # 2. file references
            self._symbol_signal(prompt, metadata),          # 3. code symbols
            self._repo_signal(prompt_lower, metadata),      # 4. repo relevance
            self._question_signal(prompt_lower),            # 5. question structure
        ) if signal is not None]
        if not signals:
            return False, 0.0, metadata
        confidence = min(sum(signals) / len(signals) + (len(signals) * 0.1), 1.0)
        return confidence >= 0.4, confidence, metadata

    def _keyword_signal(self, prompt_lower: str, metadata: Dict[str, Any]) -> Optional[float]:
        detected = [k for k in self.CODING_KEYWORDS if k in prompt_lower]
        score = sum(self.CODING_KEYWORDS[k] for k in detected)
        if score <= 0:
            return None
        metadata["detected_keywords"] = detected
        return min(score / 3.0, 1.0)

    def _file_signal(self, prompt: str, metadata: Dict[str, Any]) -> Optional[float]:
        if not self.FILE_PATTERNS.findall(prompt):
            return None
        file_paths = re.findall(r'[\w/-]+\.(?:py|ts|tsx|js|jsx|go|rs|java)', prompt, re.IGNORECASE)
        metadata["mentioned_files"] = list(set(file_paths))
        return 0.9  # high confidence when files are mentioned

    def _symbol_signal(self, prompt: str, metadata: Dict[str, Any]) -> Optional[float]:
        symbols: Set[str] = set()
        for pattern in self.SYMBOL_PATTERNS:
            symbols.update(m for m in pattern.findall(prompt) if len(m) > 2 and m.lower() not in ["the", "and", "for"])
        if not symbols:
            return None
        metadata["mentioned_symbols"] = list(symbols)[:20]
        return 0.7 * min(len(symbols) / 5.0, 1.0)  # more symbols, higher confidence

    def _repo_signal(self, prompt_lower: str, metadata: Dict[str, Any]) -> Optional[float]:
        for repo_name, patterns in self.REPO_PATTERNS.items():
            if any(p in prompt_lower for p in patterns):
                metadata["relevant_repos"].append(repo_name)
        return 0.6 if metadata["relevant_repos"] else None

    _QUESTION_PATTERNS = (
        r'\bhow\s+(?:do|can|should|to)\b',
        r'\bwhere\s+(?:is|are|does|do)\b',
        r'\bwhy\s+(?:is|does|do|doesn\'t)\b',
        r'\bwhat\s+(?:is|does|are)\b',
        r'\bcan\s+you\s+(?:show|explain|implement|fix|add)\b',
    )

    def _question_signal(self, prompt_lower: str) -> Optional[float]:
        """("how to", "where is", "why does", ...)"""
        return 0.5 if any(re.search(p, prompt_lower) for p in self._QUESTION_PATTERNS) else None


__all__ = ["CodingQuestionDetector"]
