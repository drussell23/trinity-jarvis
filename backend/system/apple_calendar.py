"""
apple_calendar - the Mac's own calendars (EventKit), read and written natively.

WHY
---
Calendar.app holds every calendar account the user added to macOS -- iCloud,
Exchange, CalDAV, and Google when added there. JARVIS read it only through a
compiled Swift helper (``calendar_bridge``) that could not create an event,
and only as the last resort after the Google API.

WHAT
----
EventKit through PyObjC, in-process (no helper binary, no AppleScript):

* :func:`access` / :func:`request_access` -- the privacy state, and the
  one-time "allow JARVIS to use your calendars" request (full access, as
  macOS 14+ names it). A refusal is a state the caller can say, never a crash.
* :func:`calendars` -- every event calendar: its title, its account (the
  EventKit *source*), whether it can be written.
* :func:`events` -- the events in a span, across every calendar, each with
  its iCalendar UID (``calendarItemExternalIdentifier``) so the same meeting
  read through two accounts is recognised as one (``core.personal_accounts``).
* :func:`create_event` -- on the calendar the user named, else the one the
  user chose in Calendar's settings as the default for new events.

EventKit objects stay on ONE worker thread (an ``EKEventStore`` is not shared
across threads); every call is awaited from the loop without blocking it.
Everything NEVER raises: failures come back as data (``error``).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

GRANTED = "granted"
DENIED = "denied"
NOT_ASKED = "not_asked"
WRITE_ONLY = "write_only"
RESTRICTED = "restricted"
UNAVAILABLE = "unavailable"          # no EventKit here (not macOS, or not installed)

_EXECUTOR: Optional[concurrent.futures.ThreadPoolExecutor] = None
_EXECUTOR_LOCK = threading.Lock()
_STORE: Any = None


def _ek():
    try:
        import EventKit  # noqa: N813 -- the framework's own name
        return EventKit
    except Exception:  # noqa: BLE001 -- not macOS / not installed
        return None


def _executor() -> concurrent.futures.ThreadPoolExecutor:
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        if _EXECUTOR is None:
            _EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="eventkit")
        return _EXECUTOR


async def _on_store_thread(fn: Callable[[], Any]) -> Any:
    return await asyncio.get_running_loop().run_in_executor(_executor(), fn)


def _store():
    """The process's one EKEventStore (built on the EventKit thread)."""
    global _STORE
    if _STORE is None:
        _STORE = _ek().EKEventStore.alloc().init()
    return _STORE


def _status_name(code: int) -> str:
    ek = _ek()
    table = {
        getattr(ek, "EKAuthorizationStatusNotDetermined", 0): NOT_ASKED,
        getattr(ek, "EKAuthorizationStatusRestricted", 1): RESTRICTED,
        getattr(ek, "EKAuthorizationStatusDenied", 2): DENIED,
        getattr(ek, "EKAuthorizationStatusFullAccess", 3): GRANTED,
        getattr(ek, "EKAuthorizationStatusWriteOnly", 4): WRITE_ONLY,
    }
    return table.get(int(code), DENIED)


def access() -> str:
    """The calendars' privacy state for this process. NEVER raises."""
    ek = _ek()
    if ek is None:
        return UNAVAILABLE
    try:
        return _status_name(ek.EKEventStore.authorizationStatusForEntityType_(ek.EKEntityTypeEvent))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[AppleCalendar] access unreadable: %s", exc)
        return UNAVAILABLE


async def request_access(timeout: Optional[float] = None) -> str:
    """Ask macOS for full calendar access (shown once; afterwards the user's
    answer stands until changed in System Settings). The resulting state."""
    state = access()
    if state != NOT_ASKED:
        return state
    loop = asyncio.get_running_loop()
    answered: asyncio.Future = loop.create_future()

    def done(granted, error) -> None:   # called by EventKit on a thread of its own
        loop.call_soon_threadsafe(lambda: answered.done() or answered.set_result(bool(granted)))

    def ask() -> None:
        store = _store()
        if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
            store.requestFullAccessToEventsWithCompletion_(done)          # macOS 14+
        else:
            store.requestAccessToEntityType_completion_(_ek().EKEntityTypeEvent, done)

    try:
        await _on_store_thread(ask)
        # A person answers this prompt: it waits as long as a question to
        # the user stays open (the conversation's window), not a machine budget.
        from backend.core.command_identity import conversation_window_s
        await asyncio.wait_for(answered, timeout=timeout if timeout is not None else conversation_window_s())
    except asyncio.TimeoutError:
        logger.info("[AppleCalendar] the calendar access request is still waiting for an answer")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[AppleCalendar] calendar access request failed: %s", exc)
    return access()


def unavailable_reason() -> Optional[str]:
    """None when events can be read, else why not (in words the user can act on)."""
    state = access()
    if state == GRANTED:
        return None
    return {
        UNAVAILABLE: "the Mac's calendars are not reachable here",
        NOT_ASKED: "JARVIS has not been allowed to use your calendars yet",
        DENIED: "calendar access is off for JARVIS (System Settings > Privacy & Security > Calendars)",
        RESTRICTED: "calendar access is restricted on this Mac",
        WRITE_ONLY: "JARVIS may add events but not read them (System Settings > Privacy & Security > Calendars)",
    }.get(state, state)


def _ts(nsdate) -> Optional[str]:
    if nsdate is None:
        return None
    return datetime.fromtimestamp(float(nsdate.timeIntervalSince1970()), tz=timezone.utc).astimezone().isoformat()


def _nsdate(moment: datetime):
    from Foundation import NSDate

    if moment.tzinfo is None:
        moment = moment.astimezone()          # a time without a zone is local time
    return NSDate.dateWithTimeIntervalSince1970_(moment.timestamp())


def _calendar_info(cal) -> Dict[str, Any]:
    source = cal.source()
    return {
        "id": str(cal.calendarIdentifier()),
        "title": str(cal.title() or ""),
        "account": str(source.title() or "") if source is not None else "",
        "writable": bool(cal.allowsContentModifications()),
    }


def _attendees(event) -> List[Dict[str, Any]]:
    out = []
    for person in list(event.attendees() or []):
        url = str(person.URL().absoluteString()) if person.URL() is not None else ""
        out.append({"name": str(person.name() or ""),
                    "email": url[len("mailto:"):] if url.lower().startswith("mailto:") else ""})
    return out


def _event_info(event) -> Dict[str, Any]:
    cal = event.calendar()
    info = _calendar_info(cal) if cal is not None else {"title": "", "account": ""}
    return {
        "id": str(event.eventIdentifier() or ""),
        "ical_uid": str(event.calendarItemExternalIdentifier() or ""),
        "title": str(event.title() or ""),
        "start": _ts(event.startDate()),
        "end": _ts(event.endDate()),
        "is_all_day": bool(event.isAllDay()),
        "location": str(event.location() or ""),
        "notes": str(event.notes() or ""),
        "attendees": _attendees(event),
        "calendar": info["title"],
        "account": info["account"],
    }


async def calendars() -> Dict[str, Any]:
    """Every event calendar on this Mac. NEVER raises."""
    why = unavailable_reason()
    if why:
        return {"error": why, "access": access(), "calendars": []}

    def read() -> List[Dict[str, Any]]:
        ek = _ek()
        return [_calendar_info(c) for c in list(_store().calendarsForEntityType_(ek.EKEntityTypeEvent) or [])]

    try:
        return {"calendars": await _on_store_thread(read)}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"the calendars could not be read: {exc}", "calendars": []}


async def events(start: datetime, end: datetime) -> Dict[str, Any]:
    """The events from *start* to *end* on every calendar. NEVER raises."""
    why = unavailable_reason()
    if why:
        return {"error": why, "access": access(), "events": []}

    def read() -> List[Dict[str, Any]]:
        store = _store()
        found = store.eventsMatchingPredicate_(
            store.predicateForEventsWithStartDate_endDate_calendars_(_nsdate(start), _nsdate(end), None))
        return sorted((_event_info(e) for e in list(found or [])), key=lambda e: e["start"] or "")

    try:
        found = await _on_store_thread(read)
        return {"events": found, "count": len(found)}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"the events could not be read: {exc}", "events": []}


async def create_event(title: str, start: datetime, end: datetime, *, calendar: str = "",
                       location: str = "", notes: str = "", all_day: bool = False) -> Dict[str, Any]:
    """A new event on the calendar named *calendar* (title or account, as the
    user says it), else the user's default calendar for new events. The event
    as saved, or ``error``. NEVER raises."""
    state = access()
    if state not in (GRANTED, WRITE_ONLY):
        return {"error": unavailable_reason() or state, "access": state}

    def save() -> Dict[str, Any]:
        from backend.core.action_contract import names_match

        ek = _ek()
        store = _store()
        target = None
        if calendar.strip():
            writable = [c for c in list(store.calendarsForEntityType_(ek.EKEntityTypeEvent) or [])
                        if c.allowsContentModifications()]
            matches = [c for c in writable if names_match(calendar, str(c.title() or ""))] or \
                      [c for c in writable if c.source() is not None and names_match(calendar, str(c.source().title() or ""))]
            if len(matches) != 1:
                names = sorted({f"{c.title()} ({c.source().title() if c.source() is not None else ''})" for c in (matches or writable)})
                return {"error": (f"no calendar called {calendar!r}" if not matches else f"{calendar!r} names more than one calendar"),
                        "needs": "calendar", "choices": names}
            target = matches[0]
        else:
            target = store.defaultCalendarForNewEvents()
            if target is None:
                return {"error": "this Mac has no default calendar for new events", "needs": "calendar"}
        event = ek.EKEvent.eventWithEventStore_(store)
        event.setTitle_(title)
        event.setStartDate_(_nsdate(start))
        event.setEndDate_(_nsdate(end))
        event.setAllDay_(bool(all_day))
        if location:
            event.setLocation_(location)
        if notes:
            event.setNotes_(notes)
        event.setCalendar_(target)
        saved, error = store.saveEvent_span_error_(event, ek.EKSpanThisEvent, None)
        if not saved:
            return {"error": f"the calendar did not save it: {error.localizedDescription() if error else 'unknown'}"}
        return {"created": True, **_event_info(event)}

    try:
        return await _on_store_thread(save)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"the event could not be created: {exc}"}


def reset_for_tests() -> None:
    global _STORE
    _STORE = None


__all__ = ["DENIED", "GRANTED", "NOT_ASKED", "RESTRICTED", "UNAVAILABLE", "WRITE_ONLY", "access",
           "calendars", "create_event", "events", "request_access", "unavailable_reason"]
