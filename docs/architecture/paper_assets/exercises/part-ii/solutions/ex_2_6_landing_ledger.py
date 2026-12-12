"""Reference solution for Exercise 2.6."""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

GENESIS_HASH = "0" * 64
CHAIN_FIELDS = ("op_id", "origin", "origin_class", "ingested_ts")
ENV_SECRET = "JARVIS_ROADMAP_READER_HMAC_SECRET"


def canonical(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def chain_hash(prev_hash: str, payload: Mapping[str, Any]) -> str:
    # The link hashes a PROJECTION: subject, landed, surviving ... are not in it. Only the MAC binds them.
    projected = {k: payload.get(k) for k in CHAIN_FIELDS}
    h = hashlib.sha256()
    h.update((prev_hash or GENESIS_HASH).encode("utf-8"))
    h.update(json.dumps(projected, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return h.hexdigest()


def mac(payload: Mapping[str, Any], secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), canonical(payload), hashlib.sha256).hexdigest()


def mac_valid(payload: Mapping[str, Any], received: Any, secret: Optional[str]) -> bool:
    if not secret or not isinstance(received, str) or not received.strip():
        return False
    try:
        return hmac.compare_digest(mac(payload, secret), received.strip())
    except (TypeError, ValueError):        # e.g. a non-ASCII str cannot be compared in constant time
        return False


def append(payload: Dict[str, Any], tip: str, secret: Optional[str]) -> Tuple[str, str]:
    if not secret:
        raise ValueError("no secret: an unsigned label is never written")
    record_hash = chain_hash(tip, payload)
    rec = {"payload": payload, "prev_hash": tip, "record_hash": record_hash, "mac": mac(payload, secret)}
    return json.dumps(rec, sort_keys=True, separators=(",", ":")), record_hash


class Report:
    def __init__(self) -> None:
        self.labels: Dict[str, Dict[str, Any]] = {}
        self.tip = GENESIS_HASH
        self.records = self.accepted = self.rejected_chain = self.rejected_mac = self.unreadable = 0
        self.head_missing = False

    @property
    def rejected(self) -> int:
        return self.rejected_chain + self.rejected_mac + self.unreadable


def read_verified(lines: Iterable[str], secret: Optional[str]) -> Report:
    report = Report()
    first = True
    for line in lines:
        if not line.strip():
            continue
        report.records += 1
        try:
            rec = json.loads(line)
            payload = rec["payload"]
            if not isinstance(payload, dict):
                raise TypeError("payload is not an object")
            subject = payload["subject_event_id"]
        except (ValueError, KeyError, TypeError):
            report.unreadable += 1
            first = False
            continue
        if first:
            report.head_missing = rec.get("prev_hash") != GENESIS_HASH
            first = False
        try:
            linked = (rec.get("prev_hash") == report.tip
                      and rec.get("record_hash") == chain_hash(report.tip, payload))
        except (TypeError, ValueError):
            linked = False
        if not linked:
            report.rejected_chain += 1
            continue                       # the tip stays on the last VERIFIED record
        if not mac_valid(payload, rec.get("mac"), secret):
            report.rejected_mac += 1
            continue
        report.tip = rec["record_hash"]
        report.accepted += 1
        report.labels[str(subject)] = payload   # latest verified label per subject wins
    return report
