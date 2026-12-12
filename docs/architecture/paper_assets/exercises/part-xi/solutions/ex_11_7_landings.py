"""Reference solution for Exercise 11.7."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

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
    return ["log", branch, f"--since={max(0.0, float(since_epoch)):.0f}",
            f"--max-count={max(1, int(max_commits))}", f"--format={GIT_FORMAT}",
            "--name-only", "--no-color"]


def parse_commits(raw: str) -> List[Commit]:
    out: List[Commit] = []
    if not raw:
        return out
    for chunk in raw.split(REC_SEP + "\n"):
        chunk = chunk.strip()
        if not chunk:
            continue
        header, _, after = chunk.partition(END_HDR)
        lines = header.strip().split("\n")
        if len(lines) < 3 or not lines[0].strip():
            continue
        try:
            ctime = int(lines[1].strip())
        except ValueError:
            continue
        files = tuple(ln.strip() for ln in after.strip().split("\n") if ln.strip())
        out.append(Commit(lines[0].strip(), ctime, "\n".join(lines[2:]), files))
    return out


def is_orange(body: str) -> bool:
    if not body:
        return False
    first = body.strip().split("\n", 1)[0]
    return first.startswith(ORANGE_SUBJECT_PREFIX) or ORANGE_BODY_MARKER in body


def risk_tier(body: str) -> str:
    m = RISK_RE.search(body or "")
    if not m:
        return "unknown"
    token = m.group(1).strip().lower()
    return token if token in CANONICAL_TIERS else "unknown"


def _cites(ref: str, full_hash: str) -> bool:
    # The real pairwise rule: the ref is a prefix of the hash, or extends its 12-char prefix.
    return full_hash.startswith(ref) or ref.startswith(full_hash[:12])


def count_landings(commits: List[Commit], trailer: str = OV_TRAILER) -> Landings:
    res = Landings()
    refs = set()
    landed: List[str] = []
    for c in commits:
        # Revert references are collected from EVERY commit: a human revert of an
        # autonomous landing carries no trailer but is the regression signal.
        refs.update(r.lower() for r in REVERT_RE.findall(c.body))
        if not trailer or trailer not in c.body:
            continue
        if is_orange(c.body) or not c.files:
            continue
        res.landed += 1
        tier = risk_tier(c.body)
        res.by_tier[tier] = res.by_tier.get(tier, 0) + 1
        landed.append(c.commit_hash.lower())
    # The fix: count landed COMMITS cited by at least one revert, not citing refs.
    res.reverted = sum(1 for h in set(landed) if any(_cites(r, h) for r in refs))
    res.net_positive = res.landed - res.reverted
    return res
