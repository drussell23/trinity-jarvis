"""Exercise 118.1: a hash-chained prediction log, commit before reveal, and gate G1.

Section §118.13 (Experiment 1). The gates G1 to G7 and the length of the experiment are LOCKED
(L9). The procedure is PROPOSED in its details: "the record is time-stamped and hashed before the
next command arrives, so it cannot be improved with hindsight". §118 is design only here: no such
log is on main at 6cb13aea1b. Every format below (the entry shape, the canonical bytes, one open
round at a time) is this exercise's choice, not code from the repository. The owner-only bounded
ledger the paper would store it in (backend/core/hands_ledger.py:39-42) is left out.

A log is a list of entries ``{"prev": hex, "body": dict, "digest": hex}``. Bodies alternate:

    {"type": "commit", "ts": float, "guesses": {predictor: [[action, app, obj, p], ...]}}
    {"type": "reveal", "ts": float, "step": [action, app, obj], "kind": str, "cls": str}

``digest = link_digest(prev, body)`` and ``prev`` is the digest of the entry before (GENESIS for
the first). Run the tests with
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
    """The one byte form of a body: sorted keys, no spaces, ASCII, no NaN. (Given.)"""
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def link_digest(prev: str, body: Mapping[str, Any]) -> str:
    """sha256 hex digest of the ASCII bytes of *prev* followed by ``canonical(body)``."""
    raise NotImplementedError


def head_of(entries: Sequence[Mapping[str, Any]]) -> str:
    """The digest of the last entry, or GENESIS for an empty log. O(1)."""
    raise NotImplementedError


class PredictionLog:
    """An append-only log of rounds: one commit (every predictor's guesses), then one reveal.

    At most one round is open at a time (a simplification: the paper may predict at each turn end
    and each change of front app). Every entry's ``ts`` must be strictly greater than the entry
    before it, so a reveal is always later than its commit."""

    def __init__(self) -> None:
        self.entries: List[Dict[str, Any]] = []

    @property
    def head(self) -> str:
        """``head_of(self.entries)``."""
        raise NotImplementedError

    def commit(self, ts: float, guesses: Mapping[str, Sequence[Tuple[Step, float]]]) -> str:
        """Append a commit body and return its digest.

        *guesses* maps a predictor's name to at most TOP_K_LOGGED ``(Step, p)`` pairs, stored as
        ``[action, app, obj, float(p)]`` rows in the given order. An empty list is allowed and means
        "no prediction". ValueError, and nothing appended, when: a round is already open; ``ts`` is
        not later than the last entry's; a list has more than five pairs; a p is not finite or is
        outside [0, 1]; one predictor names the same Step twice; one predictor's p sum to more than
        ``1 + PROB_SLACK`` (the guesses exclude each other, so they add). O(total guesses)."""
        raise NotImplementedError

    def reveal(self, ts: float, step: Step, kind: str = ACTIONABLE, cls: str = "A") -> str:
        """Append the command that came, close the round, return the digest.

        ValueError, with nothing appended and the round still open, when: no round is open; ``ts``
        is not later than the commit's; *kind* is neither ACTIONABLE nor in EXCLUDED_KINDS; *cls* is
        not in EFFECT_CLASSES. O(1)."""
        raise NotImplementedError


def verify(entries: Sequence[Any]) -> Optional[int]:
    """The index of the first entry that breaks the log, or None when every entry is sound.

    Entry i is sound when it is a mapping with ``prev``, ``body`` and ``digest``; ``prev`` equals
    the digest of entry i - 1 (GENESIS for i = 0); ``digest == link_digest(prev, body)``; the body's
    type is "commit" for even i and "reveal" for odd i; its ``ts`` is a number strictly greater than
    the ``ts`` of entry i - 1. Any malformed entry (missing key, wrong type) is broken, never an
    exception. A log may end with an open commit. O(total size)."""
    raise NotImplementedError


def top_k(rows: Sequence[Sequence[Any]], k: int) -> List[List[str]]:
    """The ``[action, app, obj]`` of the k rows with the highest p. Equal p keep their stored order."""
    raise NotImplementedError


def score(entries: Sequence[Any], predictor: str, k: int = TOP_K_SCORED) -> Tuple[int, int]:
    """(strict hits, scored commands) for *predictor*.

    ValueError when ``verify(entries)`` is not None: a broken log is never scored. Every revealed
    round whose kind is not excluded is scored. It is a hit when the revealed step equals one of
    ``top_k`` of the predictor's rows. A predictor missing from a commit made no prediction: a miss.
    An open last round is not scored. O(total size)."""
    raise NotImplementedError


def effective_n(n: int, per_day: float, rho: float) -> float:
    """The information in n clustered commands: ``n / (1 + (per_day - 1) * rho)`` (§118.13 assumes
    per_day = 24 and rho = 0.05, both guesses). ValueError if per_day < 1 or rho is outside [0, 1]."""
    raise NotImplementedError


def g1_bounds(hits: int, n: int, per_day: float, rho: float) -> Tuple[float, float]:
    """One-sided 95% (lower, upper) bounds on the hit rate x = hits / n, by the normal
    approximation ``x -/+ Z_95_ONE_SIDED * sqrt(x(1 - x) / effective_n(n, per_day, rho))``.
    ValueError unless n > 0 and 0 <= hits <= n."""
    raise NotImplementedError


def g1_verdict(hits: int, n: int, per_day: float = 24, rho: float = 0.05) -> str:
    """'pass' when the lower bound is at least G1_BAR, 'fail' when the upper bound is below it,
    otherwise 'inconclusive'."""
    raise NotImplementedError
