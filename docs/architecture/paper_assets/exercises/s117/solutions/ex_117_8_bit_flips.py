"""Exercise 117.8 (reference solution): which single bit flips in a telemetry frame change the limiter's verdict.

The screen of safety_limiter.cpp:246-262 and telemetry_valid (:320-325) at dd8353190d (trinity-exosuit),
applied to IEEE 754 binary64 fields: a non-finite field or a quaternion norm more than 0.01 from 1 stops the
suit (zero thrust); a finite charge below 0.15 or temperature above 85 latches the failsafe. Run:

    pytest docs/architecture/paper_assets/exercises/s117 -k ex_117_8
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, replace

MIN_BATTERY_SOC = 0.15
MAX_TEMP_C = 85.0
MAX_QUATERNION_NORM_ERROR = 0.01
FIELDS = ("attitude", "battery_soc", "max_temp_c")


@dataclass(frozen=True)
class Frame:
    attitude: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0)   # (w, x, y, z): level
    battery_soc: float = 0.9
    max_temp_c: float = 40.0


def flip_bit(x: float, k: int) -> float:
    """x with bit k (0 = least significant mantissa bit, 63 = sign) of its binary64 encoding inverted."""
    (bits,) = struct.unpack("<Q", struct.pack("<d", x))
    (out,) = struct.unpack("<d", struct.pack("<Q", bits ^ (1 << k)))
    return out


def verdict(f: Frame) -> str:
    """'stop', 'latch' or 'fly', in the screen's order (a stop wins)."""
    values = (*f.attitude, f.battery_soc, f.max_temp_c)
    if not all(math.isfinite(v) for v in values):
        return "stop"
    norm = math.sqrt(sum(c * c for c in f.attitude))
    if abs(norm - 1.0) > MAX_QUATERNION_NORM_ERROR:
        return "stop"
    if f.battery_soc < MIN_BATTERY_SOC or f.max_temp_c > MAX_TEMP_C:
        return "latch"
    return "fly"


def single_flips(f: Frame) -> list[tuple[str, int, str]]:
    """Every (field, bit, verdict) whose one flip changes the frame's verdict. Bits of a quaternion component
    c are numbered 64 c + k. O(64 F) frames, each checked in O(1)."""
    base = verdict(f)
    found: list[tuple[str, int, str]] = []
    for c in range(4):
        for k in range(64):
            q = list(f.attitude)
            q[c] = flip_bit(q[c], k)
            v = verdict(replace(f, attitude=tuple(q)))
            if v != base:
                found.append(("attitude", 64 * c + k, v))
    for name in FIELDS[1:]:
        for k in range(64):
            v = verdict(replace(f, **{name: flip_bit(getattr(f, name), k)}))
            if v != base:
                found.append((name, k, v))
    return found


def count_by_verdict(f: Frame) -> dict[str, int]:
    out: dict[str, int] = {}
    for _, _, v in single_flips(f):
        out[v] = out.get(v, 0) + 1
    return out


def flips_per_hour(frame_bits: int, ber: float, rate_hz: float = 100.0) -> float:
    """Expected bit errors per hour on a link carrying one frame of frame_bits per tick."""
    return frame_bits * ber * rate_hz * 3600.0


def p_any_flip(frame_bits: int, ber: float, seconds: float, rate_hz: float = 100.0) -> float:
    """Probability of at least one bit error in `seconds` (bits independent)."""
    return 1.0 - (1.0 - ber) ** (frame_bits * rate_hz * seconds)
