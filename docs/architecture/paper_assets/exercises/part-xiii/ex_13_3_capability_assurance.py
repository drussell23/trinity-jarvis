"""Exercise 13.3 — capability assurance: the runtime verdict and the attestation registry (§93.12).

Reimplement two pieces of ``backend/core/ouroboros/governance/capability_assurance.py`` (jarvis
9d0399add4) as pure code: ``generation_verdict`` is ``assert_generation_capability`` (:586-773) with
every fact it looks up passed in, and ``Attestation`` is the declare / redeem / revoke registry
(:302-421) as an object. Free-text reasons become short codes, and stored details are left out.
Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xiii -k ex_13_3
Use only the standard library.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

RECOVERABLE = "recoverable"                  # capability_assurance.py:93
FATAL = "fatal"                              # :95
FULL_AND_DIFF = "full_content_and_diff"      # the schema capability of a diff-capable model
DEFAULT_REGISTRY_MAX = 512                   # _DEFAULT_DEGRADED_REGISTRY_MAX, :69

# Verdict codes, one per return statement of assert_generation_capability:
#   multi_file        :637-641  ok    len(target_files) != 1
#   flag_off          :642-646  ok    the diff schema flag is off
#   caller_resolved   :654-663  ok    capability is not FULL_AND_DIFF, but a diff is in play
#   admission_missing :669-680  FAIL  capability is not FULL_AND_DIFF, no diff, ctx.telemetry is None
#   not_diff_capable  :681-684  ok    capability is not FULL_AND_DIFF, no diff, telemetry present
#   creation          :722-728  ok    the target does not exist yet
#   diff_in_play      :730-733  ok
#   execution_drift   :735-764  FAIL  everything promised a diff, and the decision is full content
# Attestation codes: all_redeemed, attestation_drift.


@dataclass(frozen=True)
class Verdict:
    """``CapabilityVerdict`` (:109-165) with a code instead of a reason, plus the attestation's
    pending capabilities."""

    ok: bool
    code: str
    checks: Dict[str, bool] = field(default_factory=dict)
    enforceable: bool = False
    severity: str = RECOVERABLE
    pending: Tuple[str, ...] = ()

    @property
    def is_fatal(self) -> bool:
        """May this failure end the op? Not ok, AND enforceable, AND severity FATAL (:139-150)."""
        raise NotImplementedError

    @property
    def degraded_but_usable(self) -> bool:
        """Not ok and severity RECOVERABLE (:152-155)."""
        raise NotImplementedError


def generation_verdict(*, n_files: int, flag_on: bool, telemetry_present: bool, capability: str,
                       diff_in_play: bool, creation: Optional[bool], sanctioned: bool) -> Verdict:
    """Is this op about to be asked for the schema it was promised?

    Inputs: ``n_files = len(ctx.target_files)``; ``flag_on`` = single_file_diff_schema_enabled();
    ``telemetry_present`` = ctx.telemetry is not None; ``capability`` = _ctx_schema_capability(ctx);
    ``diff_in_play`` = single_file_diff_requested(ctx, ...); ``creation`` = target_is_creation(...)
    (True, False, or None when unknown); ``sanctioned`` = the op carries a signed-goal pointer.

    Every verdict carries ``enforceable = sanctioned`` and the checks
    ``{"diff_schema_flag": flag_on, "telemetry_present": ..., "single_file_scope": n_files == 1}``.
    Apply the rules in the order of the table above. Only when the capability is FULL_AND_DIFF and
    the function gets as far as asking about creation does it add
    ``checks["target_exists"] = (creation is False)``. ``admission_missing`` is RECOVERABLE and
    ``execution_drift`` is FATAL; every ok verdict has severity RECOVERABLE. O(1).
    """
    raise NotImplementedError


class Attestation:
    """Who armed a capability for an op, and did anyone use it (:302-421).

    Op ids and capability names are normalised with ``str(x or "").strip()``; a call with either
    one blank does nothing. Per op, each capability has one state: ``declared``, ``redeemed``,
    ``revoked`` or ``undeclared_use``. Ops are kept in an OrderedDict in least-recently-touched
    order: every declare, redeem and revoke moves the op to the end.
    """

    def __init__(self, max_ops: int = DEFAULT_REGISTRY_MAX) -> None:
        self.max_ops = max_ops
        self._ops: "OrderedDict[str, Dict[str, str]]" = OrderedDict()

    def declare(self, op_id: str, capability: str, detail: str = "") -> None:
        """Set the state to ``declared`` only if the capability has no state yet. Then move the op
        to the end and, while more than ``max_ops`` ops are held, evict the oldest op whole.
        O(1) amortised."""
        raise NotImplementedError

    def redeem(self, op_id: str, capability: str, detail: str = "") -> None:
        """No state yet: ``undeclared_use``. ``declared`` becomes ``redeemed``. Every other state is
        unchanged. Move the op to the end. No eviction here. O(1)."""
        raise NotImplementedError

    def revoke(self, op_id: str, capability: str, reason: str) -> None:
        """The state becomes ``revoked`` whatever it was. Move the op to the end. No eviction. O(1)."""
        raise NotImplementedError

    def state(self, op_id: str, capability: str) -> Optional[str]:
        """The capability's state for the op, or None."""
        raise NotImplementedError

    def ops(self) -> List[str]:
        """Op ids held, least recently touched first."""
        raise NotImplementedError

    def __len__(self) -> int:
        raise NotImplementedError

    def unredeemed(self, op_id: str) -> Tuple[str, ...]:
        """The op's capabilities still ``declared``, sorted. () for an unknown op."""
        raise NotImplementedError

    def attest(self, op_id: str, *, enforced: bool = False) -> Verdict:
        """``attest_execution`` (:391-421). Nothing pending: ``Verdict(True, "all_redeemed")``.
        Otherwise ``Verdict(False, "attestation_drift", {}, enforceable=enforced,
        severity=FATAL if enforced else RECOVERABLE, pending=<the unredeemed tuple>)``."""
        raise NotImplementedError
