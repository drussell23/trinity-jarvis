"""Fetched pages, kept so the same question does not hit the network twice.

One JSON file per URL, named by the SHA-256 of the URL, in the private
StateDirs cache folder ``web_research`` (0700 folder, 0600 files, written
whole through :func:`state_dirs.atomic_update_json`). An entry younger than
``cache_ttl_s`` is served as it is; an older one is revalidated with its
``ETag`` / ``Last-Modified`` and served again on ``304``. Only successful
(200) responses are kept. Every file operation runs on a worker thread.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from backend.core.ouroboros.governance.web_research.guard import Fetched

FOLDER = ("web_research",)
_VALIDATORS = (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since"))


def _folder() -> Path:
    from backend.core import state_dirs
    return state_dirs.get().ensure("cache", *FOLDER)


def key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


class WebCache:
    """The cache (module docstring). *folder* and *clock* are for tests."""

    def __init__(self, *, folder: Optional[Callable[[], Path]] = None, clock: Callable[[], float] = time.time) -> None:
        self._folder, self._clock = folder or _folder, clock

    def _path(self, url: str) -> Path:
        return self._folder() / f"{key(url)}.json"

    def _load(self, url: str) -> Optional[Dict[str, Any]]:
        try:
            entry = json.loads(self._path(url).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return entry if isinstance(entry, dict) and entry.get("url") == url else None

    async def get(self, url: str) -> Optional[Dict[str, Any]]:
        """The kept entry for *url*, or None. NEVER raises."""
        try:
            return await asyncio.to_thread(self._load, url)
        except Exception:  # noqa: BLE001 -- a cache that cannot be read is a miss
            return None

    def fresh(self, entry: Optional[Dict[str, Any]], ttl_s: float) -> bool:
        return bool(entry) and self._clock() - float(entry.get("fetched_at", 0)) < ttl_s

    @staticmethod
    def validators(entry: Optional[Dict[str, Any]]) -> Dict[str, str]:
        """The conditional-request headers an old entry earns."""
        if not entry:
            return {}
        return {header: str(entry[name]) for name, header in _VALIDATORS if entry.get(name)}

    def _store(self, requested: str, got: Fetched) -> None:
        entry = {"url": requested, "final_url": got.url, "status": got.status, "tier": got.tier,
                 "etag": got.headers.get("ETag", ""), "last_modified": got.headers.get("Last-Modified", ""),
                 "content_type": got.headers.get("Content-Type", ""), "fetched_at": self._clock(),
                 "truncated": got.truncated, "body": got.body.decode("utf-8", errors="replace")}
        self._rewrite(requested, entry)

    async def put(self, requested: str, got: Fetched) -> bool:
        """Keep a 200 response; whether it was kept. NEVER raises."""
        if got.status != 200:
            return False
        try:
            await asyncio.to_thread(self._store, requested, got)
            return True
        except Exception:  # noqa: BLE001 -- a full disk costs a refetch, not the answer
            return False

    def _rewrite(self, url: str, entry: Dict[str, Any]) -> None:
        from backend.core import state_dirs
        state_dirs.atomic_update_json(self._path(url), lambda _old: entry)

    async def touch(self, url: str, entry: Dict[str, Any]) -> Dict[str, Any]:
        """A revalidated (304) entry, fresh again from now. NEVER raises."""
        entry = dict(entry, fetched_at=self._clock())
        try:
            await asyncio.to_thread(self._rewrite, url, entry)
        except Exception:  # noqa: BLE001 -- the page is still good; it is revalidated next time
            pass
        return entry

    @staticmethod
    def as_fetched(entry: Dict[str, Any]) -> Fetched:
        """A kept entry in the shape a live response has."""
        headers = {"Content-Type": str(entry.get("content_type", "")), "X-Web-Research-Cache": "hit"}
        return Fetched(url=str(entry.get("final_url") or entry["url"]), status=200, headers=headers,
                       body=str(entry.get("body", "")).encode("utf-8"), tier=int(entry.get("tier", 0)),
                       hops=(str(entry["url"]),), truncated=bool(entry.get("truncated")))


async def cached_fetch(client: Any, url: str, found: Any, cache: WebCache) -> Fetched:
    """:func:`guard.fetch` through the cache (module docstring). The guard
    runs on every network request; a fresh hit makes none."""
    from backend.core.ouroboros.governance.web_research import guard
    guard.check_url(url, found)  # policy can shrink the allowlist after a page was kept
    entry = await cache.get(url)
    if cache.fresh(entry, found.cache_ttl_s):
        return cache.as_fetched(entry)
    got = await guard.fetch(client, url, found, headers=cache.validators(entry))
    if got.status == 304 and entry:
        return cache.as_fetched(await cache.touch(url, entry))
    await cache.put(url, got)
    return got


__all__ = ["FOLDER", "WebCache", "cached_fetch", "key"]
