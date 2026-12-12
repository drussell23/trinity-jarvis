"""Exercise 11.7 — counting autonomous landings from git trailers, and the revert count (§65.4, §66).

``governance/autonomy_metrics.py`` decides how many changes O+V actually landed by reading
``git log`` and keeping only commits that carry the AutoCommitter's co-author trailer. Rebuild the
projection: the git arguments, the record parser, the Orange and risk-tier rules, and the counter,
with one deliberate correction to how reverts are counted (see ``count_landings``).

Fill in the functions. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xi -k ex_11_7
Use only the standard library.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

# autonomy_metrics.py:68-77 and auto_committer.py:96.
REC_SEP = "__OV_AUTONOMY_REC__"
END_HDR = "__OV_AUTONOMY_ENDHDR__"
GIT_FORMAT = REC_SEP + "%n%H%n%ct%n%B%n" + END_HDR
OV_TRAILER = "Co-Authored-By: Ouroboros+Venom <ouroboros@jarvis.trinity>"
ORANGE_SUBJECT_PREFIX = "chore(ouroboros-review):"
ORANGE_BODY_MARKER = "DO NOT AUTO-MERGE"
CANONICAL_TIERS = frozenset({"safe_auto", "notify_apply", "approval_required", "blocked"})
REVERT_RE = re.compile(r"This reverts commit ([0-9a-fA-F]{7,40})")
RISK_RE = re.compile(r"^Risk:\s*([A-Za-z_]+)", re.MULTILINE)


@dataclass(frozen=True)
class Commit:
    commit_hash: str
    commit_time_unix: int
    body: str
    files: Tuple[str, ...]


@dataclass
class Landings:
    landed: int = 0
    reverted: int = 0
    net_positive: int = 0
    by_tier: Dict[str, int] = field(default_factory=dict)


def git_log_args(branch: str, since_epoch: float, max_commits: int) -> List[str]:
    """The argv after ``git -C <repo>``, in this order:
    ``log``, the branch, ``--since=<epoch>`` (``max(0, since)`` formatted with no decimals),
    ``--max-count=<n>`` (``max(1, int(n))``), ``--format=<GIT_FORMAT>``, ``--name-only``, ``--no-color``.
    """
    raise NotImplementedError


def parse_commits(raw: str) -> List[Commit]:
    """Parse ``git log`` output produced with ``git_log_args``. Never raises.

    Split ``raw`` on ``REC_SEP + "\\n"``; strip each chunk and skip empty ones. In a chunk, the text
    before ``END_HDR`` is the header: its stripped lines are the hash, the commit time and the body
    (all remaining lines, joined with "\\n"). Skip the chunk if it has fewer than three header lines,
    an empty hash, or a time that is not an integer. The text after ``END_HDR`` lists the changed
    files, one per line; keep the stripped non-empty lines in order. O(len(raw)).
    """
    raise NotImplementedError


def is_orange(body: str) -> bool:
    """A human-gated Orange review commit: the first line of the stripped body starts with
    ``ORANGE_SUBJECT_PREFIX``, or ``ORANGE_BODY_MARKER`` occurs anywhere. False for an empty body."""
    raise NotImplementedError


def risk_tier(body: str) -> str:
    """The first ``Risk: <TOKEN>`` line (``RISK_RE``), lower-cased, if it is a canonical tier, else
    ``"unknown"`` (also for an empty body or no Risk line). ``Risk: NOTIFY_APPLY (Yellow)`` gives
    ``notify_apply``."""
    raise NotImplementedError


def count_landings(commits: List[Commit], trailer: str = OV_TRAILER) -> Landings:
    """Count landed autonomous changes and how many of them were reverted. O(n * r) is fine.

    * Revert references: every ``REVERT_RE`` match in ANY commit's body (lower-cased).
    * A commit is landed iff ``trailer`` is non-empty and occurs in its body, it is not Orange,
      and it changed at least one file. Each landed commit adds one to ``by_tier[risk_tier(body)]``.
    * A ref ``r`` cites a landed hash ``h`` (both lower-case) iff ``h.startswith(r)`` or
      ``r.startswith(h[:12])``: the real code's pairwise rule.
    * ``reverted`` is the number of landed COMMITS cited by at least one ref. (The real code counts
      citing refs instead; this is the correction the exercise asks for.)
    * ``net_positive = landed - reverted``.
    """
    raise NotImplementedError
