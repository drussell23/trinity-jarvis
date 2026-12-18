"""prime_residency: whether J-Prime has a text model loaded, and loading one,
read from the one place the Mind is (prime_endpoint). httpx's mock transport
stands in for the server: nothing leaves the process."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from backend.core import prime_residency as pr


@pytest.fixture
def server(monkeypatch):
    """J-Prime as a mock transport: its listing, its load answer, and every
    request it saw."""
    state = {"listing": {"data": [{"id": "qwen", "loaded": False}]}, "health_status": 200,
             "load_status": 200, "refuse": False, "load_raises": False, "seen": []}

    def handle(request):
        state["seen"].append((request.method, str(request.url), request.content))
        if state["refuse"]:
            raise httpx.ConnectError("refused", request=request)
        if request.method == "POST":
            if state["load_raises"]:
                raise httpx.ReadTimeout("slow", request=request)
            if state["load_status"] == 200:
                state["listing"] = {"data": [{"id": "qwen", "loaded": True}]}
            return httpx.Response(state["load_status"], json={})
        return httpx.Response(state["health_status"], json=state["listing"])

    real = httpx.AsyncClient
    timeouts = []

    def client(*a, timeout=None, **k):
        timeouts.append(timeout)
        return real(*a, transport=httpx.MockTransport(handle), timeout=timeout, **k)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://mind.test:8000")
    monkeypatch.delenv("JARVIS_PRIME_HEALTH_ENDPOINT", raising=False)
    monkeypatch.delenv("JARVIS_PRIME_COLD_LOAD_BUDGET_S", raising=False)
    state["timeouts"] = timeouts
    return state


def run(coro):
    return asyncio.run(coro)


# -- the listing ---------------------------------------------------------------

@pytest.mark.parametrize("data,loaded", [
    ({"data": [{"id": "qwen", "loaded": True}]}, True),
    ({"data": [{"id": "qwen", "loaded": False}]}, False),
    ({"data": [{"id": "qwen-vl", "loaded": True, "vision": True}]}, False),
    ({"data": [{"id": "vl", "loaded": True, "vision": True}, {"id": "q", "loaded": True}]}, True),
    ({"data": ["qwen"]}, False),
    ({"data": []}, False),
    ({"model_loaded": True}, True),
    ({"data": [], "model_loaded": True}, False),         # a listing is read as a listing
    ({"data": "qwen", "model_loaded": True}, True),      # a non-list "data" is not one
    ({"model_loaded": False}, False),
    ({}, False),
    (["qwen"], False),
    (None, False),
])
def test_a_text_model_is_loaded_only_when_the_listing_says_so(data, loaded):
    assert pr.text_model_loaded(data) is loaded


# -- health ----------------------------------------------------------------------

def test_health_reads_the_listing_where_the_mind_is(server):
    assert run(pr.health()) == (True, False)
    assert server["seen"] == [("GET", "http://mind.test:8000/v1/models", b"")]
    assert server["timeouts"] == [5.0]


def test_the_health_endpoint_can_be_named(server, monkeypatch):
    monkeypatch.setenv("JARVIS_PRIME_HEALTH_ENDPOINT", "/api/tags")
    run(pr.health())
    assert server["seen"][0][1] == "http://mind.test:8000/api/tags"


def test_a_server_that_answers_an_error_is_not_answering(server):
    server["health_status"] = 503
    assert run(pr.health()) == (False, False)


def test_a_server_that_does_not_answer_is_not_answering(server):
    server["refuse"] = True
    assert run(pr.health()) == (False, False)


# -- the allowance ---------------------------------------------------------------

def test_the_reload_is_allowed_for_only_when_the_text_model_is_out(server):
    assert run(pr.cold_load_allowance_s()) == 90.0
    server["listing"] = {"data": [{"id": "qwen", "loaded": True}]}
    assert run(pr.cold_load_allowance_s()) == 0.0


def test_the_allowance_is_the_operators(server, monkeypatch):
    monkeypatch.setenv("JARVIS_PRIME_COLD_LOAD_BUDGET_S", "30")
    assert run(pr.cold_load_allowance_s()) == 30.0


def test_unknown_health_grants_nothing(server):
    server["refuse"] = True
    assert run(pr.cold_load_allowance_s()) == 0.0


# -- making it resident (moved from test_one_voice_replies) ---------------------

@pytest.mark.parametrize("loaded_before,load_status,expect_post,expect", [
    (True, 200, False, True),      # already resident: nothing to do
    (False, 200, True, True),      # loads it
    (False, 500, True, False),     # the engine refused: the first request will load it
])
def test_the_text_model_is_made_resident(server, loaded_before, load_status, expect_post, expect):
    server["listing"] = {"data": [{"id": "qwen", "loaded": loaded_before}]}
    server["load_status"] = load_status
    assert run(pr.ensure_text_model_resident()) is expect
    posts = [s for s in server["seen"] if s[0] == "POST"]
    assert posts == ([("POST", "http://mind.test:8000/api/generate", b"{}")] if expect_post else [])


def test_a_refused_load_is_not_checked_again(server):
    server["load_status"] = 500
    assert run(pr.ensure_text_model_resident()) is False
    assert [s[0] for s in server["seen"]] == ["GET", "POST"]


def test_a_load_is_confirmed_by_the_listing(server):
    assert run(pr.ensure_text_model_resident()) is True
    assert [s[0] for s in server["seen"]] == ["GET", "POST", "GET"]


def test_the_load_waits_as_long_as_the_cold_load_budget(server, monkeypatch):
    monkeypatch.setenv("JARVIS_PRIME_COLD_LOAD_BUDGET_S", "42")
    run(pr.ensure_text_model_resident())
    assert server["timeouts"] == [5.0, 42.0, 5.0]


def test_a_mind_that_does_not_answer_is_not_loaded(server):
    server["refuse"] = True
    assert run(pr.ensure_text_model_resident()) is False
    assert [s[0] for s in server["seen"]] == ["GET"]


def test_a_load_that_fails_in_flight_is_not_loaded(server):
    server["load_raises"] = True
    assert run(pr.ensure_text_model_resident()) is False
    assert [s[0] for s in server["seen"]] == ["GET", "POST"]
