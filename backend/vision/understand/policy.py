"""policy -- one reader for the ``sight.understand.*`` sections: each unit names its numbers, and
a section missing one, or holding one that is not a number, is refused whole (``ValueError``,
naming the section and what it needs). A unit never guesses a bound."""
from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Sequence

SECTION = "sight"
PART = "understand"


def raw(part: str) -> Mapping[str, Any]:
    """``sight.understand.<part>`` as the policy file holds it ({} when absent)."""
    from backend.core import policy_file

    found = ((policy_file.section(SECTION) or {}).get(PART) or {})
    return (found.get(part) if part else found) or {}


def numbers(part: str, floats: Sequence[str], counts: Sequence[str] = (),
            given: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The named numbers of ``sight.understand.<part>`` (or of *given*), floats and counts."""
    where = f"{SECTION}.{PART}.{part}"
    found: Mapping[str, Any] = raw(part) if given is None else given
    try:
        out: Dict[str, Any] = {}
        for name in floats:
            value = found[name]
            if isinstance(value, bool):
                raise TypeError(f"{name} is not a number")
            out[name] = float(value)
        for name in counts:
            value = found[name]
            if isinstance(value, bool) or int(value) != value:
                raise TypeError(f"{name} is not a whole number")
            out[name] = int(value)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{where} needs {', '.join([*floats, *counts])}: {exc}") from None
    return out


def refuse(part: str, why: str) -> ValueError:
    return ValueError(f"{SECTION}.{PART}.{part}: {why}")


__all__ = ["PART", "SECTION", "numbers", "raw", "refuse"]
