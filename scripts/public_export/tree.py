"""A tree's files read from git itself: what is tracked, not what lies on disk.

The same reader serves a commit (what an export would hold) and the index (what
the next commit would hold), in a checkout or a bare repository.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Dict, Iterator, List, Sequence, Tuple

FILE_MODES = ("100644", "100755")


@dataclass(frozen=True)
class Entry:
    path: str
    mode: str            #: git's own: 100644/100755 a file, 120000 a link, 160000 another repository
    blob: str


def _git(repo: str, *args: str) -> bytes:
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True).stdout


def _entries(listing: bytes, blob_at: int) -> List[Entry]:
    found = []
    for record in filter(None, listing.split(b"\0")):
        meta, _, path = record.partition(b"\t")
        parts = meta.split()
        found.append(Entry(path.decode("utf-8", "surrogateescape"), parts[0].decode(), parts[blob_at].decode()))
    return found


def commit_of(repo: str, ref: str) -> str:
    """The full commit *ref* names. Raises when it names none."""
    return _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


def at_commit(repo: str, ref: str) -> List[Entry]:
    """Every entry of the tree at *ref*."""
    return _entries(_git(repo, "ls-tree", "-r", "-z", ref), 2)


def in_index(repo: str) -> List[Entry]:
    """Every entry staged for the next commit."""
    return _entries(_git(repo, "ls-files", "-s", "-z"), 1)


def sizes(repo: str, blobs: Sequence[str]) -> Dict[str, int]:
    """Each blob's size, asked without reading one."""
    asked = "".join(f"{blob}\n" for blob in blobs).encode()
    told = subprocess.run(["git", "-C", repo, "cat-file", "--batch-check=%(objectname) %(objectsize)"],
                          input=asked, check=True, capture_output=True).stdout
    return {name: int(size) for name, size in (line.split() for line in told.decode().splitlines())}


def contents(repo: str, blobs: Sequence[str]) -> Iterator[Tuple[str, bytes]]:
    """Each blob's bytes in the order asked, through one git process. One is
    asked and read before the next is asked, so neither pipe can fill."""
    reader = subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        for blob in blobs:
            reader.stdin.write(f"{blob}\n".encode())
            reader.stdin.flush()
            header = reader.stdout.readline().split()
            if len(header) != 3:
                raise LookupError(f"git has no object {blob}")
            data = reader.stdout.read(int(header[2]))
            reader.stdout.read(1)                # the newline git writes after each object
            yield blob, data
    finally:
        reader.stdin.close()
        reader.stdout.close()
        reader.wait()
