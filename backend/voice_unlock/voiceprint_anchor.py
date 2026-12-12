"""
voiceprint_anchor - the voiceprint ledger's head, anchored outside the ledger file.

WHY
---
The ledger is hash-chained (``voiceprint_ledger``): an edit in the middle
breaks the chain. An edit at the END does not: delete the last record (a
rollback, the newest evidence) and a valid shorter chain remains; rewrite the
whole file and a valid different one does. So the head -- the last record's
sequence and hash -- is signed by a Secure Enclave key and kept in the macOS
Keychain by the audio daemon binary (``jarvis-audiod anchor``,
``LedgerAnchor.swift``, which holds the protocol and the refusals). This
module asks the binary, and judges a ledger against what it says
(:func:`judge`).

EACH APPEND IS TWO-PHASE
------------------------
``intend(seq, hash)`` -- the record is signed BEFORE it exists -- then the
write and fsync, then ``confirm``. So a record on disk is always covered by a
signature, and a crash between the two phases is told apart from a deletion:

    ledger ends at the head                       anchored
    ledger ends at prev, head never confirmed     interrupted (anchored at prev)
    ledger ends short otherwise                   TRUNCATED      -> nothing used
    the record at the head's seq has another hash REWRITTEN      -> nothing used
    records past the head                         never signed   -> not used
    a ledger with records and no anchor           UNANCHORED     -> nothing used,
                                                  until the operator adopts it
    no anchor can be read                         UNAVAILABLE    -> nothing used

Failing closed is the point: a voiceprint whose history cannot be shown to be
the one written is not compared against.

BACKENDS
--------
``JARVIS_VOICEPRINT_ANCHOR``: ``keychain`` (the default on macOS: the daemon
binary, Secure Enclave + Keychain) or ``memory`` (a process-local record of
the calls, for tests -- it signs nothing and enforces nothing; the refusal
rules are tested in the Swift suite against the real protocol). Unset on a
host that is not a Mac: unavailable.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

logger = logging.getLogger("JARVIS.VoiceprintAnchor")

ANCHOR_ENV = "JARVIS_VOICEPRINT_ANCHOR"
BACKEND_KEYCHAIN = "keychain"
BACKEND_MEMORY = "memory"

#: Verdicts (:func:`judge`).
FRESH = "fresh"                    # no records, no anchor
ANCHORED = "anchored"
INTERRUPTED = "interrupted"        # an append was intended and never written
UNANCHORED_TAIL = "unanchored_tail"
TRUNCATED = "truncated"
REWRITTEN = "rewritten"
UNANCHORED = "unanchored"          # records, no anchor: the operator adopts
UNAVAILABLE = "unavailable"
TRUSTED = (FRESH, ANCHORED, INTERRUPTED)


class AnchorUnavailable(RuntimeError):
    """The anchor could not be read or written: nothing is trusted, nothing appended."""


class AnchorRefused(RuntimeError):
    """The anchor refused the operation (it does not follow the anchored head)."""


@dataclass(frozen=True)
class Head:
    seq: int
    hash: str


@dataclass(frozen=True)
class AnchorState:
    head: Head
    prev: Optional[Head]
    confirmed: bool
    generation: int
    backend: str

    @classmethod
    def from_json(cls, o: Dict[str, Any], backend: str) -> "AnchorState":
        h = o["head"]
        p = o.get("prev")
        return cls(head=Head(int(h["seq"]), str(h["hash"])),
                   prev=Head(int(p["seq"]), str(p["hash"])) if p else None,
                   confirmed=bool(o.get("confirmed")), generation=int(o.get("generation") or 0),
                   backend=backend)


@dataclass(frozen=True)
class Verdict:
    kind: str
    #: Records 1..trusted may be used.
    trusted: int
    reason: str
    state: Optional[AnchorState] = None

    @property
    def ok(self) -> bool:
        return self.kind in TRUSTED

    @property
    def appendable(self) -> bool:
        """May the writer append? Only onto a head that is the ledger's end."""
        return self.ok


def ledger_id(path: Any) -> str:
    """The anchor's key for a ledger file: its resolved path, hashed (the
    Keychain item names no path)."""
    return "voiceprint_ledger:" + hashlib.sha256(str(Path(path).resolve()).encode("utf-8")).hexdigest()[:32]


def judge(state: Optional[AnchorState], hashes: Sequence[str]) -> Verdict:
    """The verdict on a ledger whose records have line hashes *hashes*
    (record i+1 = hashes[i]) given the anchored *state*. Pure."""
    n = len(hashes)
    if state is None:
        if n == 0:
            return Verdict(FRESH, 0, "no records, no anchor")
        return Verdict(UNANCHORED, 0, f"{n} record(s) and no anchor: the operator reviews and adopts "
                                      "the ledger (`enroll_voiceprint anchor adopt`)")
    h = state.head
    if n >= h.seq >= 1:
        if hashes[h.seq - 1] != h.hash:
            return Verdict(REWRITTEN, 0, f"record {h.seq} is not the record that was anchored", state)
        if n == h.seq:
            return Verdict(ANCHORED, n, f"head {n} anchored ({'confirmed' if state.confirmed else 'written'})",
                           state)
        return Verdict(UNANCHORED_TAIL, h.seq, f"records {h.seq + 1}..{n} were never signed: not used, and "
                                               "nothing is appended until the operator reviews them", state)
    if not state.confirmed:
        p = state.prev
        at = p.seq if p is not None else 0
        if n == at and (p is None or (n >= 1 and hashes[p.seq - 1] == p.hash)):
            return Verdict(INTERRUPTED, n, f"record {h.seq} was intended and never written", state)
    return Verdict(TRUNCATED, 0, f"the ledger ends at record {n}; the anchored head is record {h.seq}", state)


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------


def backend_name() -> str:
    raw = (os.environ.get(ANCHOR_ENV) or "").strip().lower()
    if raw:
        return raw
    return BACKEND_KEYCHAIN if sys.platform == "darwin" else ""


class _Memory:
    """Process-local record of the calls (tests). Signs and enforces nothing."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: Dict[str, Dict[str, Any]] = {}

    def run(self, op: str, ledger: str, seq: Optional[int], digest: Optional[str]) -> Optional[Dict[str, Any]]:
        with self._lock:
            cur = self._states.get(ledger)
            if op == "read":
                return dict(cur) if cur else None
            head = {"seq": seq, "hash": digest}
            gen = (cur or {}).get("generation", 0) + 1
            if op == "intend":
                prev = cur["head"] if cur and cur["head"]["seq"] == (seq or 0) - 1 else (cur or {}).get("prev")
                new = {"head": head, "prev": prev, "confirmed": False, "generation": gen}
            elif op == "confirm":
                if not cur or cur["head"] != head:
                    raise AnchorRefused(f"record {seq} is not the intended head")
                new = {**cur, "confirmed": True, "generation": gen}
            else:                                                     # adopt
                new = {"head": head, "prev": None, "confirmed": True, "generation": gen}
            self._states[ledger] = new
            return dict(new)

    def reset(self) -> None:
        with self._lock:
            self._states.clear()


_MEMORY = _Memory()


def _run_binary(op: str, ledger: str, seq: Optional[int], digest: Optional[str]) -> Optional[Dict[str, Any]]:
    from backend.audio.mac_audio_daemon import daemon_binary

    exe = daemon_binary()
    if exe is None:
        raise AnchorUnavailable("jarvis-audiod is not built (swift build in JARVIS-Apple/JARVISKit): "
                                "the ledger's anchor cannot be read")
    argv = [str(exe), "anchor", op, "--ledger", ledger]
    if seq is not None:
        argv += ["--seq", str(seq), "--hash", str(digest)]
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=anchor_timeout_s())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AnchorUnavailable(f"jarvis-audiod anchor {op}: {type(exc).__name__}: {exc}") from exc
    try:
        reply = json.loads(out.stdout or "{}")
    except ValueError as exc:
        raise AnchorUnavailable(f"jarvis-audiod anchor {op}: unreadable reply") from exc
    if not reply.get("ok"):
        kind, why = str(reply.get("kind") or "error"), str(reply.get("error") or out.stderr.strip() or "-")
        if kind == "regression":
            raise AnchorRefused(why)
        raise AnchorUnavailable(f"{kind}: {why}")
    return reply.get("state")


def anchor_timeout_s() -> float:
    """Bound on one anchor operation (a Keychain read, an enclave signature,
    and -- after a rebuild of the binary -- the operator answering the
    Keychain's prompt)."""
    try:
        v = float((os.environ.get("JARVIS_VOICEPRINT_ANCHOR_TIMEOUT_S") or "").strip() or 120.0)
        return v if v > 0 else 120.0
    except ValueError:
        return 120.0


def _call(op: str, ledger: str, seq: Optional[int] = None, digest: Optional[str] = None) -> Optional[AnchorState]:
    name = backend_name()
    if name == BACKEND_MEMORY:
        raw = _MEMORY.run(op, ledger, seq, digest)
    elif name == BACKEND_KEYCHAIN:
        raw = _run_binary(op, ledger, seq, digest)
    else:
        raise AnchorUnavailable(f"no anchor on this host ({ANCHOR_ENV}={name or 'unset'}; the anchor is "
                                "the Mac's Secure Enclave and Keychain)")
    return AnchorState.from_json(raw, name) if raw else None


def read(ledger: str) -> Optional[AnchorState]:
    return _call("read", ledger)


def intend(ledger: str, seq: int, digest: str) -> AnchorState:
    st = _call("intend", ledger, seq, digest)
    assert st is not None
    return st


def confirm(ledger: str, seq: int, digest: str) -> AnchorState:
    st = _call("confirm", ledger, seq, digest)
    assert st is not None
    return st


def adopt(ledger: str, seq: int, digest: str) -> AnchorState:
    st = _call("adopt", ledger, seq, digest)
    assert st is not None
    return st


def verdict_for(path: Any, hashes: Sequence[str]) -> Verdict:
    """Read the anchor of the ledger at *path* and judge *hashes* against it.
    NEVER raises: an anchor that cannot be read is the UNAVAILABLE verdict."""
    try:
        return judge(read(ledger_id(path)), hashes)
    except (AnchorUnavailable, AnchorRefused) as exc:
        return Verdict(UNAVAILABLE, 0, str(exc))
    except Exception as exc:  # noqa: BLE001 -- an anchor we cannot read is never trust
        return Verdict(UNAVAILABLE, 0, f"{type(exc).__name__}: {exc}")


def reset_memory_anchor() -> None:
    """Tests: forget every memory anchor."""
    _MEMORY.reset()


__all__ = ["ANCHORED", "ANCHOR_ENV", "AnchorRefused", "AnchorState", "AnchorUnavailable", "BACKEND_KEYCHAIN",
           "BACKEND_MEMORY", "FRESH", "Head", "INTERRUPTED", "REWRITTEN", "TRUNCATED", "TRUSTED",
           "UNANCHORED", "UNANCHORED_TAIL", "UNAVAILABLE", "Verdict", "adopt", "backend_name", "confirm",
           "intend", "judge", "ledger_id", "read", "reset_memory_anchor", "verdict_for"]
