"""
DocFetcher — external documentation for CONTEXT_EXPANSION.

The model decides WHICH packages or pages it needs; this module only
fetches them. Since the governed-research PR (operator spec 2026-12-07) it
is a thin face over ``governance/web_research`` and owns nothing of its own:

* a package's docs are Tier 0 — its PyPI record, then its GitHub release
  notes — never a search result about it;
* a URL is fetched through ``web_research.guard`` (https, the policy
  allowlist, a public address, on every redirect hop) and its 0600 cache;
* every bound (bytes, time, results, queries per op) is policy;
* an op that reads the text is tainted ``external_web``: pass its ``op_id``.
"""
from __future__ import annotations

import logging
from typing import List, Tuple

from backend.core.ouroboros.governance.web_research import policy as web_policy

logger = logging.getLogger(__name__)


def allowed_domains() -> Tuple[str, ...]:
    """The hosts ``web_fetch`` may reach (policy tiers 1 and 2), for the
    prompt that offers it: a model told it can fetch any URL spends rounds
    on refusals. Empty while the policy is off."""
    found = web_policy.settings()
    return tuple(sorted(found.tier1 | found.tier2)) if found is not None else ()


class DocFetchResult:
    """Result of a single documentation fetch."""
    __slots__ = ("url", "success", "text", "source_type", "error")

    def __init__(self, url: str, success: bool, text: str = "", source_type: str = "unknown",
                 error: str = "") -> None:
        self.url, self.success, self.text = url, success, text
        self.source_type, self.error = source_type, error


class DocFetcher:
    """Package and page docs through governed research (module docstring)."""

    def is_url_allowed(self, url: str) -> bool:
        """Whether *url* passes the guard's URL check (no network)."""
        from backend.core.ouroboros.governance.web_research import guard
        found = web_policy.settings()
        try:
            return found is not None and bool(guard.check_url(url, found))
        except guard.WebRefused:
            return False

    async def fetch_package_docs(self, package_names: List[str], *, op_id: str = "") -> List[DocFetchResult]:
        """Each package's own records (Tier 0); a package without them is a
        failed result saying so."""
        from backend.core.ouroboros.governance.web_research import research
        results: List[DocFetchResult] = []
        for name in package_names:
            try:
                finding = await research.package_records(op_id, name)
            except Exception as exc:  # noqa: BLE001 -- the refusal is the result, said
                results.append(DocFetchResult(name, False, source_type="pypi", error=str(exc)))
                continue
            if finding is None:
                results.append(DocFetchResult(name, False, source_type="pypi", error="no PyPI record"))
            else:
                results.append(DocFetchResult(finding.sources[0], True, finding.text, "pypi"))
        return results

    async def fetch_urls(self, urls: List[str], *, op_id: str = "") -> List[DocFetchResult]:
        """Each URL through the guard; a refusal is a failed result saying why."""
        from backend.core.ouroboros.governance.web_research import research
        results: List[DocFetchResult] = []
        for url in urls:
            try:
                finding = await research.web_fetch(op_id, url)
            except Exception as exc:  # noqa: BLE001 -- the refusal is the result, said
                results.append(DocFetchResult(url, False, source_type="rejected", error=str(exc)))
                continue
            results.append(DocFetchResult(url, True, finding.text, "url"))
        return results

    async def close(self) -> None:
        """Nothing to close: each fetch opens and closes its own guarded session."""


__all__ = ["DocFetchResult", "DocFetcher", "allowed_domains"]
