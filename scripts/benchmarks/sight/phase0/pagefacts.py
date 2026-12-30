"""pagefacts -- what may be written about a browser's page, and nothing more. Pure.

A page's address and title can name a bank, a mailbox or a person. A row of
the benchmark therefore never holds either. What is kept of an address:
whether there was one, its scheme when the policy lists it, and a digest
that only says "the same as the last one" or "not" -- keyed with a secret
made for the run and never written, so a digest cannot be turned back into
an address or matched against one from another run.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any, Dict, Mapping, Optional, Sequence
from urllib.parse import urlsplit

URL, BLANK, UNREADABLE = "url", "blank", "unreadable"


def digest(text: str, secret: bytes) -> str:
    return hmac.new(secret, text.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:16]


def described(address: Optional[str], secret: bytes, schemes: Sequence[str]) -> Dict[str, Any]:
    """What a row may say of *address* (None: Accessibility did not give one)."""
    if address is None:
        return {"state": UNREADABLE}
    text = address.strip()
    if not text:
        return {"state": BLANK}
    scheme = urlsplit(text).scheme.lower()
    return {"state": URL, "scheme": scheme if scheme in schemes else "other", "same_as": digest(text, secret)}


def marks(values: Mapping[str, Optional[str]], patterns: Mapping[str, str]) -> Dict[str, bool]:
    """Per (attribute, pattern name): whether the attribute's text matches. The text is not kept."""
    return {f"{attribute}.{name}": bool(text) and re.search(pattern, str(text)) is not None
            for attribute, text in sorted(values.items()) for name, pattern in sorted(patterns.items())}


def told_apart(samples: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Which marks tell a private window from an ordinary one: over *samples* (each: ``private``
    as the operator said, ``marks``), a mark tells them apart when it is set in every private
    sample and in no other. Needs both kinds: with one kind only, nothing is claimed."""
    private = [s["marks"] for s in samples if s["private"]]
    ordinary = [s["marks"] for s in samples if not s["private"]]
    if not private or not ordinary:
        return {"judged": False, "private_samples": len(private), "ordinary_samples": len(ordinary)}
    names = sorted(set().union(*private, *ordinary))
    telling = [name for name in names
               if all(found.get(name) for found in private) and not any(found.get(name) for found in ordinary)]
    return {"judged": True, "private_samples": len(private), "ordinary_samples": len(ordinary),
            "telling_marks": telling, "detectable": bool(telling)}


__all__ = ["BLANK", "UNREADABLE", "URL", "described", "digest", "marks", "told_apart"]
