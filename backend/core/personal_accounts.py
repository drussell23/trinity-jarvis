"""
personal_accounts - one view of the user's mail and calendars, across every account.

WHY
---
"What's on my calendar" was answered from ONE place: the Google API, and
only when that failed, the Mac's calendars (read-only), and only when that
failed, by sight. A meeting on the user's iCloud or work calendar was never
seen while Google answered; Mail.app's accounts were reached only by
screenshot; no event could be created anywhere but Google.

WHAT
----
Every account is a SOURCE, asked together, never as a fallback for another:

* Google (Gmail, Google Calendar) through the process's one API client
  (``google_workspace_agent.shared_workspace_client``);
* the Mac's own calendars (EventKit, ``system.apple_calendar``) and
  the Mac's Mail accounts (``system.apple_mail``).

Reads merge what every source returned. The same meeting or message reached
through two accounts (Google added to Calendar.app or Mail.app as well) is
ONE item -- matched by its iCalendar UID or its RFC 5322 Message-ID -- listing
every account it was seen in. A source that could not answer is named with
why (not signed in, access not allowed) beside what the others returned.

Writes go to ONE destination, the one the user named (a calendar, an
account, an address). Not named:

* an event goes where the user's own setting puts new events (Calendar's
  default calendar), or to Google Calendar when the Mac's calendars are not
  reachable;
* mail is sent from the user's only address; with several, nothing is
  guessed -- the result names the accounts and the brain asks which.

A message is sent only when it is one this command may send (approved,
signed, once: ``core.outbound_message``), whichever account carries it.
Everything here NEVER raises; failures come back as data.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

GOOGLE = "google"
APPLE = "apple"


def read_limit() -> int:
    """How many messages a mail read returns by default (``JARVIS_MAIL_READ_LIMIT``)."""
    try:
        return max(1, int(os.environ.get("JARVIS_MAIL_READ_LIMIT", "") or 10))
    except ValueError:
        return 10


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------

def parse_moment(value: Any) -> Optional[datetime]:
    """An ISO 8601 date or date-time as a zoned datetime (local time when it
    names no zone; a bare date is its start). None when it is not one."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day)
    else:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    return moment if moment.tzinfo is not None else moment.astimezone()


def _sortable(value: Any) -> str:
    moment = parse_moment(value)
    return moment.isoformat() if moment is not None else str(value or "")


# ---------------------------------------------------------------------------
# Google
# ---------------------------------------------------------------------------

async def _google():
    """The signed-in Google client, or None (with why) when Google cannot answer."""
    try:
        from backend.neural_mesh.agents.google_workspace_agent import shared_workspace_client
    except Exception as exc:  # noqa: BLE001 -- the API libraries are not installed
        return None, f"Google is not available here ({type(exc).__name__})"
    client = shared_workspace_client()
    try:
        if await client.ready():
            return client, ""
    except Exception as exc:  # noqa: BLE001
        logger.debug("[PersonalAccounts] Google sign-in: %s", exc)
    reason = getattr(client, "auth_failure_reason", None) or "not signed in to Google"
    return None, reason


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

@dataclass
class Gathered:
    items: List[Dict[str, Any]] = field(default_factory=list)
    unavailable: List[Dict[str, str]] = field(default_factory=list)

    def note(self, source: str, why: str) -> None:
        self.unavailable.append({"source": source, "why": why})


def _merge(items: List[Dict[str, Any]], key_of) -> List[Dict[str, Any]]:
    """One item per identity, listing every account it was seen in (first
    seen wins the fields; a source that knows more fills what was empty)."""
    merged: Dict[Any, Dict[str, Any]] = {}
    order: List[Any] = []
    for item in items:
        key = key_of(item)
        if key not in merged:
            merged[key] = dict(item, accounts=[item.get("account", "")])
            order.append(key)
            continue
        kept = merged[key]
        if item.get("account") and item["account"] not in kept["accounts"]:
            kept["accounts"].append(item["account"])
        for name, value in item.items():
            if value and not kept.get(name):
                kept[name] = value
    return [merged[k] for k in order]


def _event_key(event: Dict[str, Any]) -> Any:
    uid = str(event.get("ical_uid") or "").strip().lower()
    return ("uid", uid) if uid else ("at", str(event.get("title") or "").strip().casefold(),
                                     _sortable(event.get("start")))


def _message_key(message: Dict[str, Any]) -> Any:
    mid = str(message.get("message_id") or "").strip().strip("<>").lower()
    return ("mid", mid) if mid else ("at", str(message.get("subject") or "").strip().casefold(),
                                     str(message.get("from") or "").strip().casefold(), _sortable(message.get("date")))


async def _google_events(start: datetime, end: datetime, out: Gathered) -> None:
    client, why = await _google()
    if client is None:
        out.note(GOOGLE, why)
        return
    days = max(1, -(-(end - start) // timedelta(days=1)))
    result = await client.get_calendar_events(date_str=start.date().isoformat(), days=days)
    if not isinstance(result, dict) or result.get("error"):
        out.note(GOOGLE, str((result or {}).get("error") or "Google Calendar did not answer"))
        return
    account = await client.account_email() or "Google"
    for event in result.get("events") or []:
        begins, ends = parse_moment(event.get("start")), parse_moment(event.get("end"))
        if begins is not None and not (begins < end and (ends or begins) > start):
            continue                     # the API reads whole days: keep what overlaps the span
        out.items.append(dict(event, account=account, calendar=event.get("calendar") or "Google Calendar",
                              source=GOOGLE))


async def _apple_events(start: datetime, end: datetime, out: Gathered) -> None:
    from backend.system import apple_calendar

    if apple_calendar.access() == apple_calendar.NOT_ASKED:
        await apple_calendar.request_access()
    result = await apple_calendar.events(start, end)
    if result.get("error"):
        out.note(APPLE, result["error"])
        return
    out.items.extend(dict(e, source=APPLE) for e in result.get("events") or [])


async def calendar_events(start: datetime, end: datetime) -> Dict[str, Any]:
    """Every account's events from *start* to *end*, one per meeting, in order."""
    out = Gathered()
    await asyncio.gather(_google_events(start, end, out), _apple_events(start, end, out))
    events = sorted(_merge(out.items, _event_key), key=lambda e: _sortable(e.get("start")))
    return {"events": events, "count": len(events), "start": start.isoformat(), "end": end.isoformat(),
            "unavailable": out.unavailable}


def _gmail_date(value: str) -> str:
    try:
        return parsedate_to_datetime(value).isoformat()
    except (TypeError, ValueError):
        return value


async def _google_unread(limit: int, out: Gathered) -> None:
    client, why = await _google()
    if client is None:
        out.note(GOOGLE, why)
        return
    result = await client.fetch_unread_emails(limit=limit)
    if not isinstance(result, dict) or result.get("error"):
        out.note(GOOGLE, str((result or {}).get("error") or "Gmail did not answer"))
        return
    account = await client.account_email() or "Gmail"
    out.items.extend(dict(m, date=_gmail_date(m.get("date", "")), account=account, source=GOOGLE)
                     for m in result.get("emails") or [])


async def _apple_unread(limit: int, out: Gathered) -> None:
    from backend.system import apple_mail

    result = await apple_mail.unread(limit)
    if result.get("error"):
        out.note(APPLE, result["error"])
        return
    out.items.extend(dict(m, source=APPLE) for m in result.get("emails") or [])


async def unread_mail(limit: Optional[int] = None) -> Dict[str, Any]:
    """The newest unread messages across every account, one per message."""
    limit = limit or read_limit()
    out = Gathered()
    await asyncio.gather(_google_unread(limit, out), _apple_unread(limit, out))
    emails = sorted(_merge(out.items, _message_key), key=lambda m: _sortable(m.get("date")), reverse=True)
    return {"emails": emails[:limit], "count": min(len(emails), limit), "unavailable": out.unavailable}


async def accounts() -> Dict[str, Any]:
    """Which accounts JARVIS can reach, for mail and for calendars, and why not."""
    from backend.system import apple_calendar, apple_mail

    client, why = await _google()
    google = {"signed_in": client is not None, "address": await client.account_email() if client else "",
              "why": why}
    cals, mail = await asyncio.gather(apple_calendar.calendars(), apple_mail.accounts())
    return {"google": google, "calendars": cals.get("calendars", []), "calendar_access": apple_calendar.access(),
            "calendar_why": cals.get("error", ""), "mail_accounts": mail.get("accounts", []),
            "mail_why": mail.get("error", "")}


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def _names(asked: str, *candidates: str) -> bool:
    from backend.core.action_contract import names_match

    return any(c and (names_match(asked, c) or asked.strip().casefold() == c.strip().casefold()) for c in candidates)


async def create_event(title: str, start: datetime, end: Optional[datetime] = None, *, calendar: str = "",
                       location: str = "", notes: str = "", attendees: Optional[List[str]] = None,
                       all_day: bool = False) -> Dict[str, Any]:
    """One event, on the calendar the user named, else where new events go."""
    from backend.system import apple_calendar

    if end is None:
        end = start + (timedelta(days=1) if all_day else _default_length())
    if end <= start:
        return {"error": "the event ends before it starts", "needs": "end"}
    invites = [a for a in (attendees or []) if str(a).strip()]
    client, google_why = await _google()
    google_name = (await client.account_email()) if client else ""
    wants_google = bool(calendar) and _names(calendar, "google", "google calendar", google_name)

    if (wants_google or invites) and client is not None:
        # Google can send invitations; the Mac's calendars cannot (EventKit
        # does not add attendees).
        result = await client.create_calendar_event(title=title, start=start.isoformat(), end=end.isoformat(),
                                                    description=notes, location=location, attendees=invites or None)
        if isinstance(result, dict) and not result.get("error"):
            return dict(result, created=True, calendar="Google Calendar", account=google_name or "Google")
        return {"error": str((result or {}).get("error") or "Google Calendar did not create it")}
    if wants_google or invites:
        return {"error": f"{'inviting people' if invites else 'Google Calendar'} needs Google: {google_why}"}

    if apple_calendar.access() == apple_calendar.NOT_ASKED:
        await apple_calendar.request_access()
    if apple_calendar.access() in (apple_calendar.GRANTED, apple_calendar.WRITE_ONLY):
        return await apple_calendar.create_event(title, start, end, calendar=calendar, location=location,
                                                 notes=notes, all_day=all_day)
    if client is not None and not calendar:
        result = await client.create_calendar_event(title=title, start=start.isoformat(), end=end.isoformat(),
                                                    description=notes, location=location)
        if isinstance(result, dict) and not result.get("error"):
            return dict(result, created=True, calendar="Google Calendar", account=google_name or "Google")
        return {"error": str((result or {}).get("error") or "Google Calendar did not create it")}
    return {"error": "no calendar can be written: " + "; ".join(
        w for w in (apple_calendar.unavailable_reason() or "", google_why) if w)}


def _default_length() -> timedelta:
    """An event's length when only its start is given (``JARVIS_EVENT_DEFAULT_MINUTES``)."""
    try:
        return timedelta(minutes=max(1, int(os.environ.get("JARVIS_EVENT_DEFAULT_MINUTES", "") or 60)))
    except ValueError:
        return timedelta(minutes=60)


async def _recipients(to: str) -> Tuple[List[str], Dict[str, Any]]:
    """The addresses *to* names: addresses as given, a person's name through
    Contacts. (addresses, problem) -- a problem when a name is unknown or
    names several addresses."""
    from backend.system.contact_resolver import get_contact_resolver

    found: List[str] = []
    for part in [p.strip() for p in str(to or "").split(",") if p.strip()]:
        parsed = [addr for _, addr in getaddresses([part]) if "@" in addr]
        if parsed:
            found.extend(parsed)
            continue
        person = await get_contact_resolver().resolve(part)
        emails = sorted({e.get("value", "") for e in (person.emails if person else []) if e.get("value")})
        if len(emails) != 1:
            return [], {"error": (f"no email address for {part!r} in Contacts" if not emails
                                  else f"{part} has more than one email address"),
                        "needs": "to", "choices": emails}
        found.append(emails[0])
    if not found:
        return [], {"error": "no recipient", "needs": "to"}
    return found, {}


async def _senders(client) -> List[Dict[str, str]]:
    """Every address the user can send from: (address, account, via)."""
    from backend.system import apple_mail

    out: List[Dict[str, str]] = []
    if client is not None:
        address = await client.account_email()
        if address:
            out.append({"address": address, "account": "Gmail", "via": GOOGLE})
    mail = await apple_mail.accounts()
    for account in mail.get("accounts", []):
        for address in account.get("addresses") or []:
            if not any(s["address"].casefold() == str(address).casefold() for s in out):
                out.append({"address": str(address), "account": str(account.get("name") or ""), "via": APPLE})
    return out


async def send_mail(to: str, subject: str, body: str, *, account: str = "") -> Dict[str, Any]:
    """Send *body* from the account named (else the user's only address).
    Only a message this command may send goes out -- signed, once."""
    from backend.core import outbound_message
    from backend.system import apple_mail

    addresses, problem = await _recipients(to)
    if problem:
        return dict(problem, sent=False)
    client, _ = await _google()
    senders = await _senders(client)
    if account:
        chosen = [s for s in senders if _names(account, s["address"], s["account"])]
    else:
        chosen = senders if len(senders) == 1 else []
    if len(chosen) != 1:
        return {"sent": False, "needs": "account", "choices": [f"{s['address']} ({s['account']})" for s in senders],
                "error": ("no account to send from" if not senders else
                          f"no account matches {account!r}" if account and not chosen else
                          "which account should it be sent from?")}
    sender = chosen[0]
    try:
        signed, message = outbound_message.claim(body)
    except outbound_message.AlreadySent as exc:
        return {"sent": False, "error": str(exc)}
    except outbound_message.UnsignedMessage as exc:
        return {"sent": False, "error": f"not sent -- {exc}"}
    if message is None:
        return {"sent": False, "error": "not sent -- this message was not approved to send"}
    recipients = ", ".join(addresses)
    if sender["via"] == GOOGLE:
        result = await client.send_email(to=recipients, subject=subject, body=signed)
        sent = isinstance(result, dict) and not result.get("error")
        error = "" if sent else str((result or {}).get("error") or "Gmail did not send it")
    else:
        result = await apple_mail.deliver(recipients, subject, signed, sender=sender["address"])
        sent, error = bool(result.get("sent")), str(result.get("error") or "")
    if not sent:
        return {"sent": False, "error": error}
    outbound_message.mark_typed(message)
    return {"sent": True, "to": recipients, "subject": subject, "from": sender["address"],
            "account": sender["account"], "body": signed}


__all__ = ["APPLE", "GOOGLE", "accounts", "calendar_events", "create_event", "parse_moment", "read_limit",
           "send_mail", "unread_mail"]
