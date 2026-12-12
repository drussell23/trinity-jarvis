"""Reference solution for Exercise 2.1."""

from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

SERVING = "serving"
EXIT_LANE_LENT = 69
DEFAULT_PROBE_TIMEOUT_S = 2.0
DEFAULT_READY_BUDGET_S = 120.0


@dataclass(frozen=True)
class Admission:
    admitting: Optional[bool]
    engine_state: str
    lease_expires_at: Optional[float] = None
    cycle: Optional[Dict[str, Any]] = None
    detail: str = ""

    @property
    def release_by(self) -> Optional[float]:
        # Our own cycle knows its phase budgets; the lease's expiry is only a floor while it renews.
        if self.cycle and self.cycle.get("release_by"):
            return float(self.cycle["release_by"])
        return self.lease_expires_at

    def release_in_s(self, now: float) -> Optional[float]:
        rb = self.release_by
        return None if rb is None else max(0.0, rb - now)


def _num(x: Any) -> bool:
    return isinstance(x, (int, float))


def admission_from(cycle: Optional[Dict[str, Any]], http_status: Optional[int],
                   body: Optional[Dict[str, Any]] = None) -> Admission:
    held = bool(cycle and cycle.get("holds_lane"))
    if http_status == 404:
        return Admission(not held, "no_lease_surface", cycle=cycle)
    if http_status != 200:
        # Unreachable or an unexpected code: not proven, unless our own cycle says it holds the lane.
        return Admission(False if held else None, "unknown", cycle=cycle)
    body = body or {}
    state = str(body.get("state") or "unknown").lower()
    lease = body.get("lease") or {}
    expires = lease.get("expires_at")
    err, err_at, since = body.get("last_error") or "", body.get("last_error_at"), lease.get("acquired_at")
    # Only an error dated within THIS lease describes this lease.
    current = str(err) if err and _num(err_at) and (not _num(since) or err_at >= since) else ""
    return Admission(admitting=(state == SERVING) and not held, engine_state=state,
                     lease_expires_at=float(expires) if _num(expires) else None,
                     cycle=cycle, detail=current)


def await_admission(reader: Callable[[], Admission], budget_s: float, *,
                    sleep: Callable[[float], None], clock: Callable[[], float],
                    wall: Callable[[], float], probe_s: float = DEFAULT_PROBE_TIMEOUT_S,
                    say: Optional[Callable[[str], None]] = None) -> Admission:
    deadline = clock() + max(0.0, budget_s)
    adm = reader()
    announced = False
    while adm.admitting is False:
        left = deadline - clock()
        remaining = adm.release_in_s(wall())
        # Lent with no known end, or for longer than we may wait: report now, do not spin.
        if left <= 0 or remaining is None or remaining > left:
            return adm
        if not announced and say is not None:
            say(f"local model is lent ({adm.engine_state}); back within {remaining:.0f}s -- waiting")
        announced = True
        sleep(max(0.0, min(left, probe_s)))
        adm = reader()
    return adm
