"""The one way governed web research reaches the network.

Three things a fetcher must hold, on EVERY request it makes -- the first URL
and each redirect hop alike:

* **https only.** A redirect to ``http://`` is refused, not followed.
* **allowlisted host** (``web_research.allowlist``; :meth:`WebPolicy.tier`).
* **a public address.** :class:`GuardedResolver` is the resolver the
  connection itself uses, and it drops loopback, private (RFC 1918, ULA),
  link-local (cloud metadata lives there), multicast, reserved and
  unspecified addresses. Checking a name and then letting the connector
  resolve it again is the DNS-rebinding hole: here the check IS the
  resolution, so there is nothing to race.

A caller outside O+V's research (the assistant's own web reader) passes its
own host rule (:func:`open_web`) instead of the allowlist; the address and
per-hop checks are the same for everyone. A URL whose host is an IP literal
is checked at the URL, because a connector never resolves a literal.

Redirects are followed by hand (``allow_redirects=False``), at most
``max_redirects``. A body is read to ``max_fetch_bytes`` and no further.
A refusal raises :class:`WebRefused` with a short ``reason`` a caller can
show and test (``scheme``, ``host``, ``address``, ``redirects``, ``status``).
"""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Tuple
from urllib.parse import urljoin, urlsplit

from backend.core.ouroboros.governance.web_research.policy import WebPolicy

_REDIRECTS = (301, 302, 303, 307, 308)
_HTTPS = frozenset({"https"})
OUTSIDE_TIER = 3  # a host the open-web rule let through: no allowlist vouches for it


class WebRefused(Exception):
    """A request governed research will not make (module docstring)."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason, self.detail = reason, detail


def restricted(address: str) -> bool:
    """True for every address a research fetch must never reach."""
    try:
        ip = ipaddress.ip_address(address)  # a scope id (fe80::1%en0) parses on Python 3.9+
    except ValueError:
        return True  # not an address at all: never connect to it
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified or not ip.is_global)


def _host(url: str, schemes: FrozenSet[str]) -> str:
    """The URL's host after the checks every rule shares: scheme,
    no credentials, a host, and no restricted IP literal."""
    parts = urlsplit(url or "")
    if parts.scheme not in schemes:
        raise WebRefused("scheme", f"{parts.scheme or 'no'} scheme in {url!r} ({'/'.join(sorted(schemes))} only)")
    host = parts.hostname or ""  # urlsplit lowercases it
    if parts.username or parts.password or not host:
        raise WebRefused("host", f"credentials or no host in {url!r}")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    if restricted(host):
        raise WebRefused("address", f"{host} is an address research may not reach")
    return host


def check_url(url: str, found: WebPolicy, also: FrozenSet[str] = frozenset()) -> Tuple[str, int]:
    """``(host, tier)`` for a URL this package may request; raises
    :class:`WebRefused` otherwise. *also* names exact hosts allowed for this
    one request (a search backend's own endpoint, tier 1). Pure: no network."""
    host = _host(url, _HTTPS)
    tier = 1 if host in also else found.tier(host)
    if not tier:
        raise WebRefused("host", f"{host or url!r} is not on web_research.allowlist")
    return host, tier


def open_web(domains: Tuple[str, ...] = (), schemes: FrozenSet[str] = frozenset({"http", "https"})) -> Callable[[str], int]:
    """A host rule for a reader of the open web: any host (or only *domains*
    and their subdomains, when given), tier :data:`OUTSIDE_TIER`. The
    address and redirect checks still apply."""
    wanted = tuple(d.lower().strip(".") for d in domains if d)

    def check(url: str) -> int:
        host = _host(url, schemes)
        if wanted and not any(host == d or host.endswith("." + d) for d in wanted):
            raise WebRefused("host", f"{host} is not on this reader's domain list")
        return OUTSIDE_TIER
    return check


@dataclass(frozen=True)
class Limits:
    """The two bounds :func:`fetch` reads (a :class:`WebPolicy` has both)."""

    max_redirects: int
    max_fetch_bytes: int


class GuardedResolver:
    """aiohttp's resolver contract, with every restricted address removed
    (module docstring). Delegates the lookup to aiohttp's own resolver."""

    def __init__(self, inner: Any = None) -> None:
        self._inner = inner  # aiohttp's own is made on first use: it needs a running loop

    def _lookup(self) -> Any:
        if self._inner is None:
            from aiohttp.resolver import ThreadedResolver
            self._inner = ThreadedResolver()
        return self._inner

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> List[Dict[str, Any]]:
        found = await self._lookup().resolve(host, port, family)
        public = [entry for entry in found if not restricted(str(entry.get("host", "")))]
        if not public:
            raise WebRefused("address", f"{host} resolves only to addresses research may not reach")
        return public

    async def close(self) -> None:
        if self._inner is not None:
            await self._inner.close()


@dataclass(frozen=True)
class Fetched:
    """One governed response: where it ended, its status, headers and the
    (bounded) body, and every URL it passed through."""

    url: str
    status: int
    headers: Mapping[str, str]
    body: bytes
    tier: int
    hops: Tuple[str, ...] = field(default_factory=tuple)
    truncated: bool = False


def connector(*, resolver: Any = None, limit: int = 100) -> Any:
    """An aiohttp connector that can only reach public addresses."""
    import aiohttp
    return aiohttp.TCPConnector(resolver=resolver or GuardedResolver(), ssl=True, limit=limit)


def session(found: WebPolicy, *, resolver: Any = None) -> Any:
    """An aiohttp session on :func:`connector`, with the policy's timeout
    and user agent. The caller closes it."""
    import aiohttp
    return aiohttp.ClientSession(connector=connector(resolver=resolver),
                                 timeout=aiohttp.ClientTimeout(total=found.timeout_s),
                                 headers={"User-Agent": found.user_agent})


async def _read(response: Any, limit: int) -> Tuple[bytes, bool]:
    body = await response.content.read(limit + 1)
    return body[:limit], len(body) > limit


async def _one(client: Any, url: str, headers: Mapping[str, str], found: WebPolicy,
               form: Optional[Mapping[str, str]]) -> Tuple[Any, bytes, bool]:
    method = client.post if form is not None else client.get
    extra = {"data": dict(form)} if form is not None else {}
    async with method(url, allow_redirects=False, headers=dict(headers), **extra) as response:
        if response.status in _REDIRECTS:
            return response, b"", False
        body, truncated = await _read(response, found.max_fetch_bytes)
        return response, body, truncated


async def fetch(client: Any, url: str, found: Any, headers: Optional[Mapping[str, str]] = None, *,
                form: Optional[Mapping[str, str]] = None, also: FrozenSet[str] = frozenset(),
                rule: Optional[Callable[[str], int]] = None) -> Fetched:
    """GET *url* (POST *form* when given) under the guard (module
    docstring), following redirects by hand -- a redirect is always a GET.
    *found* gives the bounds (:class:`Limits`, or the policy); *rule* the
    host rule, the policy allowlist (plus *also*) when not given. Returns
    the final response; raises :class:`WebRefused`."""
    rule = rule or (lambda u: check_url(u, found, also)[1])
    hops: List[str] = []
    for _ in range(found.max_redirects + 1):
        tier = rule(url)
        hops.append(url)
        response, body, truncated = await _one(client, url, headers or {}, found, form)
        form = None
        if response.status not in _REDIRECTS:
            return Fetched(url=url, status=response.status, headers=dict(response.headers), body=body,
                           tier=tier, hops=tuple(hops), truncated=truncated)
        location = response.headers.get("Location", "")
        if not location:
            raise WebRefused("status", f"{response.status} from {url} with no Location")
        url = urljoin(url, location)
    raise WebRefused("redirects", f"more than {found.max_redirects} redirects from {hops[0]}")


__all__ = ["Fetched", "GuardedResolver", "Limits", "OUTSIDE_TIER", "WebRefused", "check_url", "connector", "fetch",
           "open_web", "restricted", "session"]
