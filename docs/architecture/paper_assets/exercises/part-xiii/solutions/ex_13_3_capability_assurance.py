"""Reference solution for Exercise 13.3."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

RECOVERABLE = "recoverable"
FATAL = "fatal"
FULL_AND_DIFF = "full_content_and_diff"
DEFAULT_REGISTRY_MAX = 512


@dataclass(frozen=True)
class Verdict:
    ok: bool
    code: str
    checks: Dict[str, bool] = field(default_factory=dict)
    enforceable: bool = False
    severity: str = RECOVERABLE
    pending: Tuple[str, ...] = ()

    @property
    def is_fatal(self) -> bool:
        # Two different questions, and both must say yes: whose work is this, and can it
        # still produce a candidate at all.
        return (not self.ok) and self.enforceable and self.severity == FATAL

    @property
    def degraded_but_usable(self) -> bool:
        return (not self.ok) and self.severity == RECOVERABLE


def generation_verdict(*, n_files: int, flag_on: bool, telemetry_present: bool, capability: str,
                       diff_in_play: bool, creation: Optional[bool], sanctioned: bool) -> Verdict:
    checks = {"diff_schema_flag": flag_on, "telemetry_present": telemetry_present,
              "single_file_scope": n_files == 1}

    def v(ok: bool, code: str, severity: str = RECOVERABLE) -> Verdict:
        return Verdict(ok, code, dict(checks), enforceable=sanctioned, severity=severity)

    # Correct outcomes, not degradation.
    if n_files != 1:
        return v(True, "multi_file")
    if not flag_on:
        return v(True, "flag_off")
    if capability != FULL_AND_DIFF:
        if diff_in_play:
            return v(True, "caller_resolved")
        if not telemetry_present:
            # Nobody asked the model: a missing routing admission. Usable, so RECOVERABLE.
            return v(False, "admission_missing", RECOVERABLE)
        return v(True, "not_diff_capable")
    # Only this path asks whether the target exists, so only it carries the check.
    checks["target_exists"] = creation is False
    if creation is True:
        return v(True, "creation")
    if diff_in_play:
        return v(True, "diff_in_play")
    # Flag on, diff-capable model, one existing (or unknown) file, and still full content.
    return v(False, "execution_drift", FATAL)


def _norm(x: object) -> str:
    return str(x or "").strip()


class Attestation:
    def __init__(self, max_ops: int = DEFAULT_REGISTRY_MAX) -> None:
        self.max_ops = max_ops
        self._ops: "OrderedDict[str, Dict[str, str]]" = OrderedDict()

    def declare(self, op_id: str, capability: str, detail: str = "") -> None:
        oid, cap = _norm(op_id), _norm(capability)
        if not oid or not cap:
            return
        caps = self._ops.setdefault(oid, {})
        caps.setdefault(cap, "declared")          # never overwrites a state already there
        self._ops.move_to_end(oid)
        # Only a declaration trims, and it evicts the least recently touched op whole.
        while len(self._ops) > self.max_ops:
            self._ops.popitem(last=False)

    def redeem(self, op_id: str, capability: str, detail: str = "") -> None:
        oid, cap = _norm(op_id), _norm(capability)
        if not oid or not cap:
            return
        caps = self._ops.setdefault(oid, {})
        state = caps.setdefault(cap, "undeclared_use")
        if state == "declared":
            caps[cap] = "redeemed"
        self._ops.move_to_end(oid)                  # no trim here: the registry can overshoot

    def revoke(self, op_id: str, capability: str, reason: str) -> None:
        oid, cap = _norm(op_id), _norm(capability)
        if not oid or not cap:
            return
        caps = self._ops.setdefault(oid, {})
        caps[cap] = "revoked"
        self._ops.move_to_end(oid)

    def state(self, op_id: str, capability: str) -> Optional[str]:
        return self._ops.get(_norm(op_id), {}).get(_norm(capability))

    def ops(self) -> List[str]:
        return list(self._ops)

    def __len__(self) -> int:
        return len(self._ops)

    def unredeemed(self, op_id: str) -> Tuple[str, ...]:
        caps = self._ops.get(_norm(op_id)) or {}
        return tuple(sorted(c for c, s in caps.items() if s == "declared"))

    def attest(self, op_id: str, *, enforced: bool = False) -> Verdict:
        pending = self.unredeemed(op_id)
        if not pending:
            # An op the registry never saw, or has evicted, also lands here.
            return Verdict(True, "all_redeemed")
        return Verdict(False, "attestation_drift", {}, enforceable=enforced,
                       severity=FATAL if enforced else RECOVERABLE, pending=pending)
