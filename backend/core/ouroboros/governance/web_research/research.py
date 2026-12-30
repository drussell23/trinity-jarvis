"""Governed web research for one operation: what the web tools call.

* **Budget.** At most ``max_queries_per_op`` searches per op; the next is
  refused with the budget named (a refusal, not an outage).
* **Tier 0 first.** A search that names a ``package`` asks the package's own
  records (:mod:`releases`); the web is searched only when they have nothing.
* **Outside text is data.** Every page and snippet loses its scripts, styles
  and tags, then passes :func:`external_telemetry_guard.sanitize_text`
  (controls, invisible characters, credentials, injection phrasing) and is
  bounded by policy.
* **Taint.** The moment any outside text is handed back, the op is marked
  ``external_web`` (:func:`external_telemetry_guard.mark_tainted`). The
  existing floor then holds that op at ``approval_required`` on both GATE
  paths and the Sentinel refuses to auto-approve it: no second mechanism.
"""
from __future__ import annotations

import html as html_lib
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Awaitable, List, Optional, Tuple
from urllib.parse import urlsplit

from backend.core.ouroboros.governance.external_telemetry_guard import mark_tainted, sanitize_text
from backend.core.ouroboros.governance.web_research import guard, policy, releases, search
from backend.core.ouroboros.governance.web_research.cache import WebCache, cached_fetch
from backend.core.ouroboros.governance.web_research.canary import BackendFailure, Canary, canary

TAINT = "external_web"
_HIDDEN = re.compile(r"<(script|style|noscript|template|iframe|svg)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_BUDGET_OPS = 4096


class ResearchRefused(Exception):
    """Research this op may not do now (budget, policy off), and why."""


def extract_text(raw: str, limit: int) -> str:
    """Readable text of an HTML (or plain) page, scrubbed and bounded."""
    text = _TAG.sub(" ", _COMMENT.sub(" ", _HIDDEN.sub(" ", raw or "")))
    return sanitize_text(" ".join(html_lib.unescape(text).split()), limit)


@dataclass(frozen=True)
class Finding:
    """What research returned to the model, and where it came from."""

    text: str
    sources: Tuple[str, ...] = field(default_factory=tuple)
    backend: str = ""


class Budget:
    """Searches spent per op, bounded in memory (oldest op forgotten)."""

    def __init__(self) -> None:
        self._spent: "OrderedDict[str, int]" = OrderedDict()
        self._lock = threading.Lock()

    def spend(self, op_id: str, allowed: int) -> int:
        """Count one search for *op_id*; raises when it would pass *allowed*."""
        with self._lock:
            used = self._spent.get(op_id, 0)
            if used >= allowed:
                raise ResearchRefused(f"web_research.max_queries_per_op ({allowed}) spent for this op")
            self._spent[op_id] = used + 1
            self._spent.move_to_end(op_id)
            while len(self._spent) > _BUDGET_OPS:
                self._spent.popitem(last=False)
            return used + 1


_BUDGET = Budget()


def _found() -> policy.WebPolicy:
    found = policy.settings()
    if found is None:
        raise ResearchRefused(f"{policy.SECTION} is off or does not hold")
    return found


def taint(op_id: str) -> None:
    """Mark *op_id* as having read outside web text (module docstring)."""
    if op_id:
        mark_tainted(op_id, TAINT)


def spend(op_id: str, found: policy.WebPolicy) -> int:
    """Count one search against *op_id*'s budget; raises when it is spent."""
    return _BUDGET.spend(op_id or "-", found.max_queries_per_op)


def kept(hits: List[search.Hit], found: policy.WebPolicy) -> List[Tuple[search.Hit, int]]:
    """The hits research may show, scrubbed, each with its host's tier: on
    the allowlist (or snippet-only hosts when policy allows), at most
    ``max_results``."""
    out: List[Tuple[search.Hit, int]] = []
    for hit in hits:
        tier = found.tier(urlsplit(hit.url).hostname or "")
        if not tier and not found.snippets_from_other_hosts:
            continue
        out.append((search.Hit(sanitize_text(hit.title, found.max_snippet_chars), hit.url,
                               sanitize_text(hit.snippet, found.max_snippet_chars)), tier))
        if len(out) >= found.max_results:
            break
    return out


def _hit_lines(hits: List[search.Hit], found: policy.WebPolicy) -> Tuple[List[str], List[str]]:
    shown = kept(hits, found)
    labels = {1: "documentation", 2: "community source"}
    lines = [f"- [{labels.get(tier, 'unverified snippet')}] {hit.title} — {hit.url}\n  {hit.snippet}"
             for hit, tier in shown]
    return lines, [hit.url for hit, _ in shown]


async def web_search(op_id: str, query: str, *, package: str = "", client: Any = None,
                     cache: Optional[WebCache] = None, health: Optional[Canary] = None) -> Finding:
    """Search for *query* as *op_id* (module docstring). Raises
    :class:`ResearchRefused`, :class:`BackendFailure` or ``WebRefused``."""
    found = _found()
    spend(op_id, found)
    async with client_for(found, client) as session:
        if package:
            answer = await releases.tier0(session, package, found, cache or WebCache())
            if answer is not None:
                taint(op_id)
                return Finding(sanitize_text(answer.text, found.max_page_chars), answer.sources, "tier0")
        backend, hits, _skipped = await search.search(session, query, found, health or canary())
    lines, sources = _hit_lines(hits, found)
    taint(op_id)
    text = "\n".join([f"Web search ({backend}) for: {sanitize_text(query, 200)}", *lines]) if lines else ""
    return Finding(text or f"Web search ({backend}) found nothing on the allowlist for that query.",
                   tuple(sources), backend)


async def package_records(op_id: str, package: str, *, client: Any = None,
                          cache: Optional[WebCache] = None) -> Optional[Finding]:
    """Tier 0 alone (no search after it), as *op_id*: the package's PyPI
    record and GitHub release notes, or None when it has none. Counts
    against the op's budget like a search."""
    found = _found()
    spend(op_id, found)
    async with client_for(found, client) as session:
        answer = await releases.tier0(session, package, found, cache or WebCache())
    if answer is None:
        return None
    taint(op_id)
    return Finding(sanitize_text(answer.text, found.max_page_chars), answer.sources, "tier0")


async def web_fetch(op_id: str, url: str, *, client: Any = None, cache: Optional[WebCache] = None) -> Finding:
    """Fetch *url* as *op_id* under the guard and cache; its text."""
    found = _found()
    async with client_for(found, client) as session:
        got = await cached_fetch(session, url, found, cache or WebCache())
    if got.status != 200:
        raise guard.WebRefused("status", f"{url} answered {got.status}")
    taint(op_id)
    text = extract_text(got.body.decode("utf-8", errors="replace"), found.max_page_chars)
    note = " [community source]" if got.tier == 2 else ""
    return Finding(f"{got.url}{note}\n{text}", got.hops, "fetch")


async def refusal_as_value(work: Awaitable[Finding]) -> Any:
    """*work*'s finding, or the policy refusal it raised, returned rather
    than raised: a refusal is policy, not a broken server, so a circuit
    breaker around this must not count it. Every other error propagates."""
    try:
        return await work
    except (ResearchRefused, guard.WebRefused) as refused:
        return refused


class client_for:
    """A guarded session for one call, or the caller's own (left open)."""

    def __init__(self, found: policy.WebPolicy, given: Any = None) -> None:
        self._given, self._found, self._made = given, found, None

    async def __aenter__(self) -> Any:
        if self._given is not None:
            return self._given
        self._made = guard.session(self._found)
        return self._made

    async def __aexit__(self, *exc: Any) -> None:
        if self._made is not None:
            await self._made.close()


def reset_for_tests() -> None:
    global _BUDGET
    _BUDGET = Budget()


__all__ = ["Budget", "Finding", "ResearchRefused", "TAINT", "client_for", "extract_text", "kept", "package_records", "refusal_as_value",
           "reset_for_tests", "spend", "taint", "web_fetch", "web_search"]
