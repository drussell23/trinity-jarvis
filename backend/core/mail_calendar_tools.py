"""
The user's mail and calendars, every account: five tools the planner sees
with their arguments (``@agent_action``), so "what's on my calendar
tomorrow", "add lunch with Sam on Friday at noon", "read my email" and "email
Sam that I'm running late" each run one typed step -- no request is re-parsed
from words by keyword lists.

Every tool is served by ``core.personal_accounts``: Google (Gmail, Google
Calendar) and the Mac's own accounts (Calendar's calendars, Mail's accounts)
together, the same item seen through two accounts merged into one. Sending
is ``acts``: the plan audit asks the user, the message goes out signed and
once (``core.outbound_message``), from the account named -- with several
accounts and none named, the result says which there are, and JARVIS asks.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict

from backend.core.action_contract import agent_action

_MOMENT = ("an ISO 8601 date or date-time in the user's local time, e.g. '2026-11-17' or "
           "'2026-11-17T12:00'")


@agent_action(
    "check_calendar",
    summary="The user's events in a span, from every calendar account (Google and the Mac's own).",
    requires={"start": f"where the span starts: {_MOMENT}"},
    optional={"end": f"where it ends (exclusive): {_MOMENT}; default one day after start"},
    returns=("events (each: title, start, end, location, calendar, accounts), count, and "
             "unavailable (accounts that could not answer, with why)"),
)
async def check_calendar(payload: Dict[str, Any]) -> Dict[str, Any]:
    from backend.core import personal_accounts as pa

    start = pa.parse_moment(payload.get("start"))
    if start is None:
        return {"error": f"'start' is not a date or time: {payload.get('start')!r}"}
    end = pa.parse_moment(payload.get("end")) if payload.get("end") else start + timedelta(days=1)
    if end is None or end <= start:
        return {"error": f"'end' must be a date or time after start: {payload.get('end')!r}"}
    return await pa.calendar_events(start, end)


@agent_action(
    "create_event",
    summary=("Add an event to the user's calendar -- the calendar named, else where the user's "
             "own settings put new events. Inviting people needs Google."),
    requires={"title": "what the event is called", "start": f"when it starts: {_MOMENT}"},
    optional={"end": f"when it ends: {_MOMENT}; default the user's usual event length",
              "calendar": "the calendar or account the user named ('work', 'iCloud', 'Google')",
              "location": "where", "notes": "notes the user gave",
              "attendees": {"type": "array", "items": {"type": "string"},
                            "description": "people to invite (email addresses)"},
              "all_day": {"type": "boolean", "description": "an all-day event"}},
    returns="created, title, start, end, calendar, account -- or error with needs/choices",
    confirms={"title": "title"},
    names={"attendees": "person"},
)
async def create_event(payload: Dict[str, Any]) -> Dict[str, Any]:
    from backend.core import personal_accounts as pa

    start = pa.parse_moment(payload.get("start"))
    if start is None:
        return {"error": f"'start' is not a date or time: {payload.get('start')!r}", "needs": "start"}
    end = pa.parse_moment(payload.get("end")) if payload.get("end") else None
    if payload.get("end") and end is None:
        return {"error": f"'end' is not a date or time: {payload.get('end')!r}", "needs": "end"}
    return await pa.create_event(
        str(payload.get("title") or "").strip(), start, end,
        calendar=str(payload.get("calendar") or ""), location=str(payload.get("location") or ""),
        notes=str(payload.get("notes") or ""), attendees=list(payload.get("attendees") or []),
        all_day=bool(payload.get("all_day")))


@agent_action(
    "read_email",
    summary="The user's newest unread email, from every mail account (Gmail and the Mac's Mail).",
    optional={"limit": {"type": "integer", "description": "how many messages (default: the configured read limit)"}},
    returns="emails (each: from, subject, date, snippet, accounts), count, unavailable",
)
async def read_email(payload: Dict[str, Any]) -> Dict[str, Any]:
    from backend.core import personal_accounts as pa

    try:
        limit = int(payload.get("limit") or 0) or None
    except (TypeError, ValueError):
        limit = None
    return await pa.unread_mail(limit)


@agent_action(
    "send_email",
    summary=("Send an email the user dictated, from the account they named (asked when they have "
             "several). It is sent only once approved, signed, and once."),
    requires={"to": "who it is to: email addresses or a person's name from Contacts (comma-separated)",
              "body": "the message, exactly as the user said it"},
    optional={"subject": "the subject line (default: none)",
              "account": "the account or address to send from, as the user named it"},
    returns="sent, to, from, subject -- or error with needs ('to' / 'account') and choices",
    names={"to": "person"},
)
async def send_email(payload: Dict[str, Any]) -> Dict[str, Any]:
    from backend.core import personal_accounts as pa

    return await pa.send_mail(str(payload.get("to") or ""), str(payload.get("subject") or ""),
                              str(payload.get("body") or ""), account=str(payload.get("account") or ""))


@agent_action(
    "list_accounts",
    summary="Which mail and calendar accounts JARVIS can reach (Google, the Mac's calendars and Mail), and why not.",
    returns="google (signed_in, address), calendars, calendar_access, mail_accounts, and why any is unreachable",
)
async def list_accounts(payload: Dict[str, Any]) -> Dict[str, Any]:
    from backend.core import personal_accounts as pa

    return await pa.accounts()
