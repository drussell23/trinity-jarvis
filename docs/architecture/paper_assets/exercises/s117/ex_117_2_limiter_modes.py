"""Exercise 117.2: the limiter's modes, latches and clock (§117.3, §117.4).

Reimplement the mode logic of trinity-exosuit native/src/safety_limiter.cpp at dd8353190d:
evaluate (:211-227), advance_clock (:231-244), screen (:246-262), the latches (:264-275), accept
(:277-294), target (:296-310), brain_silent (:312-318) and reset_estop (:507-517). Thrust is left
out: the result says only whose command the tick would follow. Run:

    pytest docs/architecture/paper_assets/exercises/s117 -k ex_117_2
"""
from __future__ import annotations

import math
from dataclasses import dataclass

WATCHDOG_MS = 250.0         # watchdog_timeout_ms
MIN_BATTERY_SOC = 0.15      # min_battery_soc
MAX_TEMP_C = 85.0           # max_temp_c
NS_PER_MS = 1_000_000
NS_PER_S = 1_000_000_000

NOMINAL, FAILSAFE, LATCHED, STOPPED = "nominal", "failsafe", "failsafe_latched", "stopped"


@dataclass(frozen=True)
class State:
    telemetry_valid: bool = True
    battery_soc: float = 1.0
    max_temp_c: float = 30.0
    attitude_out: bool = False


@dataclass(frozen=True)
class Command:
    sequence: int
    thrust_n: float = 980.665


@dataclass(frozen=True)
class Result:
    mode: str
    verdict: str        # "stopped", "failsafe", "rejected" or "passed"
    follows: str        # "zero", "failsafe" or "brain"
    dt_s: float


class Limiter:
    """The limiter's mode machine. Start in NOMINAL, with no clock, no command and no sequence seen.

    Keep: mode, a pending e-stop flag, the clock (started? last now_ns), whether a command has ever been
    taken, whether a sequence has been seen, the last taken sequence and the time it was taken.
    Every method is O(1).
    """

    def __init__(self) -> None:
        raise NotImplementedError

    def request_estop(self) -> None:
        """Ask for an e-stop. It takes effect at the next evaluate()."""
        raise NotImplementedError

    def evaluate(self, state: State, command: Command | None, now_ns: int) -> Result:
        """One tick, in the code's order.

        1. Clock (Eq. 117.4). The first call starts the clock and gives dt 0. A now_ns that does not
           advance gives dt 0 and keeps the old time. Otherwise dt is the gap in seconds, capped at
           WATCHDOG_MS / 1000.
        2. Screen. A pending e-stop (consumed) or invalid telemetry stops: mode STOPPED. Otherwise a
           battery below MIN_BATTERY_SOC, or a temperature above MAX_TEMP_C, latches the failsafe:
           mode FAILSAFE_LATCHED, unless already STOPPED. A command whose thrust is not finite stops.
        3. If STOPPED: Result(STOPPED, "stopped", "zero", dt). Nothing else runs.
        4. Accept. No command: nothing. In LATCHED, or with a sequence not above the last taken one
           (once any was taken), the command is rejected. Otherwise take it, at now_ns.
        5. Target. LATCHED follows "failsafe". Otherwise the brain is silent if no command was ever
           taken, or more than WATCHDOG_MS passed since the last one. The mode becomes FAILSAFE if it is
           silent or the attitude is out, else NOMINAL, and the tick follows "failsafe" or "brain".
        6. Verdict: "failsafe" in FAILSAFE or LATCHED, else "rejected" if step 4 rejected, else "passed".
        """
        raise NotImplementedError

    def reset_estop(self, state: State) -> bool:
        """Leave STOPPED or LATCHED (safety_limiter.cpp:507-517).

        Refuse (False) unless the telemetry is valid, the battery is at least MIN_BATTERY_SOC, the
        temperature is at most MAX_TEMP_C, and no e-stop is pending. On success the mode is NOMINAL and
        the limiter forgets that a command was taken, so it follows the brain only after the brain speaks
        again. It keeps the last sequence.
        """
        raise NotImplementedError
