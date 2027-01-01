"""sending_rule -- which windows on the screen may be in a picture that leaves this Mac.

Operator rule W2(a), 2026-12-29: JARVIS sees every window; banking, sign-in, mail and password
managers stay home, pixels and text both. This judges one window from what was read about it, with
one three-state answer (``egress_verdict``). Every check below must come out CONFIRMED_CLEAN; the
first sensitive one, else the first unknown one, is the window's answer and its reason.

* ``layer``: its level on the screen, from the policy (``system_layers``). The wallpaper and the
  menu bar are settled here, and nothing more is read of them;
* ``app``: it has a name, its signature holds and carries that name, and it is not protected
  (``protected_apps``), not of the policy's private classes, and not a mail app: one that says it
  opens ``mailto:`` links and not web pages, whatever it is called;
* ``page``: a browser (an app that says it opens web pages) is judged by its page. Every address the
  window shows is known and clear (``protected_domains``). While a page loads it has none;
* ``fields``: the window was read whole and holds no password field;
* ``secure_input``: its app does not hold the keyboard in secure entry. A terminal asking for a
  password has no password field: this is how it is known.

It reads nothing itself. Nothing it says names a page or a title.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Optional, Sequence, Tuple

from backend.core import policy_file, protected_apps
from backend.core.egress_verdict import CLEAN, Verdict, of_flag, sensitive, strictest, unknown
from backend.vision import protected_domains, system_layers


class Unreadable(RuntimeError):
    """The policy does not say what is private: nothing may be sent."""


class Kind(str, Enum):
    """What an app told macOS it opens."""
    BROWSER = "browser"
    MAIL = "mail"
    OTHER = "other"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class App:
    """A running app: the name it goes by, and the names its signature bears out."""
    bundle_id: Optional[str] = None
    signed_as: Optional[str] = None                   # in a signature that holds
    apple_signed: Optional[str] = None                # ... that Apple itself made
    kind: Kind = Kind.UNKNOWN


@dataclass(frozen=True)
class Rule:
    """The policy, read once for a picture."""
    private_apps: Tuple[str, ...]                     # bundle-id patterns, lowercased
    pages: protected_domains.Rules
    layers: Tuple[system_layers.Layer, ...]


def private_app_classes() -> Tuple[str, ...]:
    """The policy's ``vision_egress.sending.private_app_classes``. Raises :class:`Unreadable`."""
    where = "vision_egress.sending.private_app_classes"
    try:
        sending = policy_file.section("vision_egress").get("sending")
    except Exception as exc:  # noqa: BLE001 -- no policy: nothing is known to be sendable
        raise Unreadable(f"{where} cannot be read ({type(exc).__name__})") from None
    named: Any = sending.get("private_app_classes") if isinstance(sending, Mapping) else None
    if not isinstance(named, list) or not named or not all(isinstance(n, str) and n.strip() for n in named):
        raise Unreadable(f"{where} is not a list of bundle ids")
    return tuple(name.strip().lower() for name in named)


def rule() -> Rule:
    """The rule now. Raises :class:`Unreadable` when any part of the policy cannot be read. Blocking."""
    try:
        return Rule(private_app_classes(), protected_domains.rules(), system_layers.declared())
    except (protected_domains.Unreadable, system_layers.Unreadable) as exc:
        raise Unreadable(str(exc)) from None


def app_verdict(app: App, known: Rule) -> Verdict:
    name = (app.bundle_id or "").strip().lower()
    if not name:
        return unknown("app_unnamed")
    if protected_apps.is_protected_app(name):
        return sensitive("protected_app")
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in known.private_apps):
        return sensitive("private_app")
    if (app.signed_as or "").lower() != name:
        return unknown("app_unverified")
    if app.kind is Kind.UNKNOWN:
        return unknown("app_kind_unread")
    return sensitive("mail_app") if app.kind is Kind.MAIL else CLEAN


def words_verdict(app: App, known: Rule) -> Verdict:
    """Whether the words of an app's windows -- a title, a control's label -- may be told to a model,
    from the app alone: a window on a Space not in view has a title, and nothing more of it can be
    read. A browser's words are its page's, and which page that is is not known here."""
    by_app = app_verdict(app, known)
    return unknown("page_address_unread") if by_app == CLEAN and app.kind is Kind.BROWSER else by_app


def settled(layer: Optional[int], app: App, known: Rule) -> Optional[Verdict]:
    """The window's answer when its level or its app alone gives it; None: what it shows decides."""
    by_layer = system_layers.judge(layer, app.apple_signed, known.layers)
    if by_layer is not None:
        return by_layer
    by_app = app_verdict(app, known)
    return None if by_app == CLEAN else by_app


def page_verdict(app: App, addresses: Sequence[Optional[str]], known: Rule) -> Verdict:
    """What the addresses the window shows say. An app that is no browser has none to judge; one
    that names a page anyway is held to it."""
    said = [protected_domains.verdict(address, known.pages)[0] for address in addresses]
    if protected_domains.PROTECTED in said:
        return sensitive("protected_page")
    if not said:
        return unknown("page_address_unread") if app.kind is Kind.BROWSER else CLEAN
    return CLEAN if all(one == protected_domains.CLEAR for one in said) else unknown("page_not_known_clear")


def secure_input_verdict(pid: int, secure_input: Any) -> Verdict:
    """Whether the window's app holds the keyboard in secure entry (``secure_input.read()``)."""
    now = of_flag(getattr(secure_input, "enabled", None), private="secure_input", unread="secure_input_unread")
    if now != sensitive("secure_input"):
        return now
    holder = getattr(secure_input, "holder_pid", None)
    if holder is None:
        return unknown("secure_input_holder_unread")
    return now if holder == pid else CLEAN


def shown_verdict(app: App, addresses: Sequence[Optional[str]], fields: Verdict, known: Rule) -> Verdict:
    """What the window shows comes to, for one its level and app do not settle."""
    return strictest([page_verdict(app, addresses, known), fields])


__all__ = ["App", "Kind", "Rule", "Unreadable", "app_verdict", "page_verdict", "private_app_classes", "rule",
           "secure_input_verdict", "settled", "shown_verdict", "words_verdict"]
