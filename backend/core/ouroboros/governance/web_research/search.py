"""Search backends, asked in policy order, each failing loudly.

A backend returns its hits or raises :class:`canary.BackendFailure` saying
why (``rate_limited``, ``parse_failed``, ``unreachable``). An empty list
means the backend answered, in a shape it could read, and found nothing.
"Could not read the page" is never reported as "nothing found".

:func:`search` asks the backends in ``web_research.backend_order``: one
without its key is skipped, one the canary is resting is skipped, the first
that answers wins. Every request goes through :mod:`guard` (the backend's
own endpoint host is the only extra host it may reach).
"""
from __future__ import annotations

import html as html_lib
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlsplit

from backend.core.ouroboros.governance.web_research import guard
from backend.core.ouroboros.governance.web_research.canary import (
    PARSE_FAILED, RATE_LIMITED, UNREACHABLE, BackendFailure, Canary,
)
from backend.core.ouroboros.governance.web_research.policy import WebPolicy

_LIMITED = (429, 503)
# DuckDuckGo's HTML results: the anchor, then its snippet. The page says
# "No results." in a ``no-results`` block when it found nothing.
_DDG_HIT = re.compile(r'class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>',
                      re.DOTALL)
_DDG_EMPTY = re.compile(r'class="no-results"|No\s+results\.', re.IGNORECASE)
_DDG_PAGE = re.compile(r'class="results?\b|id="links"', re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Hit:
    """One search result as the backend gave it."""

    title: str
    url: str
    snippet: str


def _text(raw: str, limit: int) -> str:
    clean = " ".join(html_lib.unescape(_TAG.sub("", raw or "")).split())
    return clean[:limit]


def _status(backend: str, fetched: guard.Fetched) -> None:
    if fetched.status in _LIMITED:
        raise BackendFailure(RATE_LIMITED, f"{backend} answered {fetched.status}")
    if fetched.status != 200:
        raise BackendFailure(UNREACHABLE, f"{backend} answered {fetched.status}")


def parse_brave(body: bytes, found: WebPolicy) -> List[Hit]:
    """Brave's JSON results; raises ``parse_failed`` on any other shape."""
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            raise TypeError(f"a {type(data).__name__}, not an object")
        rows = data["web"]["results"] if "web" in data else []  # no "web": Brave found nothing
        if not isinstance(rows, list):
            raise TypeError("web.results is not a list")
        return [Hit(_text(r.get("title", ""), found.max_snippet_chars), str(r["url"]),
                    _text(r.get("description", ""), found.max_snippet_chars)) for r in rows]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BackendFailure(PARSE_FAILED, f"brave: {type(exc).__name__}: {exc}") from exc


def _ddg_target(href: str) -> str:
    href = html_lib.unescape(href)
    wrapped = parse_qs(urlsplit(href).query).get("uddg")
    return wrapped[0] if wrapped else href


def parse_duckduckgo(body: bytes, found: WebPolicy) -> List[Hit]:
    """DuckDuckGo's HTML results. A page with no hits is "nothing found"
    only when it says so; any other page is ``parse_failed`` (the canary)."""
    page = body.decode("utf-8", errors="replace")
    hits = [Hit(_text(title, found.max_snippet_chars), _ddg_target(href), _text(snippet, found.max_snippet_chars))
            for href, title, snippet in _DDG_HIT.findall(page)]
    if hits or (_DDG_EMPTY.search(page) and _DDG_PAGE.search(page)):
        return hits
    raise BackendFailure(PARSE_FAILED, f"duckduckgo: no results and no 'no results' marker in {len(page)} bytes")


def _key(backend: str, found: WebPolicy) -> Optional[str]:
    """The backend's key from its environment variable; "" when it needs none."""
    name = found.key_envs.get(backend)
    if name is None:
        return ""
    return os.environ.get(name, "").strip() or None


async def _ask_brave(client: Any, query: str, found: WebPolicy, key: str) -> List[Hit]:
    url = f"{found.endpoints['brave']}?{urlencode({'q': query, 'count': found.max_results * 3})}"
    got = await guard.fetch(client, url, found, {"Accept": "application/json", "X-Subscription-Token": key},
                            also=frozenset({found.endpoint_host("brave")}))
    _status("brave", got)
    return parse_brave(got.body, found)


async def _ask_duckduckgo(client: Any, query: str, found: WebPolicy, key: str) -> List[Hit]:
    got = await guard.fetch(client, found.endpoints["duckduckgo"], found, form={"q": query},
                            also=frozenset({found.endpoint_host("duckduckgo")}))
    _status("duckduckgo", got)
    return parse_duckduckgo(got.body, found)


ASK: Dict[str, Callable[[Any, str, WebPolicy, str], Awaitable[List[Hit]]]] = {
    "brave": _ask_brave, "duckduckgo": _ask_duckduckgo,
}


async def _try(backend: str, client: Any, query: str, found: WebPolicy, health: Canary, key: str) -> List[Hit]:
    try:
        hits = await ASK[backend](client, query, found, key)
    except BackendFailure as failure:
        health.failed(backend, failure)
        raise
    except guard.WebRefused:
        raise
    except Exception as exc:  # noqa: BLE001 -- a network error is the backend unreachable, said
        failure = BackendFailure(UNREACHABLE, f"{backend}: {type(exc).__name__}: {exc}")
        health.failed(backend, failure)
        raise failure from exc
    health.answered(backend)
    return hits


async def search(client: Any, query: str, found: WebPolicy, health: Canary) -> Tuple[str, List[Hit], List[str]]:
    """``(backend, hits, skipped)``: the first backend in policy order that
    answered, its hits, and why each one before it was passed over. Raises
    the last :class:`BackendFailure` when none answered."""
    skipped: List[str] = []
    last: Optional[BackendFailure] = None
    for backend in found.backend_order:
        key = _key(backend, found)
        if key is None:
            skipped.append(f"{backend}: no {found.key_envs[backend]}")
        elif not health.usable(backend):
            skipped.append(f"{backend}: {health.state(backend)}, resting")
        else:
            try:
                return backend, await _try(backend, client, query, found, health, key), skipped
            except BackendFailure as failure:
                last = failure
                skipped.append(f"{backend}: {failure.reason}")
    raise last or BackendFailure(UNREACHABLE, "no search backend could be asked (" + "; ".join(skipped) + ")")


__all__ = ["ASK", "Hit", "parse_brave", "parse_duckduckgo", "search"]
