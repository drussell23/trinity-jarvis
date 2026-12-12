"""Exercise 2.6 — the landing-label ledger: hash chain, HMAC and the verifying walk (§5.5, Key code 5).

When a commit O+V made lands, JARVIS appends one signed line per proven candidate to
``events/provenance/landing_labels.jsonl``; Reactor's trainer promotes a row to
``outcome=success, confidence=1.0`` only on a label it has re-verified. Writer:
``backend/core/ouroboros/governance/observability/landing_provenance.py`` (``_append`` :353,
``read_labels`` :315). Reader: ``reactor-core/reactor_core/training/landing_ledger.py``
(``chain_hash`` :81, ``mac`` :90, ``mac_valid`` :95, ``read_verified_labels`` :131). Implement both
sides here, byte-compatible with the real ones. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-ii -k ex_2_6
Use only the standard library.

What is left out: file I/O and locking (you are given and return lines), logging, and the
environment lookup of the secret (it is always passed in).
"""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

#: biometric_audit_ledger.GENESIS_HASH, the ``prev_hash`` of a ledger's first record.
GENESIS_HASH = "0" * 64
#: provenance_ledger._PAYLOAD_FIELDS: the ONLY payload fields the chain link hashes.
CHAIN_FIELDS = ("op_id", "origin", "origin_class", "ingested_ts")
#: The variable both sides read the secret from (never read here).
ENV_SECRET = "JARVIS_ROADMAP_READER_HMAC_SECRET"


def canonical(payload: Mapping[str, Any]) -> bytes:
    """What the MAC is computed over: ``json.dumps(payload, sort_keys=True, separators=(",", ":"),
    ensure_ascii=False)`` encoded as UTF-8."""
    raise NotImplementedError


def chain_hash(prev_hash: str, payload: Mapping[str, Any]) -> str:
    """The chain link: hex SHA-256 of ``(prev_hash or GENESIS_HASH)`` (UTF-8) followed by
    ``json.dumps({k: payload.get(k) for k in CHAIN_FIELDS}, separators=(",", ":"), sort_keys=True)``
    (UTF-8; note: default ``ensure_ascii``). Absent fields hash as null. No key is involved."""
    raise NotImplementedError


def mac(payload: Mapping[str, Any], secret: str) -> str:
    """Hex HMAC-SHA256 of ``canonical(payload)`` under ``secret`` (UTF-8)."""
    raise NotImplementedError


def mac_valid(payload: Mapping[str, Any], received: Any, secret: Optional[str]) -> bool:
    """False when ``secret`` is falsy, or ``received`` is not a non-blank string; else a constant-time
    comparison of ``mac(payload, secret)`` with ``received.strip()``. Never raises (a comparison that
    raises TypeError or ValueError is False)."""
    raise NotImplementedError


def append(payload: Dict[str, Any], tip: str, secret: Optional[str]) -> Tuple[str, str]:
    """The writer: one record chained to ``tip``. Returns ``(line, new_tip)`` where ``line`` is
    ``json.dumps({"payload", "prev_hash": tip, "record_hash", "mac"}, sort_keys=True,
    separators=(",", ":"))`` and ``new_tip`` its ``record_hash``. Raises ValueError without a secret:
    an unsigned label is never written."""
    raise NotImplementedError


class Report:
    """What a walk found. ``labels`` maps ``str(subject_event_id)`` to its latest VERIFIED payload."""

    def __init__(self) -> None:
        self.labels: Dict[str, Dict[str, Any]] = {}
        self.tip = GENESIS_HASH
        self.records = self.accepted = self.rejected_chain = self.rejected_mac = self.unreadable = 0
        self.head_missing = False

    @property
    def rejected(self) -> int:
        return self.rejected_chain + self.rejected_mac + self.unreadable


def read_verified(lines: Iterable[str], secret: Optional[str]) -> Report:
    """Reactor's walk (``landing_ledger.py:146-177``), one pass, O(total bytes). For each line:
      * blank (whitespace only): skipped, not counted. Otherwise ``records += 1``.
      * unreadable -- not JSON, or not an object with a ``payload`` that is a dict carrying
        ``subject_event_id``: ``unreadable += 1``, next line.
      * if the first counted line is readable, it sets ``head_missing = (prev_hash != GENESIS_HASH)``
        (an unreadable first line leaves ``head_missing`` False, whatever follows).
      * linked iff ``prev_hash == tip`` and ``record_hash == chain_hash(tip, payload)``; else
        ``rejected_chain += 1``.
      * then the MAC must be valid, else ``rejected_mac += 1``.
      * accepted: ``tip = record_hash``, ``accepted += 1``, ``labels[str(subject)] = payload``.
    A rejected record never advances the tip, so the next record must chain to the last VERIFIED
    one. Never raises.
    """
    raise NotImplementedError
