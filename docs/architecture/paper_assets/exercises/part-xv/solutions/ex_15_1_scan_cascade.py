"""Exercise 15.1 — the VisionSensor scan cascade (§83.1). Reference solution.

Run the tests with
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
    """Names of the Tier 1 patterns that occur in ``ocr_text``, in INJECTION_PATTERNS order."""
    if not ocr_text:
        return []
    return [name for name, pat in INJECTION_PATTERNS.items() if pat.search(ocr_text)]


def classify(matches: Iterable[str]) -> Optional[Tuple[str, str, str]]:
    """(verdict, severity, urgency) for a match set; any error pattern dominates any bug pattern."""
    s = set(matches)
    if s & ERROR_PATTERNS:
        return ("error_visible", "error", "high")
    if s & BUG_PATTERNS:
        return ("bug_visible", "warning", "normal")
    return None


def has_credential_shape(text: str) -> bool:
    """True iff any credential pattern occurs in ``text``."""
    return bool(text) and any(p.search(text) for p in CREDENTIAL_PATTERNS)


def is_app_denied(app_id: Optional[str], extra: Iterable[str] = ()) -> bool:
    """Hard-coded denylist OR an operator FORBIDDEN_APP entry; strip + case-insensitive. None/"" -> False."""
    if not app_id:
        return False
    norm = app_id.strip().lower()
    if norm in HARDCODED_APP_DENYLIST:
        return True
    return any(str(e).strip().lower() == norm for e in extra)


def finding_key(verdict: str, app_id: Optional[str], matches: Iterable[str]) -> str:
    """``verdict|app|m1,m2`` with the app defaulting to ``-`` and the matches sorted."""
    return f"{verdict}|{app_id or '-'}|{','.join(sorted(matches))}"


class ScanCascade:
    """The deterministic part of ``VisionSensor._ingest_frame`` plus the adaptive poll interval."""

    def __init__(self, *, hash_cooldown_s: float = HASH_COOLDOWN_S,
                 finding_cooldown_s: float = DEFAULT_FINDING_COOLDOWN_S,
                 base_interval_s: float = DEFAULT_POLL_INTERVAL_S,
                 extra_denied: Iterable[str] = ()) -> None:
        self.hash_cooldown_s = float(hash_cooldown_s)
        self.finding_cooldown_s = float(finding_cooldown_s)
        self.base_interval_s = float(base_interval_s)
        self.interval = float(base_interval_s)
        self.consecutive_unchanged = 0
        self._extra_denied = tuple(extra_denied)
        self._recent: Dict[str, float] = {}      # dhash -> monotonic time it was last FRESH
        self._findings: Dict[str, float] = {}    # finding key -> wall time of last emit

    def tracked_hashes(self) -> int:
        return len(self._recent)

    def tracked_findings(self) -> int:
        return len(self._findings)

    def ingest(self, dhash: str, app_id: Optional[str], ocr: Callable[[], str], *,
               now_mono: float, now_wall: float, paused: bool = False) -> str:
        # 0. Pause gate.
        if paused:
            return "paused"
        # T2 denylist runs BEFORE dedup and OCR: a denied frame never touches the
        # dedup table or the throttle counter, and is never read.
        if is_app_denied(app_id, self._extra_denied):
            return "app_denied"
        # Tier 0: a hit does NOT refresh the stored time, so a static screen becomes
        # "fresh" again once the first sighting is older than the cooldown.
        last = self._recent.get(dhash)
        if last is not None and (now_mono - last) < self.hash_cooldown_s:
            self.consecutive_unchanged += 1
            return "dhash_dedup"
        self._recent[dhash] = now_mono
        cutoff = self.hash_cooldown_s * 2
        for h in [h for h, t in self._recent.items() if (now_mono - t) >= cutoff]:
            del self._recent[h]
        self.consecutive_unchanged = 0
        # OCR, then the credential check on the raw text.
        text = ocr() or ""
        if has_credential_shape(text):
            return "credential_shape"
        matches = run_patterns(text)
        meta = classify(matches)
        if meta is None:
            return "no_match"                    # Tier 2 left out (off by default)
        verdict = meta[0]
        key = finding_key(verdict, app_id, matches)
        if self.finding_cooldown_s > 0:
            t = self._findings.get(key)
            if t is not None and (now_wall - t) < self.finding_cooldown_s:
                return "finding_cooldown"
        # Emit: stamp the finding and GC keys older than twice the cooldown.
        self._findings[key] = now_wall
        stale = now_wall - self.finding_cooldown_s * 2
        for k in [k for k, t in self._findings.items() if t < stale]:
            del self._findings[k]
        return "emit:" + verdict

    def adjust_interval(self) -> float:
        """Double after 3+ consecutive dedup hits (capped at 8 s); otherwise snap back to base."""
        if self.consecutive_unchanged >= ADAPTIVE_STATIC_BEFORE_DOWNSHIFT:
            self.interval = min(self.interval * 2.0, ADAPTIVE_MAX_INTERVAL_S)
        else:
            self.interval = self.base_interval_s
        return self.interval
