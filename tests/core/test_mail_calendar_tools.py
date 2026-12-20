"""The mail and calendar tools: what each passes on to ``personal_accounts``,
and what it says back when a date cannot be read. Nothing here reaches an
account: the functions behind the tools are stand-ins that record the call."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from backend.core import mail_calendar_tools as mct
from backend.core import personal_accounts as pa

NOON, ONE = "2026-11-17T12:00", "2026-11-17T13:00"


@pytest.fixture
def behind(monkeypatch):
    calls = []

    def stand_in(name):
        async def call(*args, **kw):
            calls.append((name, args, kw))
            return {"from": name}
        return call

    for name in ("calendar_events", "create_event", "unread_mail", "send_mail", "accounts"):
        monkeypatch.setattr(pa, name, stand_in(name))
    return calls


def _run(tool, **payload):
    return asyncio.run(tool(payload))


def test_the_calendar_is_read_for_the_span_asked_and_one_day_by_default(behind):
    assert _run(mct.check_calendar, start=NOON, end=ONE) == {"from": "calendar_events"}
    assert _run(mct.check_calendar, start=NOON) == {"from": "calendar_events"}
    start = pa.parse_moment(NOON)
    assert behind == [("calendar_events", (start, pa.parse_moment(ONE)), {}),
                      ("calendar_events", (start, start + timedelta(days=1)), {})]


@pytest.mark.parametrize("payload,field", [
    ({"start": "someday"}, "start"), ({}, "start"),
    ({"start": NOON, "end": "later"}, "end"), ({"start": NOON, "end": NOON}, "end"),
    ({"start": ONE, "end": NOON}, "end")])
def test_a_span_that_cannot_be_read_asks_no_account(behind, payload, field):
    assert _run(mct.check_calendar, **payload)["error"].startswith(f"'{field}' ")
    assert behind == []


def test_an_event_is_made_with_everything_the_user_said(behind):
    assert _run(mct.create_event, title=" Lunch ", start=NOON, end=ONE, calendar="work", location="Cafe",
                notes="bring the plans", attendees=("sam@example.com",), all_day=True) == {"from": "create_event"}
    assert behind == [("create_event", ("Lunch", pa.parse_moment(NOON), pa.parse_moment(ONE)), {
        "calendar": "work", "location": "Cafe", "notes": "bring the plans",
        "attendees": ["sam@example.com"], "all_day": True})]


def test_what_the_user_did_not_say_about_an_event_is_left_open(behind):
    _run(mct.create_event, title="Lunch", start=NOON)
    assert behind == [("create_event", ("Lunch", pa.parse_moment(NOON), None), {
        "calendar": "", "location": "", "notes": "", "attendees": [], "all_day": False})]


@pytest.mark.parametrize("payload,needs", [({"start": "someday"}, "start"), ({"start": NOON, "end": "later"}, "end")])
def test_an_event_whose_time_cannot_be_read_is_not_made_at_a_guess(behind, payload, needs):
    out = _run(mct.create_event, title="Lunch", **payload)
    assert out["needs"] == needs and out["error"].startswith(f"'{needs}' ") and behind == []


@pytest.mark.parametrize("given,passed", [({"limit": 3}, 3), ({"limit": "4"}, 4), ({}, None),
                                          ({"limit": 0}, None), ({"limit": "a few"}, None)])
def test_mail_is_read_to_the_limit_given_else_the_configured_one(behind, given, passed):
    assert _run(mct.read_email, **given) == {"from": "unread_mail"}
    assert behind == [("unread_mail", (passed,), {})]


def test_a_mail_is_handed_over_exactly_as_dictated(behind):
    assert _run(mct.send_email, to="Sam", subject="Late", body="Running late.", account="work") == {"from": "send_mail"}
    assert behind == [("send_mail", ("Sam", "Late", "Running late."), {"account": "work"})]


def test_what_a_mail_lacks_is_passed_as_missing_not_invented(behind):
    _run(mct.send_email)
    assert behind == [("send_mail", ("", "", ""), {"account": ""})]


def test_the_accounts_are_the_ones_behind(behind):
    assert _run(mct.list_accounts) == {"from": "accounts"}
