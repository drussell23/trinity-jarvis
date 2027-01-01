"""Governed web research: where answers come from and how a broken source
is told apart from an empty web -- the 0600 cache, the fail-loud canary,
the policy-ordered search backends and Tier 0 (operator spec 2026-12-07)."""
from __future__ import annotations

import asyncio
import json
import os
import stat

import pytest

from backend.core.ouroboros.governance.web_research import canary as canary_mod
from backend.core.ouroboros.governance.web_research import guard, releases, search
from backend.core.ouroboros.governance.web_research.cache import FOLDER, WebCache, cached_fetch, key
from backend.core.ouroboros.governance.web_research.canary import BackendFailure, Canary
from tests.governance.web_research_fakes import Clock, FakeClient, found, ok, redirect


def _run(coro):
    return asyncio.run(coro)


DOC = "https://docs.python.org/3/"


# --------------------------------------------------------------------------- cache
@pytest.fixture
def cache(tmp_path):
    clock = Clock()
    folder = tmp_path / "web_research"
    return WebCache(folder=lambda: folder, clock=clock), clock, folder


def test_a_page_is_kept_private_by_url_hash_and_served_back(cache):
    store, _, folder = cache
    got = _run(guard.fetch(FakeClient({DOC: ok(b"<p>x</p>", ETag='"e"')}), DOC, found()))
    assert _run(store.put(DOC, got))
    path = folder / f"{key(DOC)}.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and stat.S_IMODE(os.stat(folder).st_mode) == 0o700
    entry = _run(store.get(DOC))
    assert entry["url"] == DOC and entry["etag"] == '"e"' and entry["body"] == "<p>x</p>" and entry["tier"] == 1
    assert key(DOC) == key(DOC) != key(DOC + "x") and len(key(DOC)) == 64


def test_the_cache_folder_is_the_private_state_cache(monkeypatch, tmp_path):
    from backend.core import state_dirs
    asked = []

    class _Dirs:
        def ensure(self, role, *parts):
            asked.append((role, parts))
            return tmp_path
    monkeypatch.setattr(state_dirs, "get", lambda: _Dirs())
    WebCache()._path(DOC)
    assert asked == [("cache", FOLDER)] and FOLDER == ("web_research",)


def test_only_a_200_is_kept(cache):
    store, _, folder = cache
    for status in (203, 304, 404, 500):
        fetched = guard.Fetched(url=DOC, status=status, headers={}, body=b"x", tier=1)
        assert not _run(store.put(DOC, fetched))
    assert not folder.exists() or not list(folder.glob("*.json"))


def test_an_unreadable_or_foreign_entry_is_a_miss(cache):
    store, _, folder = cache
    folder.mkdir(parents=True)
    (folder / f"{key(DOC)}.json").write_text("{not json")
    assert _run(store.get(DOC)) is None
    (folder / f"{key(DOC)}.json").write_text(json.dumps({"url": "https://other/"}))
    assert _run(store.get(DOC)) is None
    (folder / f"{key(DOC)}.json").write_text(json.dumps(["a"]))
    assert _run(store.get(DOC)) is None


@pytest.mark.parametrize("fault", [OSError("disk gone"), RuntimeError("state dir refused")])
def test_a_cache_that_cannot_be_read_or_written_never_raises(fault):
    def broken():
        raise fault
    store = WebCache(folder=broken)
    assert _run(store.get(DOC)) is None
    assert not _run(store.put(DOC, guard.Fetched(url=DOC, status=200, headers={}, body=b"x", tier=1)))
    assert _run(store.touch(DOC, {"url": DOC, "fetched_at": 0}))["url"] == DOC


def test_freshness_is_the_policy_ttl(cache):
    store, clock, _ = cache
    entry = {"fetched_at": clock.now - 10}
    assert store.fresh(entry, 11) and not store.fresh(entry, 10) and not store.fresh(None, 100)
    assert not store.fresh({}, 100)


def test_an_old_entry_earns_conditional_headers():
    assert WebCache.validators({"etag": '"e"', "last_modified": "Mon"}) == {
        "If-None-Match": '"e"', "If-Modified-Since": "Mon"}
    assert WebCache.validators({"etag": "", "last_modified": "Mon"}) == {"If-Modified-Since": "Mon"}
    assert WebCache.validators(None) == {} == WebCache.validators({})


def test_a_fresh_hit_makes_no_request(cache):
    store, _, _ = cache
    _run(cached_fetch(FakeClient({DOC: ok(b"one")}), DOC, found(), store))
    client = FakeClient({DOC: ok(b"two")})
    got = _run(cached_fetch(client, DOC, found(), store))
    assert got.body == b"one" and got.headers["X-Web-Research-Cache"] == "hit" and client.urls == []


def test_a_stale_entry_is_revalidated_and_a_304_serves_it_fresh_again(cache):
    store, clock, _ = cache
    _run(cached_fetch(FakeClient({DOC: ok(b"one", ETag='"e"')}), DOC, found(), store))
    clock.now += found().cache_ttl_s + 1
    client = FakeClient({DOC: (304, {}, b"")})
    got = _run(cached_fetch(client, DOC, found(), store))
    assert got.body == b"one" and client.requests[0][2]["headers"] == {"If-None-Match": '"e"'}
    assert _run(store.get(DOC))["fetched_at"] == clock.now
    assert _run(cached_fetch(FakeClient(), DOC, found(), store)).body == b"one"  # fresh again: no request


def test_a_stale_entry_replaced_by_a_new_page(cache):
    store, clock, _ = cache
    _run(cached_fetch(FakeClient({DOC: ok(b"one")}), DOC, found(), store))
    clock.now += found().cache_ttl_s
    assert _run(cached_fetch(FakeClient({DOC: ok(b"two")}), DOC, found(), store)).body == b"two"
    assert _run(store.get(DOC))["body"] == "two"


def test_a_304_without_an_entry_is_returned_as_it_is(cache):
    store, _, _ = cache
    assert _run(cached_fetch(FakeClient({DOC: (304, {}, b"")}), DOC, found(), store)).status == 304


def test_a_kept_page_is_refused_once_its_host_leaves_the_allowlist(cache):
    store, _, _ = cache
    _run(cached_fetch(FakeClient({DOC: ok()}), DOC, found(), store))
    narrower = found(allowlist={"tier1": ["pypi.org"], "tier2": [], "snippets_from_other_hosts": False})
    with pytest.raises(guard.WebRefused, match="allowlist"):
        _run(cached_fetch(FakeClient(), DOC, narrower, store))


def test_a_redirected_page_is_kept_under_the_url_asked_for(cache):
    store, _, _ = cache
    target = "https://docs.python.org/3/index.html"
    _run(cached_fetch(FakeClient({DOC: redirect(target), target: ok(b"idx")}), DOC, found(), store))
    hit = _run(cached_fetch(FakeClient(), DOC, found(), store))
    assert hit.url == target and hit.hops == (DOC,) and hit.body == b"idx"


def test_a_truncated_page_stays_marked_truncated(cache):
    store, _, _ = cache
    _run(cached_fetch(FakeClient({DOC: ok(b"x" * 20)}), DOC, found(max_fetch_bytes=5), store))
    assert _run(cached_fetch(FakeClient(), DOC, found(), store)).truncated


# --------------------------------------------------------------------------- canary
def test_a_failure_is_degraded_and_rests_for_the_backoff():
    clock = Clock()
    health = Canary(clock=clock)
    rest = health.failed("duckduckgo", BackendFailure(canary_mod.PARSE_FAILED, "layout changed"))
    assert rest > 0 and not health.usable("duckduckgo") and health.usable("brave")
    assert health.state("duckduckgo") == "degraded (parse_failed)" and health.state("brave") == "ok"
    clock.now += rest
    assert health.usable("duckduckgo") and health.state("duckduckgo") == "degraded (parse_failed)"


def test_repeated_failures_rest_longer_and_an_answer_starts_over():
    clock = Clock()
    health = Canary(clock=clock)
    first = health.failed("brave", BackendFailure(canary_mod.RATE_LIMITED, "429"))
    second = health.failed("brave", BackendFailure(canary_mod.RATE_LIMITED, "429"))
    assert second > first * 1.2
    health.answered("brave")
    assert health.usable("brave") and health.state("brave") == "ok"
    assert health.failed("brave", BackendFailure(canary_mod.RATE_LIMITED, "429")) < second


def test_the_senses_lines_name_the_reason_and_the_rest():
    clock = Clock()
    health = Canary(clock=clock)
    rest = health.failed("duckduckgo", BackendFailure(canary_mod.RATE_LIMITED, "duckduckgo answered 429"))
    lines = health.lines(["brave", "duckduckgo"])
    assert lines[0] == "web research · brave: ok"
    assert lines[1] == (f"web research · duckduckgo: degraded (rate_limited), resting {rest:.0f} s"
                        " — duckduckgo answered 429")
    clock.now += rest + 1
    assert health.lines(["duckduckgo"]) == ["web research · duckduckgo: degraded (rate_limited)"
                                            " — duckduckgo answered 429"]


def test_an_unknown_reason_is_refused():
    with pytest.raises(ValueError, match="unknown canary reason"):
        BackendFailure("broken", "x")
    assert BackendFailure(canary_mod.UNREACHABLE, "d").reason == "unreachable"


def test_the_process_has_one_canary_until_reset():
    canary_mod.reset_for_tests()
    one = canary_mod.canary()
    assert canary_mod.canary() is one
    canary_mod.reset_for_tests()
    assert canary_mod.canary() is not one


def test_a_cancelled_backoff_is_not_counted():
    health = Canary()
    with pytest.raises(asyncio.CancelledError):
        health._of("brave").pacer.backoff(asyncio.CancelledError())
    assert health._of("brave").pacer.failures == 0


# --------------------------------------------------------------------------- parsing
DDG_HIT = (b'<div class="results"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org'
           b'%2F3%2F&amp;rut=x">Py <b>docs</b></a><a class="result__snippet">The &amp; docs</a></div>')


def test_duckduckgo_hits_are_unwrapped_and_cleaned():
    assert search.parse_duckduckgo(DDG_HIT, found()) == [search.Hit("Py docs", "https://docs.python.org/3/", "The & docs")]


def test_duckduckgo_saying_no_results_is_an_empty_answer():
    assert search.parse_duckduckgo(b'<div class="results"><div class="no-results">No results.</div></div>', found()) == []


@pytest.mark.parametrize("page", [b"", b"<html>captcha</html>", b"No results.", b'<div class="results"></div>',
                                  b'<div class="no-results"></div>'])
def test_a_duckduckgo_page_it_cannot_read_is_parse_failed_never_empty(page):
    with pytest.raises(BackendFailure) as failure:
        search.parse_duckduckgo(page, found())
    assert failure.value.reason == canary_mod.PARSE_FAILED


def test_a_direct_duckduckgo_link_is_unescaped():
    page = b'<a class="result__a" href="https://pypi.org/p?a=1&amp;b=2">T</a><a class="result__snippet">S</a>'
    assert search.parse_duckduckgo(page, found())[0].url == "https://pypi.org/p?a=1&b=2"


def test_a_direct_duckduckgo_link_is_kept_as_it_is():
    page = b'<a class="result__a" href="https://pypi.org/p">T</a><a class="result__snippet">S</a>'
    assert search.parse_duckduckgo(page, found())[0].url == "https://pypi.org/p"


def test_text_is_bounded_by_policy():
    page = b'<a class="result__a" href="https://pypi.org/p">' + b"T" * 50 + b'</a><a class="result__snippet">S</a>'
    assert search.parse_duckduckgo(page, found(max_snippet_chars=5))[0].title == "TTTTT"


def test_brave_results_are_read():
    body = json.dumps({"web": {"results": [{"title": "<b>A</b>", "url": "https://pypi.org/a", "description": "d"}]}})
    assert search.parse_brave(body.encode(), found()) == [search.Hit("A", "https://pypi.org/a", "d")]
    assert search.parse_brave(b'{"query": {}}', found()) == []


@pytest.mark.parametrize("body", [b"not json", b'{"web": {"results": {}}}', b'{"web": {"results": [{"title": 1}]}}',
                                  b'{"web": []}', b"[]"])
def test_a_brave_answer_in_another_shape_is_parse_failed(body):
    with pytest.raises(BackendFailure) as failure:
        search.parse_brave(body, found())
    assert failure.value.reason == canary_mod.PARSE_FAILED


# --------------------------------------------------------------------------- backends in order
BRAVE = "https://api.search.brave.com/res/v1/web/search"
DDG = "https://html.duckduckgo.com/html/"
BRAVE_OK = json.dumps({"web": {"results": [{"title": "B", "url": "https://pypi.org/b", "description": ""}]}}).encode()


def _brave_url(query="q"):
    from urllib.parse import urlencode
    return f"{BRAVE}?{urlencode({'q': query, 'count': found().max_results * 3})}"


def test_without_its_key_brave_is_skipped_and_said(monkeypatch):
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    client = FakeClient({DDG: ok(DDG_HIT)})
    backend, hits, skipped = _run(search.search(client, "q", found(), Canary()))
    assert backend == "duckduckgo" and hits[0].url == "https://docs.python.org/3/"
    assert skipped == ["brave: no BRAVE_SEARCH_API_KEY"] and client.urls == [DDG]


def test_brave_with_its_key_answers_first_and_sends_it(monkeypatch):
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", " k ")
    client = FakeClient({_brave_url(): ok(BRAVE_OK)})
    health = Canary()
    assert _run(search.search(client, "q", found(), health))[:2] == ("brave", [search.Hit("B", "https://pypi.org/b", "")])
    assert client.requests[0][2]["headers"]["X-Subscription-Token"] == "k" and health.state("brave") == "ok"


@pytest.mark.parametrize("status,reason", [(429, "rate_limited"), (503, "rate_limited"), (500, "unreachable"),
                                           (403, "unreachable")])
def test_a_failing_backend_is_marked_and_the_next_one_asked(monkeypatch, status, reason):
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    client = FakeClient({_brave_url(): (status, {}, b""), DDG: ok(DDG_HIT)})
    health = Canary()
    backend, _, skipped = _run(search.search(client, "q", found(), health))
    assert backend == "duckduckgo" and skipped == [f"brave: {reason}"]
    assert health.state("brave") == f"degraded ({reason})" and not health.usable("brave")


def test_a_resting_backend_is_not_asked(monkeypatch):
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    health = Canary()
    health.failed("brave", BackendFailure(canary_mod.RATE_LIMITED, "429"))
    client = FakeClient({DDG: ok(DDG_HIT)})
    _, _, skipped = _run(search.search(client, "q", found(), health))
    assert client.urls == [DDG] and skipped == ["brave: degraded (rate_limited), resting"]


def test_when_no_backend_answers_the_last_failure_is_raised(monkeypatch):
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    client = FakeClient({DDG: ok(b"<html>captcha</html>")})
    with pytest.raises(BackendFailure) as failure:
        _run(search.search(client, "q", found(), Canary()))
    assert failure.value.reason == "parse_failed"


def test_when_no_backend_can_be_asked_that_is_said(monkeypatch):
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    health = Canary()
    health.failed("duckduckgo", BackendFailure(canary_mod.PARSE_FAILED, "x"))
    with pytest.raises(BackendFailure, match="no search backend could be asked .*no BRAVE_SEARCH_API_KEY.*resting"):
        _run(search.search(FakeClient(), "q", found(), health))


def test_a_network_error_is_unreachable_and_marked(monkeypatch):
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    client = FakeClient(raise_for={DDG: OSError("reset")})
    health = Canary()
    with pytest.raises(BackendFailure) as failure:
        _run(search.search(client, "q", found(), health))
    assert failure.value.reason == "unreachable" and "OSError" in failure.value.detail
    assert health.state("duckduckgo") == "degraded (unreachable)"


def test_a_guard_refusal_is_policy_and_never_marks_the_backend(monkeypatch):
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    client = FakeClient({DDG: redirect("https://127.0.0.1/")})
    health = Canary()
    with pytest.raises(guard.WebRefused):
        _run(search.search(client, "q", found(), health))
    assert health.state("duckduckgo") == "ok" and health.usable("duckduckgo")


def test_a_good_answer_clears_a_degraded_backend(monkeypatch):
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    clock = Clock()
    health = Canary(clock=clock)
    clock.now += health.failed("duckduckgo", BackendFailure(canary_mod.PARSE_FAILED, "x")) + 1
    _run(search.search(FakeClient({DDG: ok(DDG_HIT)}), "q", found(), health))
    assert health.state("duckduckgo") == "ok"


def test_duckduckgo_is_asked_by_post_with_the_query_only():
    client = FakeClient({DDG: ok(DDG_HIT)})
    _run(search.ASK["duckduckgo"](client, "how to x", found(), ""))
    assert client.requests[0][0] == "POST" and client.requests[0][2]["data"] == {"q": "how to x"}


# --------------------------------------------------------------------------- Tier 0
PYPI = "https://pypi.org/pypi/aiohttp/json"
RELEASES = "https://api.github.com/repos/aio-libs/aiohttp/releases?per_page=5"


def _pypi(**info):
    base = {"version": "3.13.4", "summary": "async http", "requires_python": ">=3.9", "description": "Long text",
            "project_urls": {"Source": "https://github.com/aio-libs/aiohttp", "Docs": "https://docs.aiohttp.org"},
            "home_page": "https://github.com/aio-libs/aiohttp"}
    base.update(info)
    return ok(json.dumps({"info": base}).encode(), **{"Content-Type": "application/json"})


def _releases(n=7):
    rows = [{"tag_name": f"v3.13.{i}", "published_at": f"2026-1{i % 3}-01", "body": f"fix {i}\n\nmore"} for i in range(n)]
    return ok(json.dumps(rows).encode())


@pytest.mark.parametrize("name,good", [("aiohttp", True), ("Py-Yaml.x_1", True), ("a", True), ("../etc", False),
                                       ("a/b", False), ("", False), ("-a", False), ("a" * 101, False)])
def test_only_a_package_name_is_asked_about(name, good):
    assert releases.valid_package(name) is good


def test_the_github_repository_is_found_among_the_project_urls():
    assert releases.github_repo(["https://docs.x", "https://www.github.com/o/r.git", "https://github.com/a/b"]) == ("o", "r")
    assert releases.github_repo(["https://github.com/o/r/tree/main"]) == ("o", "r")
    assert releases.github_repo(["https://github.com/o", "https://gitlab.com/o/r", "https://github.com.evil/o/r"]) is None
    assert releases.github_repo(["https://github.com/sponsors", "https://github.com/a/b"]) == ("a", "b")


def test_project_info_reads_only_the_shape_it_knows():
    doc = json.loads(_pypi()[2])
    info = releases.project_info(doc)
    assert info["version"] == "3.13.4" and info["urls"] == ["https://github.com/aio-libs/aiohttp",
                                                             "https://docs.aiohttp.org"]
    for other in (None, [], {"info": []}, {"info": {"version": ""}}, {}):
        assert releases.project_info(other) is None


def test_the_home_page_counts_when_there_are_no_project_urls():
    info = releases.project_info({"info": {"version": "1", "home_page": "https://github.com/o/r", "project_urls": None}})
    assert info["urls"] == ["https://github.com/o/r"]


def test_a_release_that_is_not_an_object_is_skipped():
    assert releases.release_lines(["junk", 3, None], found()) == []


def test_release_lines_are_bounded_by_policy():
    rows = json.loads(_releases()[2])
    lines = releases.release_lines(rows + ["junk"], found(max_snippet_chars=4))
    assert len(lines) == 5 and lines[0] == "- v3.13.0 · 2026-10-01: fix "
    assert releases.release_lines({"x": 1}, found()) == [] and releases.release_lines([{"tag_name": "v1"}], found()) == ["- v1"]


def test_tier0_reads_pypi_then_the_github_releases(cache):
    store, _, _ = cache
    client = FakeClient({PYPI: _pypi(), RELEASES: _releases()})
    answer = _run(releases.tier0(client, "aiohttp", found(), store))
    assert answer.sources == (PYPI, RELEASES) and client.urls == [PYPI, RELEASES]
    assert "# aiohttp 3.13.4 (PyPI)" in answer.text and "Requires Python: >=3.9" in answer.text
    assert "Latest releases of aio-libs/aiohttp on GitHub:" in answer.text and "v3.13.4" in answer.text


def test_tier0_without_a_github_repository_is_pypi_alone(cache):
    store, _, _ = cache
    client = FakeClient({PYPI: _pypi(project_urls={}, home_page="https://docs.aiohttp.org", requires_python="")})
    answer = _run(releases.tier0(client, "aiohttp", found(), store))
    assert answer.sources == (PYPI,) and "Requires Python" not in answer.text


def test_tier0_for_an_unknown_or_unnamed_package_is_none(cache):
    store, _, _ = cache
    assert _run(releases.tier0(FakeClient(), "aiohttp", found(), store)) is None
    client = FakeClient()
    assert _run(releases.tier0(client, "../x", found(), store)) is None and client.urls == []


@pytest.mark.parametrize("answer", [(404, {}, json.dumps({"info": {"version": "9"}}).encode()), ok(b"not json")])
def test_a_pypi_answer_that_is_not_a_record_is_no_answer(cache, answer):
    store, _, _ = cache
    assert _run(releases.tier0(FakeClient({PYPI: answer}), "aiohttp", found(), store)) is None


def test_the_description_is_bounded_by_policy(cache):
    store, _, _ = cache
    client = FakeClient({PYPI: _pypi(description="d" * 100, project_urls={}, home_page="")})
    answer = _run(releases.tier0(client, "aiohttp", found(max_page_chars=7), store))
    assert "d" * 7 in answer.text and "d" * 8 not in answer.text


def test_releases_that_say_nothing_are_left_out(cache):
    store, _, _ = cache
    client = FakeClient({PYPI: _pypi(), RELEASES: ok(b"[]")})
    assert _run(releases.tier0(client, "aiohttp", found(), store)).sources == (PYPI,)
