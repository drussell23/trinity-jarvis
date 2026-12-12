"""Invariant: a voiceprint is written by ONE mutation pipeline
(``backend/voice_unlock/adaptive_enrollment.py``) and nowhere else.

AST scan of every tracked and untracked Python file outside the test trees:

* a call to ``update_speaker_embedding`` (the profile store's voiceprint
  write) appears only in the pipeline;
* SQL that writes ``speaker_profiles.voiceprint_embedding`` appears only in
  the profile store's own ``update_speaker_embedding`` and in the replication
  functions listed below (they copy rows between the local and cloud stores:
  replicas the verifier never reads -- it scores against the voiceprint
  ledger's projection, and a replica that disagrees with the ledger is
  reported and ignored, ``SpeakerVerificationService._project_voiceprints``);
* a voiceprint-ledger append (``.append(EVENT_*, ...)``) or ledger
  ``.rollback(...)`` is made only by the pipeline (and the ledger itself);
* ``persist_evolution`` (the passive sentry's direct write) no longer exists.

A new writer fails this test; the fix is to submit to the pipeline.
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import Iterator, List, Tuple

REPO = Path(__file__).resolve().parents[2]
PIPELINE = "backend/voice_unlock/adaptive_enrollment.py"
LEDGER = "backend/voice_unlock/voiceprint_ledger.py"

SQL_WRITE = re.compile(
    r"(UPDATE\s+speaker_profiles\b[\s\S]*\bvoiceprint_embedding\b"
    r"|INSERT\s+(OR\s+\w+\s+)?INTO\s+speaker_profiles\b[\s\S]*\bvoiceprint_embedding\b"
    r"|\bvoiceprint_embedding\s*=\s*(\?|%s|\$\d|EXCLUDED|excluded|\())", re.I)

#: (file, enclosing function) allowed to hold voiceprint-writing SQL, and why.
SQL_ALLOWED = {
    ("backend/intelligence/learning_database.py", "update_speaker_embedding"):
        "the profile store's write, called only by the pipeline (write_profile_store)",
    ("backend/intelligence/hybrid_database_sync.py", "_bootstrap_voice_profiles_impl"):
        "replica: cloud rows copied into the local cache",
    ("backend/intelligence/hybrid_database_sync.py", "_sync_batch_to_cloudsql"):
        "replica: local rows copied to the cloud",
    ("backend/voice_unlock/voice_profile_startup_service.py", "sync_to_db"):
        "replica: cloud rows copied into the local store at startup",
}


def _python_files() -> List[str]:
    def ls(*extra: str) -> List[str]:
        out = subprocess.run(["git", "-C", str(REPO), "ls-files", *extra, "*.py"],
                             capture_output=True, text=True, check=True).stdout
        return out.split()
    files = set(ls()) | set(ls("--others", "--exclude-standard"))
    return sorted(f for f in files
                  if not f.startswith("tests/") and "/tests/" not in f and (REPO / f).exists())


#: A file can only write a voiceprint if it names one of these; the rest are
#: not parsed (the tree holds thousands of modules).
_MARKERS = ("voiceprint_embedding", "update_speaker_embedding", "persist_evolution", "EVENT_",
            ".rollback(")
_FOUND: List[Tuple[str, str, int, str, str]] = []


def _scan() -> List[Tuple[str, str, int, str, str]]:
    if not _FOUND:
        _FOUND.extend(_walk())
    return _FOUND


def _walk() -> Iterator[Tuple[str, str, int, str, str]]:
    """(kind, file, line, enclosing function, detail) for every voiceprint write."""
    for rel in _python_files():
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        if not any(m in text for m in _MARKERS):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node

        def enclosing(n: ast.AST) -> str:
            while n in parents:
                n = parents[n]
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    return n.name
            return "<module>"

        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and SQL_WRITE.search(n.value):
                yield "sql", rel, n.lineno, enclosing(n), ""
            elif isinstance(n, ast.JoinedStr):
                text = "".join(v.value for v in n.values
                               if isinstance(v, ast.Constant) and isinstance(v.value, str))
                if SQL_WRITE.search(text):
                    yield "sql", rel, n.lineno, enclosing(n), "f-string"
            elif isinstance(n, ast.Call):
                f = n.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                if name in ("update_speaker_embedding", "persist_evolution"):
                    yield "call", rel, n.lineno, enclosing(n), name
                elif name == "append" and n.args:
                    a0 = n.args[0]
                    ev = a0.id if isinstance(a0, ast.Name) else a0.attr if isinstance(a0, ast.Attribute) else ""
                    if ev.startswith("EVENT_"):
                        yield "ledger", rel, n.lineno, enclosing(n), ev
                elif name == "rollback" and isinstance(f, ast.Attribute) and \
                        {"reason", "by"} <= {k.arg for k in n.keywords}:
                    yield "ledger", rel, n.lineno, enclosing(n), "rollback"


def test_no_voiceprint_is_written_outside_the_pipeline():
    rogue = []
    for kind, rel, line, fn, detail in _scan():
        if kind == "call" and rel == PIPELINE and detail == "update_speaker_embedding" \
                and fn == "write_profile_store":
            continue
        if kind == "ledger" and rel in (PIPELINE, LEDGER):
            continue
        if kind == "sql" and (rel, fn) in SQL_ALLOWED:
            continue
        rogue.append(f"{rel}:{line} in {fn}(): {kind} {detail}".rstrip())
    assert not rogue, ("voiceprint written outside the mutation pipeline "
                       "(submit to backend/voice_unlock/adaptive_enrollment instead):\n  "
                       + "\n  ".join(rogue))


def test_the_scan_sees_the_sanctioned_writers():
    """Guards the guard: if the scan stopped finding the one sanctioned write,
    it would pass vacuously."""
    found = {(k, r, f) for k, r, _l, f, _d in _scan()}
    assert ("call", PIPELINE, "write_profile_store") in found
    assert ("sql", "backend/intelligence/learning_database.py", "update_speaker_embedding") in found
    assert any(k == "ledger" and r == PIPELINE for k, r, _f in found)


def test_the_scan_catches_a_rogue_writer(tmp_path):
    src = ('async def f(db, cur, book):\n'
           '    await db.update_speaker_embedding(speaker_id=1, embedding=b"", confidence=1)\n'
           '    await cur.execute("UPDATE speaker_profiles SET voiceprint_embedding = ? WHERE x")\n'
           '    book.append(EVENT_ACE, speaker="a", channel="b", embedding=[1.0])\n')
    tree = ast.parse(src)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert any(getattr(c.func, "attr", "") == "update_speaker_embedding" for c in calls)
    assert any(isinstance(n, ast.Constant) and isinstance(n.value, str) and SQL_WRITE.search(n.value)
               for n in ast.walk(tree))


def test_the_sentrys_direct_write_is_gone():
    from backend.core.ouroboros.governance.comms.duplex import biometric_evolution as be

    assert not hasattr(be, "persist_evolution")
