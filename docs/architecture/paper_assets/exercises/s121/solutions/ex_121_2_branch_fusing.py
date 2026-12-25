"""Exercise 121.2 (reference solution): fusing a power branch and checking its wire.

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
    """The smallest rating at least over x current_a, or None if every rating is smaller."""
    need = over * current_a
    return next((r for r in sorted(ratings) if r >= need), None)


def pairs(conductors: int) -> int:
    """Out-and-back pairs in parallel: conductors // 2, at least 1."""
    return max(1, conductors // 2)


def circuit(name: str, peak_w: float, volts: float, awg: str, conductors: int, length_m: float) -> dict:
    """One branch: peak current, fuse, ampacity and the out-and-back drop shared over its pairs."""
    ohm_milli, amp = WIRE[awg]
    n = pairs(conductors)
    current = peak_w / volts
    drop = current * 2.0 * length_m * ohm_milli / 1000.0 / n
    return {"cable": name, "peak_a": current, "fuse_a": pick_fuse(current), "ampacity_a": amp * n,
            "drop_v": drop, "drop_fraction": drop / volts}


def problems(rows: list[dict]) -> list[str]:
    """The messages of _power_problems, in row order: fuse first, then drop, for each row."""
    wrong = []
    for r in rows:
        if r["fuse_a"] is None or r["fuse_a"] > r["ampacity_a"]:
            wrong.append(f"{r['cable']}: no fuse of {FUSE_OVER_PEAK} x {r['peak_a']:.1f} A within the "
                         f"wire's {r['ampacity_a']:.1f} A")
        if r["drop_fraction"] > MAX_VOLTAGE_DROP_FRACTION:
            wrong.append(f"{r['cable']}: drops {100 * r['drop_fraction']:.1f} % at peak")
    return wrong
