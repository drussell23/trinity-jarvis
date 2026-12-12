"""Exercise 8.5 — reference solution. Cancel from the REPL (Refinement 16) (§52.9, §52.13).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_5
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

NOTHING_OF_YOURS = "nothing of yours is running — autonomous work keeps going"
FOUND_SUFFIX = " — will take effect at next phase boundary"
FOUND_SUFFIX_IMMEDIATE = (" — Class D recorded; will take effect at next phase boundary "
                          "(Slice 1 observability only)")


class LoopService:
    def __init__(self) -> None:
        self._active: Dict[str, None] = {}      # an ordered set
        self._operator_ring: List[str] = []
        self._cancel_requested: set = set()     # never pruned, as in the real service

    def start(self, op_id: str, operator: bool = False) -> None:
        self._active[op_id] = None
        if operator:
            self._operator_ring.append(op_id)

    def finish(self, op_id: str) -> None:
        self._active.pop(op_id, None)

    def request_cancel(self, op_id: str) -> bool:
        # A prefix, not an id: "" or "op-" matches every active op.
        matched = [k for k in self._active if k.startswith(op_id)]
        if not matched:
            return False
        self._cancel_requested.update(matched)
        return True

    def request_cancel_all(self) -> List[str]:
        newly = sorted(op for op in self._active if op not in self._cancel_requested)
        self._cancel_requested.update(newly)
        return newly

    def is_cancel_requested(self, op_id: str) -> bool:
        return op_id in self._cancel_requested

    def operator_ops_active(self) -> List[str]:
        seen, out = set(), []
        for op in reversed(self._operator_ring):
            if op in self._active and op not in seen:
                seen.add(op)
                out.append(op)
        return out

    def cancel_set_size(self) -> int:
        return len(self._cancel_requested)


class TokenRegistry:
    def __init__(self) -> None:
        self._tokens: Dict[str, bool] = {}

    def get_or_create(self, op_id: str) -> None:
        self._tokens.setdefault(op_id, False)

    def discard(self, op_id: str) -> None:
        self._tokens.pop(op_id, None)

    def find_by_prefix(self, prefix: str) -> Optional[str]:
        # Unique or nothing: the opposite policy to request_cancel, which takes every match.
        matches = [op for op in self._tokens if op.startswith(prefix)]
        return matches[0] if len(matches) == 1 else None

    def set_cancelled(self, op_id: str) -> None:
        if op_id in self._tokens:
            self._tokens[op_id] = True

    def is_cancelled(self, op_id: str) -> bool:
        return self._tokens.get(op_id, False)


def handle_cancel(gls: LoopService, arg: str, immediate: bool = False) -> Tuple[str, Optional[str]]:
    op_id = arg
    if not str(op_id or "").strip():
        mine = gls.operator_ops_active()
        if not mine:
            return NOTHING_OF_YOURS, None
        op_id = mine[0]
    if gls.request_cancel(op_id):
        msg = f"Cancel requested for {op_id}" + (FOUND_SUFFIX_IMMEDIATE if immediate else FOUND_SUFFIX)
        return msg, (op_id if immediate else None)
    return f"No active operation matching '{op_id}'", None


def resolve_class_d(registry: TokenRegistry, prefix: str, enabled: bool = True) -> Optional[str]:
    if not enabled:
        return None
    found = registry.find_by_prefix(prefix)
    if found is None:
        return prefix            # a fresh token nobody holds: recorded, but stops nothing
    registry.set_cancelled(found)
    return found


def checkpoints(risk_tier: str, human_watching: bool, has_candidate: bool,
                green_delay_s: float = 2.0, notify_delay_s: float = 5.0,
                diff_nonempty: bool = True) -> List[Tuple[str, str]]:
    pts = [("pre_generate", "user_cancelled")]
    if (risk_tier == "SAFE_AUTO" and human_watching and has_candidate
            and green_delay_s > 0 and diff_nonempty):
        pts.append(("green_preview", "user_rejected_safe_auto_preview"))
    if risk_tier == "NOTIFY_APPLY" and has_candidate and notify_delay_s > 0:
        pts.append(("yellow_window", "user_rejected_notify_apply"))
    pts.append(("pre_apply", "user_cancelled"))
    return pts


def observed(points: List[Tuple[str, str]], passed: int) -> Optional[Tuple[str, str]]:
    return points[passed] if 0 <= passed < len(points) else None


def short_id(op_id: str) -> str:
    raw = op_id[3:] if op_id.startswith("op-") else op_id
    hex_only = raw.replace("-", "")
    if len(hex_only) > 18:
        return hex_only[12:18]      # skips the 12 timestamp digits: starts with the version digit "7"
    return hex_only[-6:] if len(hex_only) >= 6 else hex_only
