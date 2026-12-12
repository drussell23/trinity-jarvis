"""Exercise 15.1 — the VisionSensor scan cascade (§83.1).

Reimplement the deterministic part of ``VisionSensor._ingest_frame``
(backend/core/ouroboros/governance/intake/sensors/vision_sensor.py:680-917) and its adaptive
poll interval (:1875-1892). The Tier 2 VLM, retention, the semantic firewall and envelope building
are left out. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xv -k ex_15_1
Use only the standard library.
"""
from __future__ import annotations

import re
from typing import Callable, Dict, Iterable, List, Optional, Tuple

# Tier 1 patterns of vision_sensor.py:68-99, in the same (dict) order.
INJECTION_PATTERNS: Dict[str, "re.Pattern[str]"] = {
    "traceback": re.compile(r"Traceback \(most recent call last\)"),
    "panic": re.compile(r"\bpanic:", re.IGNORECASE),
    "segfault": re.compile(r"\b(segmentation fault|segfault|SIGSEGV)\b", re.IGNORECASE),
    "modal_error": re.compile(r"(Error|Failed|Exception).{0,200}?(OK|Cancel|Dismiss|Retry)", re.DOTALL),
    "linter_red": re.compile(
        r"\b(TypeError|ReferenceError|SyntaxError|NameError|"
        r"AttributeError|ImportError|ValueError)\s*:",
    ),
}
ERROR_PATTERNS = frozenset({"traceback", "panic", "segfault"})
BUG_PATTERNS = frozenset({"modal_error", "linter_red"})

# T2c credential shapes (vision_sensor.py:194-200).
CREDENTIAL_PATTERNS: Tuple["re.Pattern[str]", ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[bp]-[A-Za-z0-9\-]{10,}\b"),
    re.compile(r"-----BEGIN [A-Z ]+PRIVATE KEY-----"),
)

# T2 hard-coded app denylist (vision_sensor.py:205-217).
HARDCODED_APP_DENYLIST = frozenset({
    "com.1password.mac", "com.1password7.mac", "com.agilebits.onepassword",
    "com.agilebits.onepassword4", "com.agilebits.onepassword7", "com.bitwarden.desktop",
    "com.apple.keychainaccess", "com.apple.mobilesms", "com.apple.mail",
    "com.apple.mailcompose", "org.whispersystems.signal-desktop",
})

HASH_COOLDOWN_S = 10.0                  # _HASH_COOLDOWN_S
ADAPTIVE_MAX_INTERVAL_S = 8.0           # _ADAPTIVE_MAX_INTERVAL_S
ADAPTIVE_STATIC_BEFORE_DOWNSHIFT = 3    # _ADAPTIVE_STATIC_BEFORE_DOWNSHIFT
DEFAULT_FINDING_COOLDOWN_S = 120.0      # _DEFAULT_FINDING_COOLDOWN_S
DEFAULT_POLL_INTERVAL_S = 1.0           # _DEFAULT_POLL_INTERVAL_S

OUTCOMES = ("paused", "app_denied", "dhash_dedup", "credential_shape", "no_match", "finding_cooldown")


def run_patterns(ocr_text: str) -> List[str]:
    """Names of the Tier 1 patterns that occur anywhere in ``ocr_text`` (``search``, not ``match``).

    The order is the order of INJECTION_PATTERNS. Empty text gives []. O(len(text)) per pattern.
    """
    raise NotImplementedError


def classify(matches: Iterable[str]) -> Optional[Tuple[str, str, str]]:
    """Map a match set to ``(verdict, severity, urgency)``.

    Any name in ERROR_PATTERNS gives ``("error_visible", "error", "high")``; otherwise any name in
    BUG_PATTERNS gives ``("bug_visible", "warning", "normal")``; otherwise (including an empty or
    unknown-only set) None. Order and duplicates in ``matches`` do not matter.
    """
    raise NotImplementedError


def has_credential_shape(text: str) -> bool:
    """True iff any CREDENTIAL_PATTERNS entry occurs in ``text``; False for empty text."""
    raise NotImplementedError


def is_app_denied(app_id: Optional[str], extra: Iterable[str] = ()) -> bool:
    """The combined T2 predicate: hard-coded denylist OR an operator FORBIDDEN_APP entry in ``extra``.

    Both sides compare after ``strip().lower()``. None or "" is never denied.
    """
    raise NotImplementedError


def finding_key(verdict: str, app_id: Optional[str], matches: Iterable[str]) -> str:
    """The cooldown key ``verdict|app|m1,m2``: app None or "" becomes ``-``, matches are sorted."""
    raise NotImplementedError


class ScanCascade:
    """The deterministic part of ``_ingest_frame`` with an injected clock, plus the poll throttle.

    State: a dict dhash -> monotonic time the hash was last seen FRESH, a dict finding key -> wall
    time of the last emit, ``consecutive_unchanged`` and ``interval`` (starts at base).
    """

    def __init__(self, *, hash_cooldown_s: float = HASH_COOLDOWN_S,
                 finding_cooldown_s: float = DEFAULT_FINDING_COOLDOWN_S,
                 base_interval_s: float = DEFAULT_POLL_INTERVAL_S,
                 extra_denied: Iterable[str] = ()) -> None:
        raise NotImplementedError

    def tracked_hashes(self) -> int:
        """Number of entries in the dhash table (for boundedness tests)."""
        raise NotImplementedError

    def tracked_findings(self) -> int:
        """Number of entries in the finding-cooldown table."""
        raise NotImplementedError

    def ingest(self, dhash: str, app_id: Optional[str], ocr: Callable[[], str], *,
               now_mono: float, now_wall: float, paused: bool = False) -> str:
        """Process one frame and return its outcome.

        Steps, first exit wins:
          1. ``paused`` -> "paused".
          2. ``is_app_denied(app_id, extra_denied)`` -> "app_denied". Nothing else changes.
          3. Tier 0: if the hash was stored and ``now_mono - stored < hash_cooldown_s`` ->
             ``consecutive_unchanged += 1`` and "dhash_dedup". The stored time is NOT refreshed.
          4. Otherwise store ``now_mono`` for the hash, delete every entry whose age is
             ``>= 2 * hash_cooldown_s``, and reset ``consecutive_unchanged`` to 0.
          5. Call ``ocr()`` exactly once (None counts as ""). ``ocr`` must not be called on any
             earlier exit. A credential shape in the raw text -> "credential_shape".
          6. ``matches = run_patterns(text)``; ``classify(matches)`` None -> "no_match".
          7. If ``finding_cooldown_s > 0`` and the finding key was emitted with
             ``now_wall - t < finding_cooldown_s`` -> "finding_cooldown".
          8. Emit: store ``now_wall`` for the key, delete keys with ``t < now_wall - 2 * cooldown``,
             and return ``"emit:" + verdict``.
        """
        raise NotImplementedError

    def adjust_interval(self) -> float:
        """Called after every scan: if ``consecutive_unchanged >= 3`` the interval doubles, capped at
        ADAPTIVE_MAX_INTERVAL_S; otherwise it returns to the base. Returns the new interval."""
        raise NotImplementedError
