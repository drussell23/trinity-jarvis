"""Exercise 118.1 (reference solution): a hash-chained prediction log, commit before reveal, and gate G1.

Section §118.13 (Experiment 1). The gates and the length of the experiment are LOCKED (L9); the
procedure is PROPOSED in its details, and so is every format below. Run the tests with
    pytest docs/architecture/paper_assets/exercises/s118 -k ex_118_1
Use only the standard library.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

GENESIS = "0" * 64                 # the ``prev`` of the first entry
TOP_K_LOGGED = 5                   # each predictor writes its top five guesses (§118.13)
TOP_K_SCORED = 3                   # G1 scores the top three (§118.13, LOCKED)
ACTIONABLE = "actionable"
EXCLUDED_KINDS = frozenset({"chit_chat", "correction", "approval"})   # never scored (§118.13)
EFFECT_CLASSES = ("A", "B", "C", "D", "E", "F")                       # §118.8 (LOCKED, L5)
Z_95_ONE_SIDED = 1.645
G1_BAR = 0.40                      # G1 (LOCKED): lower bound >= 0.40 passes, upper < 0.40 fails
PROB_SLACK = 1e-9


@dataclass(frozen=True)
class Step:
    """One command as Experiment 1 records it. A strict hit needs all three fields equal."""

    action: str
    app: str
    obj: str

    def key(self) -> List[str]:
        return [self.action, self.app, self.obj]


def canonical(body: Mapping[str, Any]) -> bytes:
    """The one byte form of a body: sorted keys, no spaces, ASCII, no NaN."""
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def link_digest(prev: str, body: Mapping[str, Any]) -> str:
    """sha256 hex of the ASCII bytes of *prev* followed by ``canonical(body)``."""
    return hashlib.sha256(prev.encode("ascii") + canonical(body)).hexdigest()


def head_of(entries: Sequence[Mapping[str, Any]]) -> str:
    """The digest of the last entry, or GENESIS for an empty log."""
    return entries[-1]["digest"] if entries else GENESIS


def _check_guesses(guesses: Sequence[Tuple[Step, float]]) -> List[List[Any]]:
    """Validate one predictor's guesses and return them as stored rows."""
    if len(guesses) > TOP_K_LOGGED:
        raise ValueError(f"at most {TOP_K_LOGGED} guesses")
    rows, seen, total = [], set(), 0.0
    for step, p in guesses:
        p = float(p)
        if not (math.isfinite(p) and 0.0 <= p <= 1.0):
            raise ValueError(f"probability {p!r} is not in [0, 1]")
        if step in seen:
            raise ValueError(f"{step} is guessed twice")
        seen.add(step)
        total += p
        rows.append(step.key() + [p])
    # The guesses are different next steps of one moment: at most one is right, so they add.
    if total > 1.0 + PROB_SLACK:
        raise ValueError(f"probabilities sum to {total}, more than 1")
    return rows


class PredictionLog:
    """An append-only log of rounds: one commit (every predictor's guesses), then one reveal."""

    def __init__(self) -> None:
        self.entries: List[Dict[str, Any]] = []
        self._open = False
        self._last_ts = -math.inf

    @property
    def head(self) -> str:
        return head_of(self.entries)

    def _append(self, body: Dict[str, Any]) -> str:
        if not body["ts"] > self._last_ts:
            raise ValueError("time must move forward: an entry is never older than the one before")
        prev = self.head
        digest = link_digest(prev, body)
        self.entries.append({"prev": prev, "body": body, "digest": digest})
        self._last_ts = body["ts"]
        return digest

    def commit(self, ts: float, guesses: Mapping[str, Sequence[Tuple[Step, float]]]) -> str:
        if self._open:
            raise ValueError("a round is open: reveal it before the next commit")
        rows = {name: _check_guesses(g) for name, g in guesses.items()}
        digest = self._append({"type": "commit", "ts": float(ts), "guesses": rows})
        self._open = True
        return digest

    def reveal(self, ts: float, step: Step, kind: str = ACTIONABLE, cls: str = "A") -> str:
        if not self._open:
            raise ValueError("nothing was committed: a command cannot be revealed first")
        if kind != ACTIONABLE and kind not in EXCLUDED_KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        if cls not in EFFECT_CLASSES:
            raise ValueError(f"unknown effect class {cls!r}")
        body = {"type": "reveal", "ts": float(ts), "step": step.key(), "kind": kind, "cls": cls}
        digest = self._append(body)   # raises, leaving the round open, if ts is not later
        self._open = False
        return digest


def _entry_ok(entry: Any, prev: str, want: str, last_ts: float) -> bool:
    """One entry links to *prev*, hashes right, has the expected type and a later time."""
    try:
        body = entry["body"]
        return (entry["prev"] == prev and entry["digest"] == link_digest(prev, body)
                and body["type"] == want and isinstance(body["ts"], (int, float))
                and body["ts"] > last_ts)
    except (KeyError, TypeError, ValueError):
        return False


def verify(entries: Sequence[Any]) -> Optional[int]:
    """Index of the first entry that breaks the chain or the order, or None."""
    prev, want, last_ts = GENESIS, "commit", -math.inf
    for i, entry in enumerate(entries):
        if not _entry_ok(entry, prev, want, last_ts):
            return i
        prev, last_ts = entry["digest"], entry["body"]["ts"]
        want = "reveal" if want == "commit" else "commit"
    return None


def top_k(rows: Sequence[Sequence[Any]], k: int) -> List[List[str]]:
    """The k most probable guesses; equal probabilities keep their committed order."""
    ranked = sorted(range(len(rows)), key=lambda i: -rows[i][3])   # sorted() is stable
    return [list(rows[i][:3]) for i in ranked[:k]]


def score(entries: Sequence[Any], predictor: str, k: int = TOP_K_SCORED) -> Tuple[int, int]:
    """(strict hits, scored commands) for *predictor* over every revealed round."""
    bad = verify(entries)
    if bad is not None:
        raise ValueError(f"the log is broken at entry {bad}; it is not scored")
    hits = scored = 0
    for i in range(0, len(entries) - 1, 2):
        guess, actual = entries[i]["body"], entries[i + 1]["body"]
        if actual["kind"] in EXCLUDED_KINDS:
            continue
        scored += 1
        rows = guess["guesses"].get(predictor, [])   # absent means no prediction: a miss
        hits += actual["step"] in top_k(rows, k)
    return hits, scored


def effective_n(n: int, per_day: float, rho: float) -> float:
    """n commands in clusters of *per_day* with within-day correlation *rho* (design effect)."""
    if per_day < 1 or not 0.0 <= rho <= 1.0:
        raise ValueError("per_day must be at least 1 and rho in [0, 1]")
    return n / (1.0 + (per_day - 1.0) * rho)


def g1_bounds(hits: int, n: int, per_day: float, rho: float) -> Tuple[float, float]:
    """One-sided 95% lower and upper bounds on the hit rate (normal approximation)."""
    if n <= 0 or not 0 <= hits <= n:
        raise ValueError("need 0 <= hits <= n and n > 0")
    x = hits / n
    half = Z_95_ONE_SIDED * math.sqrt(x * (1.0 - x) / effective_n(n, per_day, rho))
    return x - half, x + half


def g1_verdict(hits: int, n: int, per_day: float = 24, rho: float = 0.05) -> str:
    """'pass', 'fail' or 'inconclusive' under gate G1."""
    lower, upper = g1_bounds(hits, n, per_day, rho)
    if lower >= G1_BAR:
        return "pass"
    if upper < G1_BAR:
        return "fail"
    return "inconclusive"
