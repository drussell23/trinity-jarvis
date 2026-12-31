"""site_origin -- a web site, as one permission names it: scheme, host and port (RFC 6454).

The site the user asked for and the address a browser window shows are read by this one strict
reader, so the two can be compared exactly. What could be read two ways is no site at all: a name
before an ``@``, a backslash or a space, a number written another way (``127.1``), letters that
stand for other letters (``faß`` for ``fass``). Hosts are compared as ``protected_domains`` compares
them. This Mac and the home network are not sites; which schemes, networks and names is the
policy's (``vision_egress.site_permission``).

It sees a name, not where the name leads: a public name that points at the home network looks public.
No error repeats the address.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any, FrozenSet, Mapping, Optional, Tuple, Union
from urllib.parse import SplitResult, urlsplit

from backend.vision import protected_domains

DEFAULT_PORTS = {"https": 443, "http": 80}
#: One label of a host name: letters, digits and inner hyphens.
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
#: A last label a browser would read as part of a number.
_NUMBER = re.compile(r"(?:\d+|0x[0-9a-f]*)\Z")
_STEP = re.compile(r"[/!.]+")
Network = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]


class NotASite(ValueError):
    """The address names no site a permission can be for (:attr:`reason`)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Origin:
    scheme: str
    host: str                                         # lowercase ASCII
    port: int


@dataclass(frozen=True)
class Limits:
    schemes: Tuple[str, ...]
    private_networks: Tuple[Network, ...]
    private_names: Tuple[str, ...]
    private_steps: FrozenSet[str]


def declared() -> Mapping[str, Any]:
    """The policy's ``vision_egress.site_permission``. Raises when it is not there. Blocking."""
    from backend.core import policy_file
    return policy_file.section("vision_egress")["site_permission"]


def limits() -> Limits:
    said = declared()
    return Limits(tuple(s.lower() for s in said["schemes"]),
                  tuple(ipaddress.ip_network(n) for n in said["private_networks"]),
                  tuple(n.lower() for n in said["private_names"]),
                  frozenset(s.casefold() for s in said["private_steps"]))


def _split(address: Optional[str]) -> SplitResult:
    text = str(address or "")
    if any(c <= " " or c in "\\\x7f" for c in text):
        raise NotASite("characters")
    try:
        return urlsplit(text)
    except ValueError:
        raise NotASite("host") from None


def _name(host: str) -> str:
    """*host* in the one form it is compared in, when it has only one."""
    try:
        name = protected_domains.host_of(host)
        same = name.encode("ascii").decode("idna") == host.rstrip(".").lower() or name == host.rstrip(".").lower()
    except (ValueError, UnicodeError):
        raise NotASite("host") from None
    labels = name.split(".")
    if not same or len(labels) < 2 or not all(_LABEL.match(label) for label in labels):
        raise NotASite("host")
    return name


def _number(name: str) -> Optional[ipaddress.IPv4Address]:
    """The address *name* is, written the plain way; None when it is a name."""
    if not _NUMBER.match(name.rsplit(".", 1)[-1]):
        return None
    try:
        return ipaddress.IPv4Address(name)
    except ValueError:
        raise NotASite("host") from None


def _is_private(host: str, known: Limits) -> bool:
    if any(host == name or host.endswith("." + name) for name in known.private_names):
        return True
    number = _number(host) if "." in host else None
    return number is not None and any(number in network for network in known.private_networks)


def _port(split: SplitResult) -> int:
    try:
        port = DEFAULT_PORTS.get(split.scheme) if split.port is None else split.port
    except ValueError:
        raise NotASite("port") from None
    if not port:
        raise NotASite("port")
    return port


def of(address: Optional[str], known: Limits) -> Origin:
    """The site of *address*. Raises :class:`NotASite`."""
    split = _split(address)
    if split.scheme not in known.schemes:
        raise NotASite("scheme")
    if "@" in split.netloc:
        raise NotASite("userinfo")
    host = split.hostname or ""
    if _is_private(host.rstrip("."), known):
        raise NotASite("private_network")
    return Origin(split.scheme, _name(host), _port(split))


def named(host: str, known: Limits) -> Origin:
    """The site a bare *host* names: at its secure address. Raises :class:`NotASite`."""
    if any(mark in host for mark in "/@:?#"):
        raise NotASite("host")
    return of(f"https://{host}", known)


def private_page(address: str, known: Limits) -> bool:
    """Whether a whole step of the address's path is one of the policy's private steps (``/login``,
    ``/account/checkout``) -- in the part after ``#`` too, where some sites keep their pages."""
    split = _split(address)
    steps = [s for part in (split.path, split.fragment) for s in _STEP.split(protected_domains.path_of(part))]
    return not known.private_steps.isdisjoint(steps)


__all__ = ["Limits", "NotASite", "Origin", "declared", "limits", "named", "of", "private_page"]
