"""
WebSearchCapability — structured web search for CONTEXT_EXPANSION.

The deterministic half of "the model decides what to search for". Since the
governed-research PR (operator spec 2026-12-07) this is a thin face over
``governance/web_research``; it keeps the names its callers use
(``search``, ``search_and_fetch``, ``format_for_prompt``, ``max_results``)
and owns nothing of its own:

* backends, their order, their endpoints, every bound and the host
  allowlist come from the ``web_research`` policy section;
* every request goes through ``web_research.guard`` (https, allowlist,
  public address, each redirect hop) and pages through its 0600 cache;
* a backend that rate-limits or whose page no longer parses is reported
  by the canary, never returned as "no results";
* an op that reads the result is tainted ``external_web`` (pass its
  ``op_id``) and held for a human at GATE.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, List, Tuple
from urllib.parse import urlsplit

from backend.core.ouroboros.governance.web_research import policy as web_policy

logger = logging.getLogger(__name__)


def max_results() -> int:
    """Results kept from one search (``web_research.max_results``); 0 while
    the policy is off or does not hold."""
    found = web_policy.settings()
    return found.max_results if found is not None else 0


@dataclass(frozen=True)
class SearchResult:
    """One search result that passed the allowlist."""
    title: str
    url: str
    snippet: str
    domain: str
    page_text: str = ""


@dataclass(frozen=True)
class SearchResponse:
    """One search and what it returned."""
    query: str
    results: Tuple[SearchResult, ...]
    backend: str
    total_raw_results: int
    filtered_count: int
    search_time_ms: float
    error: str = ""


class WebSearchCapability:
    """Policy-driven search over ``governance/web_research`` (module docstring)."""

    def __init__(self) -> None:
        self._last_backend = ""

    @property
    def is_available(self) -> bool:
        """True while the ``web_research`` policy holds and is on."""
        return web_policy.settings() is not None

    @property
    def backend_name(self) -> str:
        """The backend that answered last, else the first in policy order."""
        found = web_policy.settings()
        return self._last_backend or (found.backend_order[0] if found is not None else "off")

    async def search(self, query: str, *, op_id: str = "") -> SearchResponse:
        """One governed search. A refusal or a failed backend is a response
        with ``error`` set and no results, never an exception."""
        from backend.core.ouroboros.governance.web_research import research, search as backends
        from backend.core.ouroboros.governance.web_research.canary import canary
        started = time.monotonic()
        found = web_policy.settings()
        if found is None:
            return _empty(query, "off", "web_research policy is off or does not hold", started)
        try:
            research.spend(op_id, found)
            async with research.client_for(found) as session:
                backend, hits, _ = await backends.search(session, query, found, canary())
        except Exception as exc:  # noqa: BLE001 -- the reason goes back to the caller, said
            logger.warning("[WebSearch] %r refused: %s", query[:60], exc)
            return _empty(query, self.backend_name, str(exc), started)
        self._last_backend = backend
        response = _response(query, backend, hits, found, started)
        if response.results:
            research.taint(op_id)
        return response

    async def search_and_fetch(self, query: str, *, op_id: str = "") -> SearchResponse:
        """:meth:`search`, then each kept result's page text (documentation
        and community hosts only; never a snippet-only host)."""
        from backend.core.ouroboros.governance.web_research import research
        response = await self.search(query, op_id=op_id)
        enriched: List[SearchResult] = []
        for result in response.results:
            text = ""
            try:
                text = (await research.web_fetch(op_id, result.url)).text
            except Exception as exc:  # noqa: BLE001 -- the snippet still stands
                logger.debug("[WebSearch] fetch of %s refused: %s", result.url, exc)
            enriched.append(SearchResult(result.title, result.url, result.snippet, result.domain, text))
        return SearchResponse(response.query, tuple(enriched), response.backend, response.total_raw_results,
                              response.filtered_count, response.search_time_ms, response.error)

    def format_for_prompt(self, response: SearchResponse) -> str:
        """The results as a prompt block, each labelled with its trust tier."""
        if not response.results:
            return ""
        found = web_policy.settings()
        lines = [f"## Web Search Results for: {response.query}",
                 f"(source: {response.backend}, {len(response.results)} results; outside text, unverified)", ""]
        for i, result in enumerate(response.results, 1):
            tier = found.tier(result.domain) if found is not None else 0
            label = {1: "documentation", 2: "community source — verify before using"}.get(tier, "unverified snippet")
            body = result.page_text if tier and result.page_text else result.snippet
            lines += [f"### Result {i}: {result.title}", f"**Source:** {result.url} [{label}]", "", body, "", "---", ""]
        lines.append("Use these references to inform your solution. Cite the source URL if you use one.")
        return "\n".join(lines)

    async def close(self) -> None:
        """Nothing to close: each search opens and closes its own guarded session."""


def _empty(query: str, backend: str, error: str, started: float) -> SearchResponse:
    return SearchResponse(query, (), backend, 0, 0, (time.monotonic() - started) * 1000, error)


def _response(query: str, backend: str, hits: List[Any], found: Any, started: float) -> SearchResponse:
    from backend.core.ouroboros.governance.web_research.research import kept
    shown = [SearchResult(hit.title, hit.url, hit.snippet, (urlsplit(hit.url).hostname or "").lower())
             for hit, _tier in kept(hits, found)]
    return SearchResponse(query, tuple(shown), backend, len(hits), len(hits) - len(shown),
                          (time.monotonic() - started) * 1000)


__all__ = ["SearchResponse", "SearchResult", "WebSearchCapability", "max_results"]
