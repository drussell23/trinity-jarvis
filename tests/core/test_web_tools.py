"""The web tools over a stand-in research service: what is asked of it, which
pages count as sources, and what is said when the web cannot be reached.
Nothing here opens a connection."""
from __future__ import annotations

import asyncio

import pytest

from backend.core import voice_brain_lane as lane
from backend.core import web_tools
from backend.intelligence import web_research_service

READ = {"title": "Box score", "url": "https://a.example/1", "read_success": True, "content_excerpt": " Reaves 40. "}
WALLED = {"title": "Walled", "url": "https://b.example/2", "read_success": False, "snippet": "robot check"}
BARE = {"url": "https://c.example/3", "domain": "c.example", "read_success": True}


class _Service:
    def __init__(self):
        self.asked, self.report = [], {"sources": [READ, WALLED], "summary": "the extract"}

    async def read_page(self, **kw):
        self.asked.append(kw)
        return {"text": "page"}

    async def research(self, **kw):
        self.asked.append(kw)
        if isinstance(self.report, BaseException):
            raise self.report
        return self.report


@pytest.fixture
def service(monkeypatch):
    for name in ("JARVIS_WEB_READ_MAX_CHARS", "JARVIS_WEB_ANSWER_MAX_RESULTS", "JARVIS_WEB_ANSWER_MAX_SOURCES",
                 "JARVIS_WEB_ANSWER_CONTEXT_CHARS", "JARVIS_WEB_ANSWER_MAX_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    one = _Service()
    monkeypatch.setattr(web_research_service, "get_web_research_service", lambda: one)
    monkeypatch.setattr(lane, "brain_config", lambda role: None)        # no model: the extract answers
    return one


@pytest.fixture
def brain(monkeypatch, service):
    """The fast brain, answering; what it was asked is kept."""
    asked = []

    async def complete(role, messages, *, caller_id, max_tokens=None):
        asked.append({"system": messages[0]["content"], "user": messages[1]["content"], "max_tokens": max_tokens})
        return "Reaves scored 40 [1]."

    monkeypatch.setattr(lane, "brain_config", lambda role: object())
    monkeypatch.setattr(lane, "complete", complete)
    return asked


def _research(**payload):
    return asyncio.run(web_tools.web_research(payload))


@pytest.mark.parametrize("given,env,limit", [({}, None, 12000), ({}, "5000", 5000), ({}, "10", 1000),
                                             ({}, "lots", 12000), ({"max_chars": 700}, "5000", 700)])
def test_a_page_is_read_up_to_the_limit_asked_else_the_configured_one(service, monkeypatch, given, env, limit):
    if env is not None:
        monkeypatch.setenv("JARVIS_WEB_READ_MAX_CHARS", env)
    out = asyncio.run(web_tools.read_web_page({"url": " https://a.example ", **given}))
    assert service.asked == [{"url": "https://a.example", "max_chars": limit}]
    assert out == {"status": "success", "success": True, "action": "read_web_page", "result": {"text": "page"}}


def test_without_an_address_or_anything_to_look_up_nothing_is_asked(service):
    with pytest.raises(ValueError):
        asyncio.run(web_tools.read_web_page({"url": " "}))
    with pytest.raises(ValueError):
        _research(query="  ")
    assert service.asked == []


@pytest.mark.parametrize("payload,query", [
    ({"query": "q", "topic": "t", "search_query": "s", "goal": "g"}, "q"),
    ({"topic": "t", "search_query": "s", "goal": "g"}, "t"), ({"search_query": "s", "goal": "g"}, "s"),
    ({"goal": "g", "command": "c"}, "g"), ({"command": " c "}, "c")])
def test_the_most_explicit_wording_is_what_is_searched(service, payload, query):
    _research(**payload)
    assert service.asked[0]["query"] == query


@pytest.mark.parametrize("payload,results,sources,types", [
    ({}, 8, 5, None), ({"max_results": 3, "max_sources": 2}, 3, 2, None),
    ({"include_types": "news, blog,"}, 8, 5, ["news", "blog"]), ({"include_types": ["news", " "]}, 8, 5, ["news"]),
    ({"include_types": []}, 8, 5, None)])
def test_how_much_is_searched_and_read(service, payload, results, sources, types):
    _research(query="q", **payload)
    assert service.asked == [{"query": "q", "max_results": results, "max_sources": sources, "include_types": types}]


def test_a_configured_amount_is_never_less_than_one(service, monkeypatch):
    monkeypatch.setenv("JARVIS_WEB_ANSWER_MAX_RESULTS", "0")
    monkeypatch.setenv("JARVIS_WEB_ANSWER_MAX_SOURCES", "0")
    _research(query="q")
    assert (service.asked[0]["max_results"], service.asked[0]["max_sources"]) == (1, 1)


def test_the_answer_cites_only_the_pages_that_could_be_read(service):
    service.report["sources"] = [READ, WALLED, BARE, {"title": "no address", "read_success": True}]
    out = _research(query="Lakers", goal="who scored?")
    assert out["result"] == ("the extract\n\nSources:\n[1] Box score - https://a.example/1\n"
                             "[2] c.example - https://c.example/3")
    assert out["sources"] == [{"title": "Box score", "url": READ["url"]}, {"title": "", "url": BARE["url"]}]
    assert (out["success"], out["status"], out["action"], out["query"], out["answer"]) == (
        True, "success", "web_answer", "Lakers", "the extract")
    assert out["report"] is service.report


def test_when_no_page_could_be_read_the_hits_stand_in(service):
    service.report["sources"] = [WALLED]
    assert _research(query="q")["sources"] == [{"title": "Walled", "url": WALLED["url"]}]


def test_nothing_found_is_said_and_no_model_is_asked(service, brain):
    service.report = {"sources": []}
    out = _research(query="zzz")
    assert out["success"] is True and out["sources"] == [] and out["report"] == {"sources": []}
    assert out["result"] == 'I searched the web for "zzz" but found no usable sources.' and brain == []


def test_a_web_that_cannot_be_reached_is_a_failure_said_plainly(service):
    service.report = OSError("offline")
    out = _research(query="q")
    assert out["success"] is False and out["status"] == "error"
    assert out["result"] == "I couldn't search the web just now (OSError: offline)."


def test_the_brain_is_given_the_users_question_and_numbered_sources(service, brain):
    service.report = {"sources": [READ, BARE], "key_points": ["Lakers won", 7]}
    assert _research(query="Lakers score", goal="who scored?")["answer"] == "Reaves scored 40 [1]."
    assert brain[0]["user"] == ("Question: who scored?\n\nSources:\n[1] Box score (https://a.example/1)\nReaves 40.\n\n"
                                "[2]  (https://c.example/3)\n\n\nKey points:\n- Lakers won")
    assert brain[0]["system"].startswith("Today is ") and brain[0]["max_tokens"] == 400
    _research(query="Lakers score")
    assert brain[1]["user"].startswith("Question: Lakers score\n")


def test_without_key_points_none_are_headed(service, brain):
    _research(query="q")
    assert "Key points" not in brain[0]["user"]


@pytest.mark.parametrize("env,length", [(None, 6000), ("2000", 2000), ("10", 1000)])
def test_the_sources_given_to_the_brain_are_bounded(service, brain, monkeypatch, env, length):
    if env:
        monkeypatch.setenv("JARVIS_WEB_ANSWER_CONTEXT_CHARS", env)
        monkeypatch.setenv("JARVIS_WEB_ANSWER_MAX_TOKENS", env)
    service.report = {"sources": [{**READ, "content_excerpt": "x" * 9000}]}
    _research(query="q")
    assert len(brain[0]["user"].split("Sources:\n", 1)[1]) == length


def test_a_short_answer_is_never_asked_for_in_fewer_than_64_tokens(service, brain, monkeypatch):
    monkeypatch.setenv("JARVIS_WEB_ANSWER_MAX_TOKENS", "1")
    _research(query="q")
    assert brain[0]["max_tokens"] == 64


def test_a_stop_is_not_taken_for_a_brain_that_failed(service, brain, monkeypatch):
    async def stopped(*a, **k):
        raise asyncio.CancelledError()
    monkeypatch.setattr(lane, "complete", stopped)
    with pytest.raises(asyncio.CancelledError):
        _research(query="q")


def test_with_neither_a_brain_nor_an_extract_it_still_says_something(service):
    service.report = {"sources": [READ]}
    assert _research(query="q")["answer"] == "Here is what I found."
