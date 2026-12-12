"""Reference solution for Exercise 13.7."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCHEMA_VERSION = "landing_provenance.1"
EVENT_TYPE = "landing_provenance"
OP_ID_TRAILER = "Op-ID"


def op_of(body: str) -> str:
    # Line-anchored, but \s* after the colon may cross a newline, exactly as the real regex does.
    mt = re.search(rf"^{re.escape(OP_ID_TRAILER)}:\s*(\S+)\s*$", body or "", re.M)
    return mt.group(1) if mt else ""


def strip_signature(content: str, op_id: str) -> Optional[str]:
    if not op_id:
        return content
    lines = content.split("\n")
    header = re.compile(r"^(?:#|//) \[Ouroboros\] Modified by Ouroboros \(op="
                        + re.escape(op_id[:12]) + r"\) at .+$")
    hits = [i for i, line in enumerate(lines)
            if header.match(line) and i + 2 < len(lines)
            and re.match(r"^(?:#|//) Reason: ", lines[i + 1]) and lines[i + 2] == ""]
    if not hits:
        return content          # signatures were off: the blob is the candidate as written
    if len(hits) > 1:
        return None             # ambiguity is reported, never guessed
    del lines[hits[0]:hits[0] + 3]
    return "\n".join(lines)


def surviving(at_ref: Optional[str], before: Optional[str]) -> bool:
    if at_ref is None:
        return False            # the file is gone at the target
    return before is None or at_ref.strip() != before.strip()


@dataclass(frozen=True)
class GitFile:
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
    op = op_of(body)
    if not op:
        return None
    proven: List[LandedFile] = []
    ambiguous: List[str] = []
    for f in files:
        if f.content is None:
            continue            # unreadable blob: dropped, not ambiguous
        stripped = strip_signature(f.content, op)
        if stripped is None:
            ambiguous.append(f.path)
            continue
        proven.append(LandedFile(f.path, hashlib.sha256(stripped.encode()).hexdigest(),
                                 surviving(f.at_ref, f.before)))
    return LandedCommit(sha, op, tuple(proven), tuple(ambiguous), float(committed_at or 0))


@dataclass
class LabelReport:
    commits: int = 0
    proven: int = 0
    labels_written: int = 0
    unchanged: int = 0
    unproven: Dict[str, str] = field(default_factory=dict)


def label_pass(commits: Sequence[LandedCommit], index: Dict[Tuple[str, str], List[str]],
               latest: Dict[str, Dict[str, Any]], ref: str) -> Tuple[List[Dict[str, Any]], LabelReport]:
    report = LabelReport(commits=len(commits))
    written: List[Dict[str, Any]] = []
    for c in commits:
        matches = [(f, eid) for f in c.files for eid in index.get((c.op_id, f.blob_sha256), [])]
        if not matches:
            op_rows = any(k[0] == c.op_id for k in index)
            report.unproven[c.sha[:12]] = (
                "ambiguous_signature" if c.ambiguous and not c.files
                else ("no_hash_match" if op_rows else "no_rows"))
            continue
        report.proven += 1
        for f, eid in matches:
            prior = latest.get(eid)
            # Change-only: a label is written when the subject's commit or surviving flag moves.
            if prior and prior.get("commit_sha") == c.sha and prior.get("surviving") == f.surviving:
                report.unchanged += 1
                continue
            payload = {"schema_version": SCHEMA_VERSION, "event_type": EVENT_TYPE,
                       "subject_event_id": eid, "op_id": c.op_id, "candidate_hash": f.blob_sha256,
                       "commit_sha": c.sha, "file_path": f.path, "landing_ref": ref,
                       "landed": True, "surviving": f.surviving, "committed_at": c.committed_at}
            written.append(payload)
            latest[eid] = payload   # the next match sees this label, within the same pass
            report.labels_written += 1
    return written, report
