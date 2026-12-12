"""Mail and calendars across every account (core.personal_accounts).

Google and the Mac's own accounts are asked TOGETHER, never one as a
fallback for the other; the same item reached through two accounts is one;
a write goes to the destination named, or the user's own default, and mail
is sent only when approved, signed, once. Nothing here reaches Google,
EventKit, Mail or osascript: every source is a stand-in.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from backend.core import outbound_message
from backend.core import personal_accounts as pa
from backend.core.command_identity import command_request_id
from backend.system import apple_calendar, apple_mail, jxa


class FakeGoogle:
    def __init__(self, *, events=(), emails=(), address="owner@example.com", ready=True):
        self._events, self._emails, self._address, self._ready = list(events), list(emails), address, ready
        self.sent, self.created = [], []
        self.auth_failure_reason = None if ready else "not signed in to Google"

    async def ready(self):
        return self._ready

    async def account_email(self):
        return self._address

    async def get_calendar_events(self, date_str=None, days=1):
        return {"events": list(self._events)}

    async def fetch_unread_emails(self, limit=10, deadline=None):
        return {"emails": list(self._emails)}

    async def send_email(self, to, subject, body, html_body=None):
        self.sent.append((to, subject, body))
        return {"id": "g1"}

    async def create_calendar_event(self, **kw):
        self.created.append(kw)
        return {"id": "e1", "title": kw["title"]}


@pytest.fixture
def google(monkeypatch):
    holder = {"client": FakeGoogle()}

    async def _google():
        c = holder["client"]
        return (c, "") if await c.ready() else (None, c.auth_failure_reason)

    monkeypatch.setattr(pa, "_google", _google)
    return holder


@pytest.fixture
def apple(monkeypatch):
    state = NS(access=apple_calendar.GRANTED, events=[], created=[], mail_accounts=[], unread=[], delivered=[])
    monkeypatch.setattr(apple_calendar, "access", lambda: state.access)

    async def events(start, end):
        return {"events": list(state.events)} if state.access == apple_calendar.GRANTED else {"error": "no access"}

    async def create_event(title, start, end, **kw):
        state.created.append((title, kw))
        return {"created": True, "title": title, "calendar": kw.get("calendar") or "Home", "account": "iCloud"}

    async def accounts():
        return {"accounts": list(state.mail_accounts)}

    async def unread(limit):
        return {"emails": list(state.unread)}

    async def deliver(to, subject, body, sender=""):
        state.delivered.append((to, subject, body, sender))
        return {"sent": True}

    monkeypatch.setattr(apple_calendar, "events", events)
    monkeypatch.setattr(apple_calendar, "create_event", create_event)
    monkeypatch.setattr(apple_mail, "accounts", accounts)
    monkeypatch.setattr(apple_mail, "unread", unread)
    monkeypatch.setattr(apple_mail, "deliver", deliver)
    return state


@pytest.fixture
def signed(monkeypatch):
    monkeypatch.setenv(outbound_message.SIGNATURE_ENV, "-- sent by JARVIS")
    outbound_message.reset_for_tests()
    token = command_request_id.set("req-1")
    yield
    command_request_id.reset(token)
    outbound_message.reset_for_tests()


def _run(coro):
    return asyncio.run(coro)


DAY = datetime(2026, 11, 17).astimezone()


# -- reading: every account together, one item per meeting / message -----------------------------

def test_a_meeting_seen_in_two_accounts_is_one(google, apple):
    google["client"]._events = [{"ical_uid": "ABC", "title": "Standup", "start": (DAY + timedelta(hours=9)).isoformat()}]
    apple.events = [
        {"ical_uid": "abc", "title": "Standup", "start": (DAY + timedelta(hours=9)).isoformat(),
         "calendar": "Work", "account": "Google"},
        {"ical_uid": "X2", "title": "Dentist", "start": (DAY + timedelta(hours=15)).isoformat(),
         "calendar": "Home", "account": "iCloud"},
    ]
    out = _run(pa.calendar_events(DAY, DAY + timedelta(days=1)))
    assert [e["title"] for e in out["events"]] == ["Standup", "Dentist"]
    assert sorted(out["events"][0]["accounts"]) == ["Google", "owner@example.com"]
    assert out["unavailable"] == []


def test_the_macs_calendars_are_read_even_when_google_answers(google, apple):
    """Never a fallback: an iCloud meeting is seen while Google is signed in."""
    apple.events = [{"ical_uid": "i1", "title": "Gym", "start": (DAY + timedelta(hours=7)).isoformat(),
                     "account": "iCloud"}]
    out = _run(pa.calendar_events(DAY, DAY + timedelta(days=1)))
    assert [e["title"] for e in out["events"]] == ["Gym"]


def test_an_account_that_cannot_answer_is_named_beside_the_others(google, apple):
    google["client"] = FakeGoogle(ready=False)
    apple.events = [{"ical_uid": "i1", "title": "Gym", "start": (DAY + timedelta(hours=7)).isoformat()}]
    out = _run(pa.calendar_events(DAY, DAY + timedelta(days=1)))
    assert [e["title"] for e in out["events"]] == ["Gym"]
    assert out["unavailable"] == [{"source": "google", "why": "not signed in to Google"}]


def test_google_events_outside_the_span_are_dropped(google, apple):
    google["client"]._events = [
        {"ical_uid": "a", "title": "Early", "start": (DAY - timedelta(hours=2)).isoformat(),
         "end": (DAY - timedelta(hours=1)).isoformat()},
        {"ical_uid": "b", "title": "In span", "start": (DAY + timedelta(hours=10)).isoformat(),
         "end": (DAY + timedelta(hours=11)).isoformat()},
    ]
    out = _run(pa.calendar_events(DAY, DAY + timedelta(days=1)))
    assert [e["title"] for e in out["events"]] == ["In span"]


def test_one_message_read_through_gmail_and_mail_is_one_newest_first(google, apple):
    google["client"]._emails = [{"message_id": "<M1@x>", "subject": "Invoice", "from": "a@x",
                                 "date": "Mon, 16 Nov 2026 09:00:00 -0800"}]
    apple.unread = [{"message_id": "m1@x", "subject": "Invoice", "from": "a@x",
                     "date": "2026-11-16T17:00:00+00:00", "account": "Gmail in Mail"},
                    {"message_id": "<M2@y>", "subject": "Dinner", "from": "b@y",
                     "date": "2026-11-16T20:00:00+00:00", "account": "iCloud"}]
    out = _run(pa.unread_mail(10))
    assert [m["subject"] for m in out["emails"]] == ["Dinner", "Invoice"]
    assert sorted(out["emails"][1]["accounts"]) == ["Gmail in Mail", "owner@example.com"]


# -- writing: the destination named, else the user's own default ---------------------------------

def test_a_new_event_goes_where_the_users_settings_put_new_events(google, apple):
    out = _run(pa.create_event("Lunch", DAY + timedelta(hours=12)))
    assert out["created"] and apple.created[0][0] == "Lunch" and not google["client"].created


def test_inviting_people_goes_through_google(google, apple):
    out = _run(pa.create_event("Review", DAY + timedelta(hours=14), attendees=["sam@x.com"]))
    assert out["created"] and google["client"].created[0]["attendees"] == ["sam@x.com"] and not apple.created


def test_a_named_google_calendar_is_used(google, apple):
    _run(pa.create_event("Call", DAY + timedelta(hours=16), calendar="Google"))
    assert google["client"].created and not apple.created


def test_without_the_macs_calendars_an_event_goes_to_google(google, apple):
    apple.access = apple_calendar.DENIED
    out = _run(pa.create_event("Call", DAY + timedelta(hours=16)))
    assert out["created"] and google["client"].created


def test_no_writable_calendar_is_an_error_that_says_why(google, apple, monkeypatch):
    google["client"] = FakeGoogle(ready=False)
    apple.access = apple_calendar.DENIED
    monkeypatch.setattr(apple_calendar, "unavailable_reason", lambda: "calendar access is off")
    out = _run(pa.create_event("Call", DAY + timedelta(hours=16)))
    assert "error" in out and "calendar access is off" in out["error"]


def test_an_event_that_ends_before_it_starts_is_refused(google, apple):
    out = _run(pa.create_event("X", DAY + timedelta(hours=10), DAY + timedelta(hours=9)))
    assert out["needs"] == "end" and not apple.created


# -- sending: approved, signed, once, from the account named -------------------------------------

def _approve(body, to="sam@x.com"):
    return outbound_message.allowing([outbound_message.Outbound(text=body, recipient=to, app="mail")])


def test_mail_that_was_not_approved_is_not_sent(google, apple, signed):
    out = _run(pa.send_mail("sam@x.com", "Hi", "running late"))
    assert out["sent"] is False and "not approved" in out["error"] and not google["client"].sent


def test_approved_mail_goes_out_signed_once(google, apple, signed):
    with _approve("running late"):
        first = _run(pa.send_mail("sam@x.com", "Hi", "running late"))
        again = _run(pa.send_mail("sam@x.com", "Hi", "running late"))
    assert first["sent"] and google["client"].sent == [("sam@x.com", "Hi", "running late -- sent by JARVIS")]
    assert again["sent"] is False and "already" in again["error"]


def test_with_several_accounts_and_none_named_jarvis_asks_which(google, apple, signed):
    apple.mail_accounts = [{"name": "iCloud", "addresses": ["owner@example.org"]}]
    with _approve("running late"):
        out = _run(pa.send_mail("sam@x.com", "Hi", "running late"))
    assert out["sent"] is False and out["needs"] == "account"
    assert len(out["choices"]) == 2 and not google["client"].sent and not apple.delivered


def test_the_named_account_sends_it(google, apple, signed):
    apple.mail_accounts = [{"name": "iCloud", "addresses": ["owner@example.org"]}]
    with _approve("running late"):
        out = _run(pa.send_mail("sam@x.com", "Hi", "running late", account="iCloud"))
    assert out["sent"] and apple.delivered == [("sam@x.com", "Hi", "running late -- sent by JARVIS", "owner@example.org")]
    assert not google["client"].sent


def test_an_address_in_both_gmail_and_mail_is_one_account(google, apple, signed):
    apple.mail_accounts = [{"name": "Google", "addresses": ["Owner@example.com"]}]
    with _approve("ok"):
        out = _run(pa.send_mail("sam@x.com", "", "ok"))
    assert out["sent"] and out["from"] == "owner@example.com"


def test_a_name_is_resolved_through_contacts_and_an_ambiguous_one_asked(google, apple, signed, monkeypatch):
    from backend.system import contact_resolver

    people = {"Sam": [{"value": "sam@x.com"}], "Alex": [{"value": "a@x.com"}, {"value": "alex@y.com"}]}

    class R:
        async def resolve(self, name):
            return NS(emails=people.get(name, [])) if name in people else None

    monkeypatch.setattr(contact_resolver, "get_contact_resolver", lambda: R())
    with _approve("hello"):
        ok = _run(pa.send_mail("Sam", "", "hello"))
        unsure = _run(pa.send_mail("Alex", "", "hello"))
    assert ok["sent"] and ok["to"] == "sam@x.com"
    assert unsure["sent"] is False and unsure["needs"] == "to" and unsure["choices"] == ["a@x.com", "alex@y.com"]


def test_no_signature_configured_means_nothing_is_sent(google, apple, monkeypatch):
    monkeypatch.delenv(outbound_message.SIGNATURE_ENV, raising=False)
    with _approve("hello"):
        out = _run(pa.send_mail("sam@x.com", "", "hello"))
    assert out["sent"] is False and not google["client"].sent


# -- the JXA runner: what a person says is an argument, never script text -----------------------

def test_jxa_passes_values_as_arguments_and_names_a_refusal(monkeypatch):
    seen = {}

    async def fake_run(cmd, *, timeout, text=False, key=None, breaker=True):
        seen["cmd"], seen["key"] = list(cmd), key
        return NS(returncode=0, stdout='{"ok": 1}', stderr="")

    monkeypatch.setattr("backend.core.bounded_subprocess.run_bounded_async", fake_run)
    hostile = 'Sam"); Application("Finder").delete(); ("'
    result = _run(jxa.run_jxa("function run(argv) { return JSON.stringify({ok: 1}); }", hostile, key="jxa:Contacts"))
    assert result.ok and result.value == {"ok": 1}
    script_at = seen["cmd"].index("-e") + 1
    assert hostile not in seen["cmd"][script_at] and seen["cmd"][script_at + 1] == hostile

    async def denied(cmd, **kw):
        return NS(returncode=1, stdout="", stderr="execution error: Not authorized to send Apple events to Mail. (-1743)")

    monkeypatch.setattr("backend.core.bounded_subprocess.run_bounded_async", denied)
    assert _run(jxa.run_jxa("x")).status == jxa.NOT_ALLOWED


def test_contacts_lookup_no_longer_pastes_the_name_into_its_script():
    import inspect

    from backend.system import contact_resolver

    src = inspect.getsource(contact_resolver)
    assert "safe_name" not in src and "argv[0]" in src and "create_subprocess_exec" not in src


# -- the planner sees typed actions ---------------------------------------------------------------

def test_the_mail_and_calendar_actions_are_declared_and_bound():
    from backend.core import agent_bindings
    from backend.core.action_contract import declared_actions
    from backend.neural_mesh.agents.mail_calendar_agent import MailCalendarAgent

    names = set(declared_actions(MailCalendarAgent))
    assert {"check_calendar", "create_event", "read_email", "send_email", "list_accounts"} <= names
    assert agent_bindings.effect_of("send_email") == agent_bindings.EFFECT_ACTS
    assert agent_bindings.effect_of("create_event") == agent_bindings.EFFECT_ACTS
    assert agent_bindings.effect_of("read_email") != agent_bindings.EFFECT_ACTS


def test_a_fresh_google_client_tries_to_sign_in(monkeypatch):
    """can_attempt_google_api is False before credentials are loaded, so the
    agent's gate refused Google on every fresh client."""
    gw = pytest.importorskip("backend.neural_mesh.agents.google_workspace_agent")
    client = gw.GoogleWorkspaceClient()
    calls = []

    async def auth():
        calls.append(1)
        return True

    monkeypatch.setattr(gw, "GOOGLE_API_AVAILABLE", True)
    monkeypatch.setattr(client, "_ensure_authenticated", auth)
    assert _run(client.ready()) is True and calls == [1]
