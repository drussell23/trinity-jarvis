"""The signer O+V trusts (Item 6, decision 7, 2026-12-11).

The signer is signed with the operator's own release identity, kept in a
keychain the operator unlocks only to sign a release; the team identity that
signs development builds can never stand in for it. At each release the
operator writes the signer's code identifier, designated requirement and code
hashes into ``pinned_signer.json`` beside this file (protected: the organism
cannot change it). Before O+V trusts a signer's public key or a signature
(slice 6a-1), it checks the signer's audit token against this pin.

No pin, or one that cannot be read, trusts nothing. Python 3.9+.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, FrozenSet, Optional, Tuple

PIN_FILE = Path(__file__).with_name("pinned_signer.json")
SCHEMA = 1
#: A code-directory hash as ``codesign`` prints it: 20 bytes, hex.
_CDHASH = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Pin:
    """One signer release the operator signed."""
    identifier: str
    requirement: str
    cdhashes: FrozenSet[str]


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def parse(doc: Any) -> Tuple[Optional[Pin], str]:
    """``(pin, '')``, or ``(None, why)`` when *doc* pins no usable signer."""
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None, f"the pin is not a schema-{SCHEMA} document"
    signer = doc.get("signer")
    if signer is None:
        return None, "no signer is pinned yet (the operator pins one at its first release)"
    if not isinstance(signer, dict):
        return None, "the pinned signer is not a mapping"
    identifier, requirement = _text(signer.get("identifier")), _text(signer.get("requirement"))
    if not identifier or not requirement:
        return None, "the pinned signer has no identifier or no designated requirement"
    if f'"{identifier}"' not in requirement and f"identifier {identifier}" not in requirement:
        return None, "the designated requirement does not name the pinned identifier"
    hashes = signer.get("cdhashes")
    if not isinstance(hashes, list) or not hashes or not all(isinstance(h, str) and _CDHASH.fullmatch(h) for h in hashes):
        return None, "the pinned signer's cdhashes are not a list of 40-hex code hashes"
    return Pin(identifier, requirement, frozenset(hashes)), ""


def load(path: Optional[Path] = None) -> Tuple[Optional[Pin], str]:
    """The pinned signer, read now. ``(None, why)`` when there is none or it
    cannot be read: the caller then trusts no signer. NEVER raises."""
    target = path or PIN_FILE
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"the pin cannot be read ({type(exc).__name__})"
    return parse(doc)


def trusts(pin: Optional[Pin], identifier: str, cdhash: str) -> bool:
    """Whether a signer presenting *identifier* and *cdhash* (from its audit
    token) is the pinned release. False without a pin."""
    return pin is not None and identifier == pin.identifier and cdhash.lower() in pin.cdhashes
