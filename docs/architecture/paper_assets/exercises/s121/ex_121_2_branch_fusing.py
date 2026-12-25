"""Exercise 121.2: fusing a power branch and checking its wire.

_fuse and power_circuits of backend/electrical/analysis.py:108-126, and _power_problems (:270-279), at
ec0a853 (trinity-exosuit). A branch is checked at its pack's lowest voltage and its peak load. Run:

    pytest docs/architecture/paper_assets/exercises/s121 -k ex_121_2
"""
from __future__ import annotations

from typing import Optional

# config/suit_electrical.yaml:15-38 at ec0a853 (assumptions for a first design, as the file says).
WIRE = {  # gauge: (resistance mOhm/m, ampacity A per conductor)
    "awg_8": (2.06, 46.0), "awg_10": (3.28, 33.0), "awg_12": (5.21, 23.0), "awg_14": (8.28, 17.0),
    "awg_16": (13.2, 13.0), "awg_18": (20.9, 10.0), "awg_20": (33.3, 7.5), "awg_22": (52.9, 5.0),
    "awg_24": (84.2, 3.5),
}
FUSE_RATINGS_A = [1.0, 2.0, 3.0, 5.0, 7.5, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 60.0]
FUSE_OVER_PEAK = 1.25
MAX_VOLTAGE_DROP_FRACTION = 0.03
MAIN_MIN_V = 18.0      # 6 cells x 3.0 V (yaml packs + cells)
BACKUP_MIN_V = 6.0     # 2 cells x 3.0 V


def pick_fuse(current_a: float, ratings=FUSE_RATINGS_A, over: float = FUSE_OVER_PEAK) -> Optional[float]:
    """The smallest standard rating at least over x current_a, or None if every rating is smaller.

    The ratings need not be sorted. A rating exactly equal to over x current_a is enough. O(R log R).
    """
    raise NotImplementedError


def pairs(conductors: int) -> int:
    """Out-and-back pairs running in parallel: conductors // 2, but at least 1 (an odd conductor is unused)."""
    raise NotImplementedError


def circuit(name: str, peak_w: float, volts: float, awg: str, conductors: int, length_m: float) -> dict:
    """One branch, as power_circuits computes it.

    current = peak_w / volts (volts: the pack's lowest voltage); pairs = pairs(conductors);
    fuse_a = pick_fuse(current); ampacity_a = per-conductor ampacity x pairs;
    drop_v = current x 2 x length_m x resistance / pairs (out and back, shared by the pairs);
    drop_fraction = drop_v / volts. Returns a dict with keys cable, peak_a, fuse_a, ampacity_a, drop_v,
    drop_fraction.
    """
    raise NotImplementedError


def problems(rows: list[dict]) -> list[str]:
    """The messages _power_problems gives, in row order, and for each row the fuse message before the drop one.

    Fuse: when fuse_a is None or fuse_a > ampacity_a (equal is allowed),
        f"{cable}: no fuse of {FUSE_OVER_PEAK} x {peak_a:.1f} A within the wire's {ampacity_a:.1f} A"
    Drop: when drop_fraction > MAX_VOLTAGE_DROP_FRACTION (equal is allowed),
        f"{cable}: drops {100 * drop_fraction:.1f} % at peak"
    """
    raise NotImplementedError
