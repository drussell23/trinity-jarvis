"""settings -- the policy's ``sight_bench`` section, read and checked.

Nothing the benchmark does is decided by a number in its code: a value the
policy does not declare is a refusal that names it.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

SECTION = "sight_bench"


class Refused(RuntimeError):
    """The benchmark does not start (or stops); the message says why."""


def section() -> Dict[str, Any]:
    from backend.core import policy_file

    raw = policy_file.section(SECTION)
    if not raw:
        raise Refused(f"{SECTION} is missing from the policy file: the benchmark does not start")
    return raw


def get(*path: str) -> Any:
    """``sight_bench.<path...>``; :class:`Refused` naming it when it is not declared."""
    value: Any = section()
    for step in path:
        value = value.get(step) if isinstance(value, dict) else None
    if value is None:
        raise Refused(f"{SECTION}.{'.'.join(path)} is not declared in the policy file")
    return value


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def number(*path: str) -> float:
    """A positive number."""
    value = get(*path)
    if not _is_number(value) or value <= 0:
        raise Refused(f"{SECTION}.{'.'.join(path)} must be a positive number, not {value!r}")
    return float(value)


def numbers(*path: str) -> Tuple[float, ...]:
    """A list of positive numbers, at least one (a single number is a list of one)."""
    value = get(*path)
    found = value if isinstance(value, list) else [value]
    if not found or not all(_is_number(one) and one > 0 for one in found):
        raise Refused(f"{SECTION}.{'.'.join(path)} must be positive numbers, not {value!r}")
    return tuple(float(one) for one in found)


def whole_numbers(*path: str) -> Tuple[int, ...]:
    """A list of whole numbers of zero or more, at least one."""
    value = get(*path)
    if not isinstance(value, list) or not value or not all(isinstance(one, int) and not isinstance(one, bool)
                                                           and one >= 0 for one in value):
        raise Refused(f"{SECTION}.{'.'.join(path)} must be whole numbers, not {value!r}")
    return tuple(value)


def names(*path: str) -> Tuple[str, ...]:
    """A list of names, at least one."""
    value = get(*path)
    if not isinstance(value, list) or not value or not all(isinstance(one, str) and one for one in value):
        raise Refused(f"{SECTION}.{'.'.join(path)} must be a list of names, not {value!r}")
    return tuple(value)


def flags(*path: str) -> Tuple[bool, ...]:
    """A list of true/false values, at least one."""
    value = get(*path)
    if not isinstance(value, list) or not value or not all(isinstance(one, bool) for one in value):
        raise Refused(f"{SECTION}.{'.'.join(path)} must be a list of true/false, not {value!r}")
    return tuple(value)


def patterns(*path: str) -> Dict[str, str]:
    """A mapping of name -> regular expression, at least one."""
    value = get(*path)
    if not isinstance(value, dict) or not value or not all(isinstance(one, str) and one for one in value.values()):
        raise Refused(f"{SECTION}.{'.'.join(path)} must map names to patterns, not {value!r}")
    return {str(name): text for name, text in value.items()}


def scene(name: str) -> Dict[str, Any]:
    """One scene's settings; :class:`Refused` for a scene the policy does not have."""
    known: Dict[str, Any] = get("scenes")
    if name not in known or not isinstance(known[name], dict):
        raise Refused(f"{SECTION}.scenes has no scene {name!r} (it has: {', '.join(sorted(known))})")
    return dict(known[name])


def scene_names() -> List[str]:
    return sorted(get("scenes"))
