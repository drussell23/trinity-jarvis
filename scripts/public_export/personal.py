"""The operator's own names, read from a file that never enters a repository.

The policy names the file (``pii.personal_file``); it lives in the JARVIS
config folder (``state_dirs``), beside ``protected_domains.local.yaml``, so
the patterns that find a person in text are never written in the text that is
published. The file holds ``patterns: {rule: regex}``.

Absent, there is nothing to look for: an audit says so, and a push is refused
(:func:`required`). Present but open to other users, unreadable, malformed or
with a pattern that does not compile, it is refused whatever was asked.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from scripts.public_export import policy as policy_file

SECTION = "pii"
KEY = "personal_file"


@dataclass(frozen=True)
class Personal:
    """The operator's patterns, and whether a file supplied them."""

    rules: Dict[str, "re.Pattern[str]"] = field(default_factory=dict)
    where: str = ""                 #: the file's name, for a message; never its text
    loaded: bool = False


def location(policy: Dict[str, Any]) -> Path:
    """The file the policy names, in the JARVIS config folder."""

    name = policy_file.section(policy, SECTION, (KEY,))[KEY]
    if not isinstance(name, str) or not name.strip() or Path(name).name != name:
        raise policy_file.PolicyError(f"{SECTION}.{KEY} is a file name, not {name!r}")
    return state_dirs.get().config_dir / name


def _text(path: Path) -> Optional[str]:
    """The file's text; None when it is not there."""

    try:
        if not state_dirs.owned_privately(path.stat()):
            raise policy_file.PolicyError(f"{path.name} is not a regular file private to this user: chmod 600 it")
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise policy_file.PolicyError(f"{path.name} is there and cannot be read ({type(exc).__name__})") from None


def parsed(text: str, where: str) -> Dict[str, "re.Pattern[str]"]:
    """``patterns`` of one file's text, compiled. A failure names the rule, never the pattern."""
    from backend.core import policy_file as yaml_file

    try:
        raw = yaml_file.parse_strict(text)
    except Exception as exc:  # noqa: BLE001 -- any parse failure: the file does not say what it finds
        raise policy_file.PolicyError(f"{where} is malformed ({type(exc).__name__})") from None
    patterns = raw.get("patterns") if isinstance(raw, dict) else None
    if not isinstance(patterns, dict) or not patterns or set(raw) != {"patterns"}:
        raise policy_file.PolicyError(f"{where} holds one key, patterns: a mapping of rule to pattern")
    rules = {}
    for rule, pattern in patterns.items():
        try:
            rules[str(rule)] = re.compile(str(pattern))
        except re.error:
            raise policy_file.PolicyError(f"{where}: pattern {rule!r} does not compile") from None
    return rules


def load(policy: Dict[str, Any]) -> Personal:
    """The operator's patterns from the file the policy names."""
    path = location(policy)
    text = _text(path)
    if text is None:
        return Personal(where=path.name)
    return Personal(parsed(text, path.name), path.name, loaded=True)


def required(personal: Personal) -> None:
    """Refuse a publish that could not look for the operator's names."""
    if not personal.loaded:
        raise policy_file.PolicyError(f"{personal.where or KEY} is not there: a push looks for the operator's "
                                      "names, and without the file it cannot")
