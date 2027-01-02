"""The ``web_research`` policy section, read and checked.

Every number, host, backend and URL template governed web research uses comes
from here; nothing in the package hardcodes one. A section that does not hold
is refused by name, and no web tool runs until it does (fail closed: an
unbounded fetcher is worse than none). Said once per distinct reason.
"""
from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

SECTION = "web_research"
#: The search backends this package knows how to ask.
KNOWN_BACKENDS = ("brave", "duckduckgo")
_POSITIVE = ("max_queries_per_op", "max_fetch_bytes", "timeout_s", "cache_ttl_s")
_TEMPLATES = ("pypi_json", "github_releases")


@dataclass(frozen=True)
class WebPolicy:
    """The ``web_research`` section, checked (module docstring)."""

    max_queries_per_op: int
    max_fetch_bytes: int
    timeout_s: float
    max_redirects: int
    cache_ttl_s: float
    backend_order: Tuple[str, ...]
    user_agent: str
    tier1: FrozenSet[str]
    tier2: FrozenSet[str]
    snippets_from_other_hosts: bool
    pypi_json: str
    github_releases: str
    releases_count: int
    endpoints: Mapping[str, str]
    key_envs: Mapping[str, str]
    max_results: int
    max_snippet_chars: int
    max_page_chars: int

    def endpoint_host(self, backend: str) -> str:
        from urllib.parse import urlsplit
        return (urlsplit(self.endpoints.get(backend, "")).hostname or "").lower()

    def tier(self, host: str) -> int:
        """1 or 2 for an allowlisted host (or a subdomain of one), else 0."""
        host = (host or "").lower().rstrip(".")
        for number, hosts in ((1, self.tier1), (2, self.tier2)):
            if any(host == h or host.endswith("." + h) for h in hosts):
                return number
        return 0


def _number(raw: Mapping[str, Any], key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{SECTION}.{key} must be a positive number, not {value!r}")
    return float(value)


def _whole(raw: Mapping[str, Any], key: str, low: int) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < low:
        raise ValueError(f"{SECTION}.{key} must be a whole number of at least {low}, not {value!r}")
    return value


def _hosts(raw: Mapping[str, Any], key: str) -> FrozenSet[str]:
    value = raw.get(key)
    if not isinstance(value, list) or not all(isinstance(h, str) and h.strip() for h in value):
        raise ValueError(f"{SECTION}.allowlist.{key} must be a list of host names")
    hosts = frozenset(h.strip().lower().rstrip(".") for h in value)
    bad = sorted(h for h in hosts if "/" in h or ":" in h or " " in h)
    if bad:
        raise ValueError(f"{SECTION}.allowlist.{key} holds things that are not host names: {bad}")
    return hosts


def _backends(raw: Mapping[str, Any]) -> Tuple[str, ...]:
    order = raw.get("backend_order")
    if not isinstance(order, list) or not order:
        raise ValueError(f"{SECTION}.backend_order must be a non-empty list")
    unknown = [b for b in order if b not in KNOWN_BACKENDS]
    if unknown or len(set(order)) != len(order):
        raise ValueError(f"{SECTION}.backend_order {order!r}: each once, from {KNOWN_BACKENDS}")
    return tuple(order)


def _tier0(raw: Mapping[str, Any]) -> Dict[str, Any]:
    tier0 = raw.get("tier0")
    if not isinstance(tier0, dict):
        raise ValueError(f"{SECTION}.tier0 must be a mapping")
    for key in _TEMPLATES:
        template = tier0.get(key)
        if not isinstance(template, str) or not template.startswith("https://"):
            raise ValueError(f"{SECTION}.tier0.{key} must be an https:// URL template")
    return {"pypi_json": tier0["pypi_json"], "github_releases": tier0["github_releases"],
            "releases_count": _whole(tier0, "releases_count", 1)}


def _allow(raw: Mapping[str, Any]) -> Dict[str, Any]:
    allow = raw.get("allowlist")
    if not isinstance(allow, dict):
        raise ValueError(f"{SECTION}.allowlist must be a mapping")
    others = allow.get("snippets_from_other_hosts")
    if not isinstance(others, bool):
        raise ValueError(f"{SECTION}.allowlist.snippets_from_other_hosts must be true or false")
    return {"tier1": _hosts(allow, "tier1"), "tier2": _hosts(allow, "tier2"), "snippets_from_other_hosts": others}


def _endpoints(raw: Mapping[str, Any], order: Tuple[str, ...]) -> Dict[str, Any]:
    backends = raw.get("backends")
    if not isinstance(backends, dict):
        raise ValueError(f"{SECTION}.backends must be a mapping")
    endpoints, keys = {}, {}
    for name in order:
        entry = backends.get(name)
        url = entry.get("endpoint") if isinstance(entry, dict) else None
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError(f"{SECTION}.backends.{name}.endpoint must be an https:// URL")
        endpoints[name] = url
        if entry.get("key_env") is not None:
            if not isinstance(entry["key_env"], str) or not entry["key_env"].strip():
                raise ValueError(f"{SECTION}.backends.{name}.key_env must name an environment variable")
            keys[name] = entry["key_env"].strip()
    return {"endpoints": endpoints, "key_envs": keys}


def parse(raw: Any) -> Optional[WebPolicy]:
    """The checked policy; None when it is switched off. Raises ValueError
    naming the first key that does not hold."""
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"{SECTION} is missing or not a mapping")
    if not isinstance(raw.get("enabled"), bool):
        raise ValueError(f"{SECTION}.enabled must be true or false")
    if not raw["enabled"]:
        return None
    for key in _POSITIVE:
        _number(raw, key)
    agent = raw.get("user_agent")
    if not isinstance(agent, str) or not agent.strip():
        raise ValueError(f"{SECTION}.user_agent must be a non-empty string")
    order = _backends(raw)
    return WebPolicy(max_queries_per_op=_whole(raw, "max_queries_per_op", 1),
                     max_fetch_bytes=_whole(raw, "max_fetch_bytes", 1), timeout_s=_number(raw, "timeout_s"),
                     max_redirects=_whole(raw, "max_redirects", 0), cache_ttl_s=_number(raw, "cache_ttl_s"),
                     backend_order=order, user_agent=agent.strip(),
                     max_results=_whole(raw, "max_results", 1), max_snippet_chars=_whole(raw, "max_snippet_chars", 1),
                     max_page_chars=_whole(raw, "max_page_chars", 1), **_endpoints(raw, order),
                     **_allow(raw), **_tier0(raw))


_said: set = set()
_said_lock = threading.Lock()


def say_once(message: str) -> None:
    with _said_lock:
        if message in _said:
            return
        _said.add(message)
    logger.warning("[WebResearch] %s", message)


def settings() -> Optional[WebPolicy]:
    """The policy now; None when it is off or does not hold (said once, and
    then no web research runs). NEVER raises."""
    try:
        from backend.core import policy_file
        found = parse(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001 -- fail closed, and say why
        say_once(f"{SECTION} not read ({exc}); web research is off until it holds")
        return None
    if found is None:
        say_once(f"{SECTION}.enabled is false; web research is off")
    return found


def reset_for_tests() -> None:
    with _said_lock:
        _said.clear()


__all__ = ["KNOWN_BACKENDS", "SECTION", "WebPolicy", "parse", "reset_for_tests", "say_once", "settings"]
