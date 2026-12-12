"""Exercise 2.1 — lane admission: a three-valued verdict and an adaptive wait (§5.5, step A.3).

Before a boot accepts the local lane it asks two sources whether J-Prime will serve it now:
J-Prime's own training lease (``GET /v1/lease``) and the local training cycle's account of
itself (``training_handoff.occupancy()``). The real code is
``backend/core/ouroboros/governance/lane_admission.py`` (``read_admission`` :104,
``await_admission`` :142). Fill in ``admission_from``, ``Admission.release_by``,
``Admission.release_in_s`` and ``await_admission``. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-ii -k ex_2_1
Use only the standard library.

What is left out: the HTTP call itself (you are handed its outcome), the holder/purpose fields,
the free-text ``detail`` of non-200 outcomes, and the operator-facing message strings.
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

#: J-Prime's ``LeaseState.SERVING`` value: the only engine state that admits work.
SERVING = "serving"
#: sysexits EX_UNAVAILABLE, the boot's exit code when the lane is lent (lane_admission.py:54).
EXIT_LANE_LENT = 69
#: ``JARVIS_TRINITY_PROBE_TIMEOUT_S`` default (trinity_siblings.py:105-107).
DEFAULT_PROBE_TIMEOUT_S = 2.0
#: ``JARVIS_JPRIME_START_BUDGET_S`` default: how long a boot waits for the Mind (trinity_siblings.py:110-112).
DEFAULT_READY_BUDGET_S = 120.0


@dataclass(frozen=True)
class Admission:
    """One reading. ``admitting`` is True (serve), False (lent out) or None (could not ask)."""

    admitting: Optional[bool]
    engine_state: str                       # a lease state, "no_lease_surface" or "unknown"
    lease_expires_at: Optional[float] = None
    cycle: Optional[Dict[str, Any]] = None  # the local cycle's occupancy() dict, or None
    detail: str = ""

    @property
    def release_by(self) -> Optional[float]:
        """The latest moment the lane can stay lent (epoch seconds), or None if unknown.

        If ``cycle`` is a dict with a truthy ``"release_by"``, that value (as a float) wins: a cycle
        of ours renews the lease, so the lease's own expiry is only a floor. Otherwise
        ``lease_expires_at``. O(1).
        """
        raise NotImplementedError

    def release_in_s(self, now: float) -> Optional[float]:
        """Seconds from ``now`` until ``release_by``, never negative; None when ``release_by`` is None."""
        raise NotImplementedError


def admission_from(cycle: Optional[Dict[str, Any]], http_status: Optional[int],
                   body: Optional[Dict[str, Any]] = None) -> Admission:
    """The verdict ``read_admission`` reaches from one probe of ``GET /v1/lease``.

    Inputs:
      * ``cycle`` -- the local cycle's occupancy dict or None. The cycle *holds the lane* when it
        is a dict whose ``"holds_lane"`` is truthy.
      * ``http_status`` -- None when the probe raised (unreachable, timeout, bad JSON); 200 when it
        answered, with the decoded JSON object in ``body`` (which may be None or empty); any other
        integer is the HTTP error code it answered with.

    Rules (lane_admission.py:108-139), with H = "the cycle holds the lane":
      * 404 (an engine with nothing to lend, e.g. plain Ollama): ``admitting = not H``,
        ``engine_state = "no_lease_surface"``.
      * any other error code, or no answer: ``admitting = False if H else None``,
        ``engine_state = "unknown"``. Silence is "not proven", never a refusal of its own.
      * 200: ``state = str(body.get("state") or "unknown").lower()`` (an absent or empty body is
        ``{}``); ``admitting = (state == SERVING) and not H``; ``engine_state = state``;
        ``lease_expires_at`` = ``body["lease"]["expires_at"]`` as a float if it is an int or float,
        else None (``lease`` may be absent or null).
        ``detail`` = ``str(last_error)`` only when ``last_error`` is truthy, ``last_error_at`` is an
        int or float, and either ``lease.acquired_at`` is not an int/float or
        ``last_error_at >= acquired_at`` (an error of an EARLIER lease cycle is not repeated);
        otherwise "".
      * ``cycle`` is always carried into the result unchanged. Non-200 results have ``detail`` "".
    Never raises. O(1).
    """
    raise NotImplementedError


def await_admission(reader: Callable[[], Admission], budget_s: float, *,
                    sleep: Callable[[float], None], clock: Callable[[], float],
                    wall: Callable[[], float], probe_s: float = DEFAULT_PROBE_TIMEOUT_S,
                    say: Optional[Callable[[str], None]] = None) -> Admission:
    """Wait for the lane only when it will be back within ``budget_s``; return the last reading.

    ``clock`` is monotonic (the budget is measured on it); ``wall`` is the epoch clock that
    ``release_in_s`` is measured on. Algorithm (lane_admission.py:157-173):
      deadline = clock() + max(0, budget_s); adm = reader()
      while adm.admitting is False:
          left = deadline - clock(); remaining = adm.release_in_s(wall())
          if left <= 0 or remaining is None or remaining > left: return adm
          say(<one line>) the first time only (if ``say`` is given)
          sleep(max(0, min(left, probe_s))); adm = reader()
      return adm
    So a reading that admits (True) or cannot tell (None) is returned at once, and a lane lent for
    longer than the budget, or lent with no known return time, is reported at once instead of
    waited on. ``reader`` is called at most ``1 + ceil(budget_s / probe_s)`` times when every sleep
    lasts as long as asked and ``probe_s > 0``.
    """
    raise NotImplementedError
