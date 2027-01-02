"""Exercise 122.1 (reference solution): two readings of one list, reconciled (§122.2).

§122 counts 97 merged items where the checklist counts 98. Rebuild both counts from the rows, and
show that the rows of Table 122-5 are the whole difference. Run:

    pytest docs/architecture/paper_assets/exercises/s122 -k ex_122_1
"""
from __future__ import annotations

# One letter per status word of Table 120-1.
STATUSES = "MBPDNU"   # merged, built, partly done, design only, not started, unverified

# Table 122-1, the 23 December lines.
DEC23 = {
    "CK": dict(M=29, B=1, P=39, D=22, N=16, U=1),
    "NS": dict(M=18, B=1, P=17, D=7, N=11, U=0),
    "MEM": dict(M=23, B=4, P=22, D=6, N=22, U=0),
}

# Tables 122-2 to 122-4: (set, item, 23 December, 1 January).
MOVED = [
    ("MEM", 10, "M", "P"),
    ("MEM", 27, "N", "M"),
    ("MEM", 29, "N", "M"),
    ("MEM", 40, "N", "P"),
    ("MEM", 48, "N", "P"),
    ("MEM", 54, "N", "M"),
    ("MEM", 59, "B", "M"),
    ("MEM", 60, "N", "P"),
    ("MEM", 61, "B", "M"),
    ("MEM", 63, "B", "M"),
    ("MEM", 77, "B", "M"),
    ("NS", 8, "N", "M"),
    ("NS", 9, "P", "M"),
    ("NS", 11, "N", "P"),
    ("NS", 15, "P", "M"),
    ("NS", 17, "P", "M"),
    ("NS", 22, "N", "P"),
    ("NS", 30, "P", "M"),
    ("NS", 37, "N", "M"),
    ("NS", 41, "D", "M"),
    ("NS", 42, "D", "M"),
    ("NS", 43, "D", "P"),
    ("NS", 46, "P", "M"),
    ("NS", 53, "B", "M"),
    ("CK", 4, "P", "M"),
    ("CK", 6, "N", "P"),
    ("CK", 9, "M", "P"),
    ("CK", 11, "P", "M"),
    ("CK", 14, "N", "P"),
    ("CK", 17, "N", "P"),
    ("CK", 20, "P", "M"),
    ("CK", 21, "P", "M"),
    ("CK", 23, "P", "M"),
    ("CK", 34, "P", "M"),
    ("CK", 36, "U", "M"),
    ("CK", 44, "M", "P"),
    ("CK", 57, "D", "P"),
    ("CK", 64, "P", "M"),
    ("CK", 71, "D", "P"),
    ("CK", 75, "P", "M"),
    ("CK", 81, "B", "M"),
    ("CK", 82, "P", "M"),
    ("CK", 89, "P", "M"),
    ("CK", 91, "D", "P"),
    ("CK", 92, "D", "P"),
    ("CK", 93, "D", "P"),
    ("CK", 94, "D", "M"),
    ("CK", 96, "D", "P"),
    ("CK", 97, "D", "P"),
    ("CK", 100, "D", "P"),
    ("CK", 108, "D", "P"),
]

# Table 122-5: (set, item, the status kept, the checklist's status).
KEPT = [
    ("MEM", 2, "P", "N"),
    ("MEM", 55, "P", "N"),
    ("MEM", 71, "P", "D"),
    ("NS", 21, "P", "N"),
    ("NS", 32, "M", "P"),
    ("NS", 44, "P", "M"),
    ("CK", 13, "P", "N"),
    ("CK", 22, "P", "M"),
    ("CK", 40, "P", "N"),
    ("CK", 61, "P", "N"),
    ("CK", 103, "P", "D"),
]


def apply_moves(totals: dict, rows: list) -> dict:
    """New totals per set after each row (set, item, old, new) moves one item. The input is not changed.

    Raises ValueError when a (set, item) appears twice, or when a move would take a count below zero.
    """
    out = {name: dict(counts) for name, counts in totals.items()}
    seen = set()
    for name, item, old, new in rows:
        if (name, item) in seen:
            raise ValueError(f"{name} {item} appears twice")
        seen.add((name, item))
        if out[name][old] <= 0:
            raise ValueError(f"{name} has no item left in {old}")
        out[name][old] -= 1
        out[name][new] += 1
    return out


def overall(totals: dict) -> dict:
    """The sum over the sets, one count for each letter of STATUSES."""
    return {s: sum(counts[s] for counts in totals.values()) for s in STATUSES}


def disagreement(a: dict, b: dict) -> int:
    """The fewest items that must be read differently to turn overall totals a into b.

    Raises ValueError when the two do not hold the same number of items.
    """
    if sum(a.values()) != sum(b.values()):
        raise ValueError("different numbers of items")
    return sum(max(0, a[s] - b[s]) for s in STATUSES)
