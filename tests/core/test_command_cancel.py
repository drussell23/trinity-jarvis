"""backend.core.command_cancel -- one authority that stops a command by its id."""
from __future__ import annotations

import asyncio
import warnings

import pytest

from backend.core import command_cancel as cc


@pytest.fixture(autouse=True)
def _fresh_registry():
    cc.reset_cancellation_registry()
    yield
    cc.reset_cancellation_registry()


# ------------------------------------------------------------------ registry
def test_a_running_command_is_stopped_once_and_a_second_ask_says_so():
    reg = cc.CancellationRegistry(window=(60.0, 10))
    token = reg.begin("c1")
    assert reg.cancel("c1", "barge_in") is cc.CancelOutcome.STOPPING
    assert token.cancelled and token.reason == "barge_in"
    assert reg.cancel("c1", "barge_in") is cc.CancelOutcome.ALREADY


def test_a_command_that_already_ended_has_nothing_to_stop():
    reg = cc.CancellationRegistry(window=(60.0, 10))
    token = reg.begin("c1")
    reg.end(token)
    assert reg.cancel("c1") is cc.CancelOutcome.FINISHED
    assert not token.cancelled


def test_a_cancel_that_arrives_first_stops_the_command_as_it_starts():
    reg = cc.CancellationRegistry(window=(60.0, 10))
    assert reg.cancel("early", "barge_in") is cc.CancelOutcome.PENDING
    assert reg.cancel("early") is cc.CancelOutcome.ALREADY  # duplicate, still pending
    token = reg.begin("early")
    assert token.cancelled and token.reason == "barge_in"
    with pytest.raises(cc.CommandInterrupted):
        token.checkpoint()


def test_an_unknown_or_stale_id_never_touches_another_command():
    reg = cc.CancellationRegistry(window=(60.0, 10))
    other = reg.begin("live")
    assert reg.cancel("nobody-knows-me") is cc.CancelOutcome.PENDING
    assert not other.cancelled
    assert reg.cancel("") is cc.CancelOutcome.INVALID
    assert reg.cancel(None) is cc.CancelOutcome.INVALID


def test_ids_expire_with_the_request_id_window(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(cc.time, "monotonic", lambda: clock[0])
    reg = cc.CancellationRegistry(window=(5.0, 10))
    reg.end(reg.begin("old"))
    clock[0] += 6.0
    assert reg.cancel("old") is cc.CancelOutcome.PENDING   # stale: forgotten, not "finished"
    clock[0] += 6.0
    assert reg.stats()["pending"] == 0                     # and the tombstone expires too


def test_the_books_are_bounded_by_the_window_size():
    reg = cc.CancellationRegistry(window=(60.0, 3))
    for i in range(10):
        reg.cancel(f"p{i}")
    assert reg.stats()["pending"] == 3


def test_the_window_is_the_dedupe_window(monkeypatch):
    from backend.core.command_identity import request_id_window
    monkeypatch.setenv("JARVIS_DEDUP_WINDOW_SECONDS", "7")
    monkeypatch.setenv("JARVIS_DEDUP_CACHE_MAX", "9")
    assert request_id_window() == (7.0, 9)
    assert cc.CancellationRegistry()._window() == (7.0, 9)
    monkeypatch.setenv("JARVIS_DEDUP_WINDOW_SECONDS", "soon")
    assert request_id_window()[0] == 60.0                   # a typo is the default


def test_two_clients_commands_are_stopped_independently():
    reg = cc.CancellationRegistry(window=(60.0, 10))
    a, b = reg.begin("client_a-cmd"), reg.begin("client_b-cmd")
    reg.cancel("client_a-cmd")
    assert a.cancelled and not b.cancelled


# ---------------------------------------------------------------------- race
def test_race_returns_the_work_when_nothing_stops_it():
    async def go():
        token = cc.CancelToken("c")
        return await token.race(asyncio.sleep(0, result=42))
    assert asyncio.run(go()) == 42


def test_a_stop_cancels_the_raced_work_where_it_waits():
    seen = {}

    async def work():
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            seen["cancelled"] = True
            raise

    async def go():
        token = cc.CancelToken("c")
        racing = asyncio.ensure_future(token.race(work()))
        await asyncio.sleep(0.01)
        token.cancel("barge_in")
        with pytest.raises(cc.CommandInterrupted):
            await racing
        await asyncio.sleep(0)
    asyncio.run(go())
    assert seen == {"cancelled": True}


def test_a_shutdown_cancel_propagates_as_cancelled_error_and_cancels_the_work():
    seen = {}

    async def work():
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            seen["inner"] = True
            raise

    async def go():
        token = cc.CancelToken("c")
        racing = asyncio.ensure_future(token.race(work()))
        await asyncio.sleep(0.01)
        racing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await racing
        await asyncio.sleep(0)
        assert not token.cancelled          # the loop cancelled it, not the user
    asyncio.run(go())
    assert seen == {"inner": True}


def test_a_stopped_token_never_starts_the_work():
    started = []

    async def work():
        started.append(True)

    async def go():
        token = cc.CancelToken("c")
        token.cancel()
        with warnings.catch_warnings():
            warnings.simplefilter("error")      # "coroutine was never awaited" would fail here
            with pytest.raises(cc.CommandInterrupted):
                await token.race(work())
    asyncio.run(go())
    assert started == []


def test_work_that_fails_because_it_was_cut_off_reports_the_stop():
    async def work():
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            raise ConnectionResetError("stream closed")

    async def go():
        token = cc.CancelToken("c")
        racing = asyncio.ensure_future(token.race(work()))
        await asyncio.sleep(0.01)
        token.cancel()
        with pytest.raises(cc.CommandInterrupted):
            await racing
    asyncio.run(go())


def test_work_that_fails_on_its_own_raises_its_own_error():
    async def work():
        raise ValueError("model said no")

    async def go():
        with pytest.raises(ValueError):
            await cc.CancelToken("c").race(work())
    asyncio.run(go())


# --------------------------------------------------------------------- scope
def test_the_scope_reaches_tasks_the_command_starts_and_ends_with_it():
    async def go():
        with cc.cancel_scope("c9") as token:
            seen = await asyncio.ensure_future(asyncio.sleep(0, result=cc.current_cancel()))
            assert seen is token
        assert cc.current_cancel() is None
        return cc.cancel_command("c9")
    assert asyncio.run(go()) is cc.CancelOutcome.FINISHED


def test_a_command_without_an_id_cannot_be_addressed():
    async def go():
        with cc.cancel_scope(None) as token:
            assert token is None and cc.current_cancel() is None
            cc.checkpoint()                                  # no-op
            return await cc.race(asyncio.sleep(0, result="plain"))
    assert asyncio.run(go()) == "plain"


# ---------------------------------------------------------------- the route
def test_the_page_report_answers_each_distinct_id():
    reg = cc.get_cancellation_registry()
    running = reg.begin("r1")
    reg.end(reg.begin("r2"))
    report = cc.cancel_report({"requestIds": ["r1", "r1", "r2", "r3", None, True]})
    assert report == {"outcomes": {"r1": "stopping", "r2": "finished", "r3": "pending", "": "invalid"}}
    assert running.cancelled and running.reason == cc.REASON_BARGE_IN


def test_a_malformed_page_report_is_refused():
    assert cc.cancel_report({"requestIds": "r1"})["error"] == "invalid_request"
    assert cc.cancel_report([])["error"] == "invalid_request"


def test_a_command_is_running_only_until_it_ends_even_for_work_that_kept_its_token():
    from backend.core import command_cancel as cc
    cc.reset_cancellation_registry()
    with cc.cancel_scope("one") as token:
        assert cc.get_cancellation_registry().is_running(token)
        with cc.cancel_scope("one"):                                  # carried by two layers
            pass
        assert cc.get_cancellation_registry().is_running(token)
    assert not cc.get_cancellation_registry().is_running(token)
    with cc.cancel_scope("one"):                                      # the same id again is another command
        assert not cc.get_cancellation_registry().is_running(token)
