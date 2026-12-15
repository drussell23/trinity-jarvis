"""Gate 1: what a file is, told from its first bytes, and whether that may leave.

A file is text (UTF-8 with no NUL), a binary kind the policy ships, or refused:
a kind the policy refuses, a binary file of no declared kind, a file over the
size limit, a link that leaves the tree, another repository. The file's name is
never asked. A pickle written as text (protocols 0 and 1) has no leading bytes
to tell it by and is read by the text gates instead.
"""
from __future__ import annotations

import posixpath
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from scripts.public_export import policy as policy_file
from scripts.public_export import tree
from scripts.public_export.findings import Finding

GATE = "blobs"
TEXT = "text"
Signature = Tuple[str, int, bytes, bool]      #: kind, offset, bytes, whether a text file can be of it


def signatures(declared: Sequence[Dict[str, Any]]) -> List[Signature]:
    """The policy's ``{kind, offset, hex[, text]}`` entries."""
    try:
        return [(str(entry["kind"]), int(entry["offset"]), bytes.fromhex(str(entry["hex"])), bool(entry.get("text", False)))
                for entry in declared]
    except (KeyError, TypeError, ValueError) as exc:
        raise policy_file.PolicyError(f"a blob signature is not {{kind, offset, hex}}: {exc}") from exc


def kind_of(head: bytes, known: Sequence[Signature]) -> Optional[str]:
    """The first declared kind whose bytes stand at its offset in *head*."""
    for kind, offset, mark, _ in known:
        if head[offset:offset + len(mark)] == mark:
            return kind
    return None


def is_text(data: bytes) -> bool:
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


class Gate:
    """The policy's ``blobs`` section, ready to judge files."""

    def __init__(self, policy: Dict[str, Any]) -> None:
        declared = policy_file.section(policy, GATE, ("max_bytes", "refused", "shipped"))
        self.max_bytes = int(declared["max_bytes"])
        self.refused = signatures(declared["refused"])
        self.shipped = signatures(declared["shipped"])

    def kind(self, data: bytes) -> Tuple[str, bool]:
        """What *data* is and whether that kind may leave. Text is of a
        refused kind only where the policy says text can be (a key block);
        a note that happens to open with an archive's two letters is a note."""
        text = is_text(data)
        refused = kind_of(data, [known for known in self.refused if known[3] or not text])
        if refused:
            return refused, False
        if text:
            return TEXT, True
        shipped = kind_of(data, self.shipped)
        return (shipped, True) if shipped else ("unknown_binary", False)

    def link(self, entry: tree.Entry, target: bytes) -> Optional[Finding]:
        """A link may point only inside the tree it is in."""
        where = target.decode("utf-8", "replace")
        joined = posixpath.normpath(posixpath.join(posixpath.dirname(entry.path), where))
        if where.startswith(("/", "~")) or joined.startswith("..") or "\\" in where:
            return Finding(GATE, "link_leaves_tree", entry.path)
        return None

    def judge(self, entry: tree.Entry, size: int, data: Optional[bytes]) -> Tuple[str, Optional[Finding]]:
        """One entry's kind and what is wrong with it. *data* is ``None`` for
        a file over the limit, which is never read."""
        if entry.mode == "160000":
            return "repository", Finding(GATE, "nested_repository", entry.path)
        if size > self.max_bytes or data is None:
            return "oversize", Finding(GATE, "oversize", entry.path, note=f"{size} bytes, limit {self.max_bytes}")
        if entry.mode == "120000":
            return "link", self.link(entry, data)
        kind, leaves = self.kind(data)
        return kind, None if leaves else Finding(GATE, kind, entry.path, note=f"{size} bytes")


def read(repo: str, entries: Sequence[tree.Entry], max_bytes: int) -> Iterator[Tuple[tree.Entry, int, Optional[bytes]]]:
    """Each entry with its size and its bytes (``None`` when over *max_bytes*
    or another repository), one file in memory at a time."""
    files = [entry for entry in entries if entry.mode != "160000"]
    sized = tree.sizes(repo, sorted({entry.blob for entry in files}))
    small = [entry for entry in files if sized[entry.blob] <= max_bytes]
    for entry, (_, data) in zip(small, tree.contents(repo, [entry.blob for entry in small])):
        yield entry, sized[entry.blob], data
    for entry in entries:
        if entry.mode == "160000" or sized[entry.blob] > max_bytes:
            yield entry, sized.get(entry.blob, 0), None
