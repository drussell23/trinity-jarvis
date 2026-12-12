"""entropy - Shannon entropy of a frequency distribution (pure, stdlib only).

Shared by the redactor (does a token look randomly drawn?) and O+V's entropy
calculator (``governance.entropy_calculator`` imports it from here).
"""
from __future__ import annotations

import math
from typing import Tuple


def shannon_entropy(frequencies: Tuple[int, ...]) -> float:
    """Compute Shannon entropy H(X) = -Sum(p * log2(p)) over a frequency distribution.

    Parameters
    ----------
    frequencies:
        Tuple of non-negative integer counts (e.g., (5, 3, 2) for 3 categories).

    Returns
    -------
    float
        Entropy in bits. 0.0 = perfect certainty (one category dominates).
        log2(N) = maximum uncertainty (uniform distribution over N categories).
    """
    total = sum(frequencies)
    if total == 0:
        return 0.0

    entropy = 0.0
    for count in frequencies:
        if count > 0:
            p = count / total
            entropy -= p * math.log2(p)

    return entropy


__all__ = ["shannon_entropy"]
