"""Exercise 117.2 (reference solution): the limiter's modes, latches and clock.

Reimplements the mode logic of trinity-exosuit native/src/safety_limiter.cpp at dd8353190d:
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
    def __init__(self) -> None:
        self.mode = NOMINAL
        self.estop_requested = False
        self.clock_started = False
        self.last_now_ns = 0
        self.have_command = False
        self.have_sequence = False
        self.sequence = 0
        self.command_ns = 0

    def request_estop(self) -> None:
        self.estop_requested = True

    def advance_clock(self, now_ns: int) -> float:
        if not self.clock_started:
            self.clock_started, self.last_now_ns = True, now_ns
            return 0.0
        if now_ns <= self.last_now_ns:
            return 0.0
        dt_s = (now_ns - self.last_now_ns) / NS_PER_S
        self.last_now_ns = now_ns
        return min(dt_s, WATCHDOG_MS / 1000.0)

    def _latch_failsafe(self) -> None:
        if self.mode != STOPPED:
            self.mode = LATCHED

    def screen(self, state: State, command: Command | None) -> None:
        if self.estop_requested:
            self.estop_requested = False
            self.mode = STOPPED
        if not state.telemetry_valid:
            self.mode = STOPPED
        elif state.battery_soc < MIN_BATTERY_SOC or state.max_temp_c > MAX_TEMP_C:
            self._latch_failsafe()
        if command is not None and not math.isfinite(command.thrust_n):
            self.mode = STOPPED

    def accept(self, command: Command | None, now_ns: int) -> bool:
        """True if the tick rejected a command."""
        if command is None:
            return False
        if self.mode == LATCHED or (self.have_sequence and command.sequence <= self.sequence):
            return True
        self.sequence, self.command_ns = command.sequence, now_ns
        self.have_command = self.have_sequence = True
        return False

    def brain_silent(self, now_ns: int) -> bool:
        if not self.have_command:
            return True
        return max(0, now_ns - self.command_ns) > WATCHDOG_MS * NS_PER_MS

    def target(self, state: State, now_ns: int) -> str:
        if self.mode == LATCHED:
            return "failsafe"
        quiet_or_tilted = self.brain_silent(now_ns) or state.attitude_out
        self.mode = FAILSAFE if quiet_or_tilted else NOMINAL
        return "brain" if self.mode == NOMINAL else "failsafe"

    def evaluate(self, state: State, command: Command | None, now_ns: int) -> Result:
        dt_s = self.advance_clock(now_ns)
        self.screen(state, command)
        if self.mode == STOPPED:
            return Result(STOPPED, "stopped", "zero", dt_s)
        rejected = self.accept(command, now_ns)
        follows = self.target(state, now_ns)
        if self.mode in (FAILSAFE, LATCHED):
            verdict = "failsafe"
        else:
            verdict = "rejected" if rejected else "passed"
        return Result(self.mode, verdict, follows, dt_s)

    def reset_estop(self, state: State) -> bool:
        nominal = (state.telemetry_valid and state.battery_soc >= MIN_BATTERY_SOC
                   and state.max_temp_c <= MAX_TEMP_C)
        if not nominal or self.estop_requested:
            return False
        self.mode = NOMINAL
        self.have_command = False   # follow the brain again only after it speaks
        return True
