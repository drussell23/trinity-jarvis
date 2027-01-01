"""Tier 0: what a package's own records say, before any search.

PyPI's JSON (``web_research.tier0.pypi_json``) names the project's homepage,
source and changelog URLs. When one of them is a GitHub repository, its
Releases API (``tier0.github_releases``) gives the latest release notes.
Both are structured, versioned answers from the package's publisher; a
search result is someone's page about it. Every request goes through the
guard and the cache like any other.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit

from backend.core.ouroboros.governance.web_research import guard
from backend.core.ouroboros.governance.web_research.cache import WebCache, cached_fetch
from backend.core.ouroboros.governance.web_research.policy import WebPolicy

# PEP 508 names: letters, digits, ., _, - (normalized by PyPI itself).
_PACKAGE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?$")
_GITHUB = re.compile(r"^/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?(?:$|/)")


@dataclass(frozen=True)
class Tier0Answer:
    """What the package's records said, and the URLs it came from."""

    package: str
    text: str
    sources: Tuple[str, ...] = field(default_factory=tuple)


def valid_package(name: str) -> bool:
    return bool(_PACKAGE.match(name or ""))


def github_repo(urls: List[str]) -> Optional[Tuple[str, str]]:
    """``(owner, repo)`` of the first github.com repository URL, if any."""
    for url in urls:
        parts = urlsplit(str(url or ""))
        if (parts.hostname or "").lower() not in ("github.com", "www.github.com"):
            continue
        match = _GITHUB.match(parts.path or "")
        if match:
            return match.group(1), match.group(2)
    return None


def _json(got: guard.Fetched) -> Any:
    if got.status != 200:
        return None
    try:
        return json.loads(got.body.decode("utf-8", errors="replace"))
    except ValueError:
        return None


def project_info(document: Any) -> Optional[Dict[str, Any]]:
    """The fields Tier 0 reads from a PyPI JSON document (version, summary,
    requires_python, description, urls); None for any other shape or a
    document without a version."""
    info = document.get("info") if isinstance(document, dict) else None
    if not isinstance(info, dict) or not info.get("version"):
        return None
    named = info.get("project_urls") if isinstance(info.get("project_urls"), dict) else {}
    urls = [u for u in named.values() if isinstance(u, str) and u]
    urls += [info[k] for k in ("home_page", "project_url") if isinstance(info.get(k), str) and info[k]]
    text = {k: str(info.get(k) or "") for k in ("version", "summary", "requires_python", "description")}
    return dict(text, urls=list(dict.fromkeys(urls)))


def _pypi_lines(package: str, info: Dict[str, Any], found: WebPolicy) -> List[str]:
    lines = [f"# {package} {info['version']} (PyPI)", f"Summary: {info['summary']}"]
    if info["requires_python"]:
        lines.append(f"Requires Python: {info['requires_python']}")
    if info["urls"]:
        lines.append("Project links: " + ", ".join(info["urls"][:8]))
    return lines + ["", info["description"][: found.max_page_chars]]


def release_lines(releases: Any, found: WebPolicy) -> List[str]:
    """The newest releases as text, bounded by policy."""
    if not isinstance(releases, list):
        return []
    lines: List[str] = []
    for item in releases[: found.releases_count]:
        if not isinstance(item, dict):
            continue
        head = " · ".join(str(item.get(k) or "") for k in ("tag_name", "published_at") if item.get(k))
        body = " ".join(str(item.get("body") or "").split())[: found.max_snippet_chars]
        lines.append(f"- {head}: {body}" if body else f"- {head}")
    return lines


async def tier0(client: Any, package: str, found: WebPolicy, cache: WebCache) -> Optional[Tier0Answer]:
    """The package's own answer, or None when its records have none (then
    the caller searches). Raises :class:`guard.WebRefused` only for a policy
    refusal; an unknown package is None."""
    if not valid_package(package):
        return None
    pypi_url = found.pypi_json.format(package=quote(package))
    info = project_info(_json(await cached_fetch(client, pypi_url, found, cache)))
    if info is None:
        return None
    lines, sources = _pypi_lines(package, info, found), [pypi_url]
    repo = github_repo(info["urls"])
    if repo is not None:
        rel_url = found.github_releases.format(owner=quote(repo[0]), repo=quote(repo[1]), count=found.releases_count)
        notes = release_lines(_json(await cached_fetch(client, rel_url, found, cache)), found)
        if notes:
            lines += ["", f"Latest releases of {repo[0]}/{repo[1]} on GitHub:", *notes]
            sources.append(rel_url)
    return Tier0Answer(package=package, text="\n".join(lines), sources=tuple(sources))


__all__ = ["Tier0Answer", "github_repo", "project_info", "release_lines", "tier0", "valid_package"]
