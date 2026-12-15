"""The export policy, read strictly: a missing or misspelt part stops the run."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable

from backend.core import policy_file

LOCATION = Path(__file__).resolve().parents[2] / "config" / "public_export_policy.yaml"
SCHEMA = "public_export.v1"


class PolicyError(ValueError):
    """The policy cannot be used as written; nothing is judged by a guess."""


def load(location: Path = LOCATION) -> Dict[str, Any]:
    """The whole policy. Unreadable, not a mapping or of another schema: refused."""
    try:
        policy = policy_file.parse_strict(location.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PolicyError(f"{location}: {exc}") from exc
    if not isinstance(policy, dict) or policy.get("schema") != SCHEMA:
        raise PolicyError(f"{location}: not a {SCHEMA} policy")
    return policy


def section(policy: Dict[str, Any], name: str, keys: Iterable[str]) -> Dict[str, Any]:
    """The policy's *name* section with every one of *keys* present."""
    found = policy.get(name)
    missing = [key for key in keys if not isinstance(found, dict) or key not in found]
    if missing:
        raise PolicyError(f"section {name!r} lacks {', '.join(missing)}")
    return found
