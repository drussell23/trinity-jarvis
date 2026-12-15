"""protected_domains - which web pages a capture stream must never show (Privacy Layer 1b: the rules).

A browser is one application, and what it shows is not one thing: the same
window is a search result now and a bank a moment later. The capture scope
(``capture_scope``) decides by application; this decides by PAGE, so that a
browser window showing a protected page can be left out of a stream as a
window. This module is only the rules and the verdict on one address. It
captures nothing and asks no browser anything.

WHAT IS PROTECTED
-----------------
* The policy's categories (``vision_loop.capture.scope.protected_domains``):
  generic, public names only -- sign-in and token pages, password vaults,
  banks and tax, health portals, private mail and messaging.
* The user's own additions, in a private file that is never in the
  repository (``local_file`` in the config folder, mode 0600). Absent: there
  are none. Present but unreadable or malformed: :class:`Unreadable` -- the
  caller then captures no browser window at all.

HOW AN ADDRESS IS JUDGED
------------------------
Never by substring. An address is parsed (RFC 3986), its host normalised
(lowercase, no trailing dot, IDNA: an international name and its punycode
form are one host) and its path decoded and resolved. Then:

* a SITE rule ``host`` matches that host and every subdomain of it
  (``host == rule or host.endswith("." + rule)``): ``chase.com`` matches
  ``secure.chase.com`` and neither ``notchase.com`` nor ``chase.com.evil.io``;
* a site rule ``host/path`` matches it only under that path;
* a PATH rule (``/login``) matches any host under that path. "Under" is by
  whole segments: ``/login`` and ``/login/next``, never ``/loginhelp``.

Three verdicts, and only one lets a window be seen (:data:`CLEAR`): an
http(s) address with a host that no rule matches. :data:`PROTECTED` names the
category that matched. Anything else -- no address, another scheme, a host
that cannot be normalised -- is :data:`UNCONFIRMED`, and is treated as
protected by every caller.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import posixpath
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import unquote, urlsplit

CLEAR, PROTECTED, UNCONFIRMED = "clear", "protected", "unconfirmed"

#: The schemes whose addresses name a host a rule can be held against.
WEB = ("http", "https")

#: The category of a rule from the user's private file.
PERSONAL = "personal"


class Unreadable(RuntimeError):
    """The rules cannot be read: no browser window is captured."""


@dataclass(frozen=True)
class Site:
    host: str                                  # normalised (see host_of)
    path: str                                  # "" (the whole host) or a normalised path it must be under
    category: str


@dataclass(frozen=True)
class Rules:
    sites: Tuple[Site, ...] = ()
    paths: Tuple[Tuple[str, str], ...] = ()     # (a normalised path, its category)

    def __add__(self, other: "Rules") -> "Rules":
        return Rules(self.sites + other.sites, self.paths + other.paths)


# ------------------------------------------------------------------ normal forms
def host_of(name: str) -> str:
    """*name* as a host is compared: lowercase, without a trailing dot, each
    label in its ASCII (punycode) form. Raises ValueError when it is not a
    host name."""
    text = str(name).strip().rstrip(".").lower()
    if not text or any(mark in text for mark in "/@:? #\\"):
        raise ValueError(f"not a host name: {name!r}")
    try:
        return text.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError(f"not a host name: {name!r} ({exc})") from None


def path_of(text: str) -> str:
    """*text* as a path is compared: percent-decoded, case folded, its dot
    segments and doubled slashes resolved, no trailing slash ("" for the root)."""
    decoded = unquote(str(text)).casefold()
    resolved = posixpath.normpath("/" + decoded.lstrip("/"))
    return "" if resolved in ("/", ".") else resolved


def under(path: str, rule: str) -> bool:
    """Is the normalised *path* at or under the normalised *rule*, by whole segments?"""
    return not rule or path == rule or path.startswith(rule + "/")


# ------------------------------------------------------------------ the rules
def _names(raw: Any, where: str) -> List[str]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)) or not all(isinstance(one, str) and one.strip() for one in raw):
        raise Unreadable(f"{where} is not a list of names")
    return [one.strip() for one in raw]


def _site(entry: str, category: str, where: str) -> Site:
    host, slash, rest = entry.partition("/")
    try:
        return Site(host_of(host), path_of(rest) if slash else "", category)
    except ValueError as exc:
        raise Unreadable(f"{where}: {exc}") from None


def _path(entry: str, category: str, where: str) -> Tuple[str, str]:
    path = path_of(entry) if entry.startswith("/") else ""
    if not path:
        raise Unreadable(f"{where}: a path rule starts with / and names a path, not {entry!r}")
    return path, category


def category_rules(category: str, raw: Any, where: str) -> Rules:
    """One category's rules (``{sites: [...], paths: [...]}``, either may be left out)."""
    if not isinstance(raw, Mapping) or set(raw) - {"sites", "paths"}:
        raise Unreadable(f"{where} is not a mapping of sites and paths")
    sites = tuple(_site(entry, category, where) for entry in _names(raw.get("sites"), f"{where}.sites"))
    paths = tuple(_path(entry, category, where) for entry in _names(raw.get("paths"), f"{where}.paths"))
    return Rules(sites, paths)


def _declared() -> Mapping[str, Any]:
    """The policy's ``vision_loop.capture.scope.protected_domains``."""
    from backend.core import policy_file

    where = "vision_loop.capture.scope.protected_domains"
    try:
        capture = policy_file.section("vision_loop").get("capture")
    except Exception as exc:  # noqa: BLE001 -- the rules cannot be read: no browser window is captured
        raise Unreadable(f"the policy cannot be read ({exc})") from None
    scope = capture.get("scope") if isinstance(capture, Mapping) else None
    found = scope.get("protected_domains") if isinstance(scope, Mapping) else None
    if not isinstance(found, Mapping) or not isinstance(found.get("categories"), Mapping) or not found["categories"]:
        raise Unreadable(f"{where}.categories is not declared in the policy")
    return found


def personal_file(declared: Optional[Mapping[str, Any]] = None) -> Path:
    """Where the user's own additions live: the policy's ``local_file`` name
    in the config folder (``state_dirs``)."""

    name = (declared if declared is not None else _declared()).get("local_file")
    if not isinstance(name, str) or not name.strip() or Path(name).name != name:
        raise Unreadable("vision_loop.capture.scope.protected_domains.local_file is not a file name in the policy")
    return state_dirs.get().config_dir / name


def personal(path: Path) -> Rules:
    """The user's own rules in *path*. A file that is not there holds none;
    one that is there and cannot be read or is malformed is :class:`Unreadable`."""
    from backend.core import policy_file

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Rules()
    except (OSError, UnicodeError) as exc:
        raise Unreadable(f"{path.name} is there and cannot be read ({exc})") from None
    try:
        raw = policy_file.parse_strict(text)
    except Exception as exc:  # noqa: BLE001 -- any parse failure: the file does not say what it protects
        raise Unreadable(f"{path.name} is malformed ({exc})") from None
    return category_rules(PERSONAL, {} if raw is None else raw, path.name)


def rules() -> Rules:
    """Every rule in force now: the policy's categories and the user's own.
    Blocking (one small file read). Raises :class:`Unreadable`."""
    declared = _declared()
    found = Rules()
    for name, raw in declared["categories"].items():
        found += category_rules(str(name), raw, f"vision_loop.capture.scope.protected_domains.categories.{name}")
    return found + personal(personal_file(declared))


# ------------------------------------------------------------------ the verdict
def _parts(address: Optional[str]) -> Optional[Tuple[str, str]]:
    """The normalised (host, path) of an http(s) *address*; None when it has none."""
    try:
        split = urlsplit(str(address or "").strip())
        if split.scheme.lower() not in WEB or not split.hostname:
            return None
        return host_of(split.hostname), path_of(split.path)
    except ValueError:
        return None


def verdict(address: Optional[str], known: Rules) -> Tuple[str, str]:
    """``(CLEAR, "")``, ``(PROTECTED, category)`` or ``(UNCONFIRMED, why)`` for one address."""
    parts = _parts(address)
    if parts is None:
        return UNCONFIRMED, "not an http(s) address with a host"
    host, path = parts
    for site in known.sites:
        if (host == site.host or host.endswith("." + site.host)) and under(path, site.path):
            return PROTECTED, site.category
    for rule, category in known.paths:
        if under(path, rule):
            return PROTECTED, category
    return CLEAR, ""


def may_be_seen(addresses: Iterable[Optional[str]], known: Rules) -> bool:
    """May a window showing these addresses be captured? Only when there is
    at least one and every one is :data:`CLEAR`."""
    found = [verdict(address, known)[0] for address in addresses]
    return bool(found) and all(one == CLEAR for one in found)


__all__ = ["CLEAR", "PERSONAL", "PROTECTED", "UNCONFIRMED", "Rules", "Site", "Unreadable", "category_rules",
           "host_of", "may_be_seen", "path_of", "personal", "personal_file", "rules", "under", "verdict"]
