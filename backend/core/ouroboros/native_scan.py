"""Rust read-and-hash for the Oracle's change sweep.

``jarvis_rust_core`` was retired once because modules concluded Rust was
available from a successful import while a Python stub answered. So a successful
import proves nothing here: the function has to exist and reproduce Python's
digests on a real file before the sweep uses it. Anything else means Python, and
the reason is logged.

``JARVIS_ORACLE_NATIVE_SCAN_ENABLED=0`` forces Python.
"""
from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

HashFiles = Callable[[List[str]], List[Optional[str]]]

_CHUNK_FILES = 256
_PROBE = b"a\r\nb\rc\xc3\xa9\n\xef\xbb\xbf"

_loaded: Optional[Tuple[Optional[HashFiles], str]] = None
_files_hashed = 0


def _probe(hash_files: HashFiles) -> Optional[str]:
    """Why ``hash_files`` can't be trusted, or None if it can."""
    with tempfile.TemporaryDirectory() as tmp:
        good = os.path.join(tmp, "probe.py")
        bad = os.path.join(tmp, "invalid.py")
        Path(good).write_bytes(_PROBE)
        Path(bad).write_bytes(b"\xff")
        missing = os.path.join(tmp, "missing.py")
        want = hashlib.md5(
            Path(good).read_text(encoding="utf-8").encode()
        ).hexdigest()
        got = hash_files([good, bad, missing])
    if list(got) != [want, None, None]:
        return f"self-test returned {got!r}, expected {[want, None, None]!r}"
    return None


def _load() -> Tuple[Optional[HashFiles], str]:
    raw = os.environ.get("JARVIS_ORACLE_NATIVE_SCAN_ENABLED", "true")
    if raw.strip().lower() in ("0", "false", "no", "off"):
        return None, "disabled by JARVIS_ORACLE_NATIVE_SCAN_ENABLED"
    try:
        import jarvis_rust_core
    except ImportError as exc:
        return None, f"jarvis_rust_core not installed ({exc})"
    hash_files = getattr(jarvis_rust_core, "hash_source_files", None)
    if not callable(hash_files):
        return None, "jarvis_rust_core has no hash_source_files"
    try:
        problem = _probe(hash_files)
    except Exception as exc:  # noqa: BLE001
        problem = f"self-test raised {exc!r}"
    if problem:
        return None, problem
    return hash_files, "self-test passed"


def get_hash_files() -> Optional[HashFiles]:
    """The verified Rust hasher, or None. Blocking, so call it off the loop."""
    global _loaded
    if _loaded is None:
        _loaded = _load()
        logger.info(
            "[Oracle.sweep] file digests via %s: %s",
            "Rust" if _loaded[0] else "Python", _loaded[1],
        )
    return _loaded[0]


def files_hashed() -> int:
    """Files this process actually hashed in Rust, as evidence it ran."""
    return _files_hashed


def reset_for_tests() -> None:
    global _loaded, _files_hashed
    _loaded = None
    _files_hashed = 0


class ChunkedDigests:
    """Digests for a sweep's files, fetched one chunk at a time."""

    def __init__(self, hash_files: HashFiles, paths: Sequence[Path]) -> None:
        self._hash_files = hash_files
        self._paths = paths
        self._next = 0
        self._digests: Dict[Path, Optional[str]] = {}

    def fetch_next(self) -> None:
        """Hash the next chunk. Blocking, so call it off the loop."""
        global _files_hashed
        chunk = self._paths[self._next:self._next + _CHUNK_FILES]
        self._next += len(chunk)
        digests = self._hash_files([str(p) for p in chunk])
        if len(digests) != len(chunk):
            raise RuntimeError(
                f"{len(digests)} digests for {len(chunk)} files"
            )
        self._digests = dict(zip(chunk, digests))
        _files_hashed += len(chunk)

    def needs_fetch(self, path: Path) -> bool:
        return path not in self._digests

    def pop(self, path: Path) -> Optional[str]:
        return self._digests.pop(path, None)
