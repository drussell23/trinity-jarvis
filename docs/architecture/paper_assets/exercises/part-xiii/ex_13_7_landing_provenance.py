"""Exercise 13.7 — landing provenance: which candidate landed, proven from git, labelled once (§93.10).

Reimplement the proof and the labelling pass of
``backend/core/ouroboros/governance/observability/landing_provenance.py`` with the signature
stripper of ``change_engine.py`` (jarvis 9d0399add4). Git is replaced by ``GitFile`` records, the
corpus by an in-memory index, and the signed ledger by the ``latest`` dict; ``label_id`` and
``labeled_at`` (a uuid and a clock) are left out of the payloads. The chain and MAC of the ledger
are Exercise 2.6. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xiii -k ex_13_7
Use only the standard library.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCHEMA_VERSION = "landing_provenance.1"     # landing_provenance.py:81
EVENT_TYPE = "landing_provenance"           # :82
OP_ID_TRAILER = "Op-ID"                     # auto_committer.py:93


def op_of(body: str) -> str:
    """The op a commit names (``_op_of``, landing_provenance.py:173-176): the first match of
    ``^Op-ID:\\s*(\\S+)\\s*$`` in MULTILINE mode, group 1, or "". Use exactly this pattern."""
    raise NotImplementedError


def strip_signature(content: str, op_id: str) -> Optional[str]:
    """The exact inverse of the signature injector for ONE op (``strip_ouroboros_signature``,
    change_engine.py:412-446).

    Empty op_id: return content. Split on "\\n". A hit is an index i where line i matches
    ``^(?:#|//) \\[Ouroboros\\] Modified by Ouroboros \\(op=<op_id[:12], escaped>\\) at .+$``,
    i + 2 < number of lines, line i+1 matches ``^(?:#|//) Reason: `` and line i+2 is "".
    No hit: return content unchanged. More than one: None. One: delete lines i..i+2 and join.
    O(length of content).
    """
    raise NotImplementedError


def surviving(at_ref: Optional[str], before: Optional[str]) -> bool:
    """Is the change still there (``_surviving``, :223-230)? ``at_ref`` is the file's blob id at
    the promotion target (None: absent there), ``before`` its blob id at the commit's parent
    (None: the commit added it). Absent at the target: False. Added: True. Otherwise True iff the
    stripped ids differ."""
    raise NotImplementedError


@dataclass(frozen=True)
class GitFile:
    """One file the commit added or modified (``diff-tree --diff-filter=AM``): its content at the
    commit (None: ``git show`` failed), and the two blob ids ``surviving`` compares."""

    path: str
    content: Optional[str]
    at_ref: Optional[str]
    before: Optional[str]


@dataclass(frozen=True)
class LandedFile:
    path: str
    blob_sha256: str
    surviving: bool


@dataclass(frozen=True)
class LandedCommit:
    sha: str
    op_id: str
    files: Tuple[LandedFile, ...]
    ambiguous: Tuple[str, ...] = ()
    committed_at: float = 0.0


def prove_commit(sha: str, body: str, committed_at: float, files: Sequence[GitFile]) -> Optional[LandedCommit]:
    """One iteration of ``landed_commits`` (:179-220). None when the body names no op.

    For each file in order: content None is skipped silently; a None from ``strip_signature``
    puts the path in ``ambiguous``; otherwise append
    ``LandedFile(path, sha256(stripped.encode()).hexdigest(), surviving(at_ref, before))``.
    ``committed_at`` is stored as ``float(committed_at or 0)``.
    """
    raise NotImplementedError


@dataclass
class LabelReport:
    commits: int = 0
    proven: int = 0
    labels_written: int = 0
    unchanged: int = 0
    unproven: Dict[str, str] = field(default_factory=dict)   # sha[:12] -> reason


def label_pass(commits: Sequence[LandedCommit], index: Dict[Tuple[str, str], List[str]],
               latest: Dict[str, Dict[str, Any]], ref: str) -> Tuple[List[Dict[str, Any]], LabelReport]:
    """The loop of ``label_landings`` (:407-444). Returns the payloads appended, in order.

    ``index`` maps ``(op_id, candidate_hash)`` to corpus event ids; ``latest`` maps an event id to
    its latest verified label, and is UPDATED in place as labels are written.

    For each commit: its matches are ``[(f, eid) for f in c.files for eid in index.get((c.op_id,
    f.blob_sha256), [])]``. No match: record ``unproven[c.sha[:12]]`` as
    ``"ambiguous_signature"`` if the commit has ambiguous paths and no proven files, else
    ``"no_hash_match"`` if any index key has this op, else ``"no_rows"``; move on. Otherwise
    ``proven += 1`` and, for each match in order: if ``latest[eid]`` exists with the same
    ``commit_sha`` and the same ``surviving``, count it ``unchanged``; else write the payload
    ``{"schema_version", "event_type", "subject_event_id": eid, "op_id", "candidate_hash",
    "commit_sha", "file_path", "landing_ref": ref, "landed": True, "surviving", "committed_at"}``,
    set ``latest[eid]`` to it, and count it in ``labels_written``. ``commits`` is len(commits).
    """
    raise NotImplementedError
