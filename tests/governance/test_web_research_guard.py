"""Governed web research: the policy holds or nothing runs, and no request
reaches a host or address the guard refuses -- the first URL and every
redirect hop alike (operator spec 2026-12-07)."""
from __future__ import annotations

import asyncio
import socket

import pytest

from backend.core.ouroboros.governance.web_research import guard
from backend.core.ouroboros.governance.web_research import policy as web_policy
from tests.governance.web_research_fakes import FakeClient, found, ok, raw_section, redirect
from tests.support.fake_credentials import url_with_credentials

# URLs that carry a user and password: the guard must refuse them. Assembled, never written
# whole (tests/support/fake_credentials.py): a literal one is a finding to every scanner.
USERINFO_ON_AN_ALLOWED_HOST = url_with_credentials(scheme="https", user="user", password="pw",
                                                   host="docs.python.org", path="")
USERINFO_ON_THE_OPEN_WEB = url_with_credentials(scheme="https", user="u", password="p",
                                                host="example.com", path="")


def _run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- policy
def test_the_shipped_section_holds_and_is_on():
    got = web_policy.parse(raw_section())
    assert got is not None and got.backend_order == ("brave", "duckduckgo")
    assert got.endpoint_host("duckduckgo") == "html.duckduckgo.com" and got.key_envs == {"brave": "BRAVE_SEARCH_API_KEY"}


def test_switched_off_is_none_not_an_error():
    assert web_policy.parse(dict(raw_section(), enabled=False)) is None


@pytest.mark.parametrize("key,value", [
    ("max_queries_per_op", 0), ("max_fetch_bytes", -1), ("timeout_s", float("nan")), ("cache_ttl_s", True),
    ("max_redirects", -1), ("max_results", 0), ("max_page_chars", 2.5), ("user_agent", " "),
    ("backend_order", []), ("backend_order", ["brave", "brave"]), ("backend_order", ["google"]),
    ("enabled", "yes"), ("tier0", None), ("allowlist", []), ("backends", None),
])
def test_a_key_that_does_not_hold_is_refused_by_name(key, value):
    with pytest.raises(ValueError, match=key.split("_")[0]):
        web_policy.parse(dict(raw_section(), **{key: value}))


@pytest.mark.parametrize("change", [
    {"tier0": {"pypi_json": "http://pypi.org/pypi/{package}/json", "github_releases": "https://x/{owner}",
               "releases_count": 1}},
    {"tier0": {"pypi_json": "https://p/{package}", "github_releases": "https://g/{owner}", "releases_count": 0}},
    {"allowlist": {"tier1": ["docs.python.org/3"], "tier2": [], "snippets_from_other_hosts": False}},
    {"allowlist": {"tier1": ["a.org"], "tier2": [""], "snippets_from_other_hosts": False}},
    {"allowlist": {"tier1": ["a.org"], "tier2": [], "snippets_from_other_hosts": "no"}},
    {"backends": {"brave": {"endpoint": "http://api.search.brave.com/"}, "duckduckgo": {"endpoint": "https://d/"}}},
    {"backends": {"brave": {"endpoint": "https://b/", "key_env": " "}, "duckduckgo": {"endpoint": "https://d/"}}},
    {"backends": {"brave": {"endpoint": "https://b/"}}},
])
def test_a_nested_entry_that_does_not_hold_is_refused(change):
    with pytest.raises(ValueError, match=web_policy.SECTION):
        web_policy.parse(dict(raw_section(), **change))


def test_a_section_that_is_not_a_mapping_is_refused():
    for raw in (None, {}, [], "web"):
        with pytest.raises(ValueError, match="missing or not a mapping"):
            web_policy.parse(raw)


def test_allowlist_hosts_are_read_whatever_their_case_or_dot():
    got = found(allowlist={"tier1": [" Docs.Python.org. "], "tier2": [], "snippets_from_other_hosts": False})
    assert got.tier1 == frozenset({"docs.python.org"}) and got.tier("docs.python.org") == 1


def test_an_unknown_backend_is_refused_even_with_an_endpoint():
    raw = dict(raw_section(), backend_order=["brave", "google"])
    raw["backends"] = dict(raw["backends"], google={"endpoint": "https://www.google.com/search"})
    with pytest.raises(ValueError, match="each once"):
        web_policy.parse(raw)


def test_a_backend_without_key_env_needs_none():
    got = found()
    assert "duckduckgo" not in got.key_envs and got.endpoint_host("nope") == ""


def test_tiers_match_a_host_and_its_subdomains_only():
    got = found()
    assert got.tier("docs.python.org") == 1 and got.tier("DOCS.python.org.") == 1
    assert got.tier("foo.readthedocs.io") == 1 and got.tier("realpython.com") == 2
    assert got.tier("evilreadthedocs.io") == 0 and got.tier("readthedocs.io.evil.com") == 0 and got.tier("") == 0


def _said(monkeypatch):
    said = []
    monkeypatch.setattr(web_policy.logger, "warning", lambda fmt, *args: said.append(fmt % args))
    web_policy.reset_for_tests()
    return said


def test_a_policy_that_does_not_hold_is_off_and_said_once(monkeypatch):
    from backend.core import policy_file
    said = _said(monkeypatch)
    bad = dict(raw_section(), timeout_s=0)
    monkeypatch.setattr(policy_file, "section", lambda name: bad)
    assert web_policy.settings() is None and web_policy.settings() is None
    assert len(said) == 1 and "timeout_s" in said[0] and "off until it holds" in said[0]
    web_policy.reset_for_tests()
    assert web_policy.settings() is None and len(said) == 2  # reset: said again


def test_a_switched_off_policy_says_so(monkeypatch):
    from backend.core import policy_file
    said = _said(monkeypatch)
    bad = dict(raw_section(), enabled=False)
    monkeypatch.setattr(policy_file, "section", lambda name: bad)
    assert web_policy.settings() is None and web_policy.settings() is None
    assert said == ["[WebResearch] web_research.enabled is false; web research is off"]
    web_policy.reset_for_tests()


def test_a_policy_that_holds_says_nothing(monkeypatch):
    said = _said(monkeypatch)
    assert web_policy.settings() is not None and said == []


# --------------------------------------------------------------------------- addresses
@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
    "224.0.0.1", "240.0.0.1", "::1", "fd00:ec2::254", "fe80::1%en0", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
    "::", "not-an-address", "",
])
def test_every_address_research_must_not_reach_is_restricted(address):
    assert guard.restricted(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "151.101.0.223", "2606:4700::1111", "::ffff:8.8.8.8"])
def test_a_public_address_is_not(address):
    assert not guard.restricted(address)


# --------------------------------------------------------------------------- URLs
@pytest.mark.parametrize("url,reason", [
    ("http://docs.python.org/3/", "scheme"), ("ftp://docs.python.org/", "scheme"), ("docs.python.org", "scheme"),
    ("", "scheme"), ("https://evil.com/", "host"), (USERINFO_ON_AN_ALLOWED_HOST, "host"),
    ("https:///path", "host"), ("https://127.0.0.1/", "address"), ("https://[::1]/", "address"),
    ("https://169.254.169.254/latest/meta-data", "address"), ("https://8.8.8.8/", "host"),
    ("https://docs.python.org.evil.com/", "host"),
])
def test_a_url_the_guard_refuses_names_why(url, reason):
    with pytest.raises(guard.WebRefused) as refused:
        guard.check_url(url, found())
    assert refused.value.reason == reason


def test_an_allowlisted_url_passes_with_its_tier():
    assert guard.check_url("https://docs.python.org/3/", found()) == ("docs.python.org", 1)
    assert guard.check_url("https://realpython.com/x", found()) == ("realpython.com", 2)


def test_an_extra_host_is_allowed_for_that_request_only():
    extra = frozenset({"html.duckduckgo.com"})
    assert guard.check_url("https://html.duckduckgo.com/html/", found(), extra) == ("html.duckduckgo.com", 1)
    with pytest.raises(guard.WebRefused):
        guard.check_url("https://html.duckduckgo.com/html/", found())
    with pytest.raises(guard.WebRefused):
        guard.check_url("http://html.duckduckgo.com/html/", found(), extra)


def test_the_open_web_rule_keeps_the_address_and_scheme_checks():
    rule = guard.open_web()
    assert rule("http://example.com/") == guard.OUTSIDE_TIER == rule("https://anything.example/")
    for url, reason in (("https://10.0.0.1/", "address"), ("file:///etc/passwd", "scheme"),
                        (USERINFO_ON_THE_OPEN_WEB, "host")):
        with pytest.raises(guard.WebRefused) as refused:
            rule(url)
        assert refused.value.reason == reason


def test_the_open_web_rule_refuses_a_url_without_a_host():
    for url in ("http:///x", "https://u@/"):
        with pytest.raises(guard.WebRefused) as refused:
            guard.open_web()(url)
        assert refused.value.reason == "host"


def test_the_open_web_rule_honours_a_domain_list():
    rule = guard.open_web(("Example.com.",))
    assert rule("https://docs.example.com/") == guard.OUTSIDE_TIER and rule("https://example.com/")
    with pytest.raises(guard.WebRefused, match="domain list"):
        rule("https://notexample.com/")


# --------------------------------------------------------------------------- the resolver
class _Inner:
    def __init__(self, *addresses: str) -> None:
        self.addresses, self.closed = addresses, False

    async def resolve(self, host, port=0, family=socket.AF_INET):
        return [{"hostname": host, "host": a, "port": port, "family": family, "proto": 0, "flags": 0}
                for a in self.addresses]

    async def close(self):
        self.closed = True


def test_the_resolver_drops_restricted_answers_and_keeps_public_ones():
    resolver = guard.GuardedResolver(_Inner("127.0.0.1", "93.184.216.34", "169.254.169.254"))
    assert [e["host"] for e in _run(resolver.resolve("docs.python.org", 443))] == ["93.184.216.34"]


def test_a_name_that_resolves_only_inside_is_refused():
    resolver = guard.GuardedResolver(_Inner("10.0.0.5", "::1"))
    with pytest.raises(guard.WebRefused) as refused:
        _run(resolver.resolve("docs.python.org", 443))
    assert refused.value.reason == "address"


def test_the_resolver_closes_its_inner_one():
    inner = _Inner()
    _run(guard.GuardedResolver(inner).close())
    assert inner.closed


def test_a_real_session_never_connects_to_a_rebound_name():
    """The check IS the connection's resolution: a name that answers
    127.0.0.1 is refused before any socket is opened."""
    async def run():
        client = guard.session(found(), resolver=guard.GuardedResolver(_Inner("127.0.0.1")))
        try:
            return await guard.fetch(client, "https://docs.python.org/3/", found())
        finally:
            await client.close()
    with pytest.raises(Exception) as raised:
        _run(run())
    assert "address" in str(raised.value) and "resolves only" in str(raised.value)


def test_a_connector_resolves_through_the_guard_by_default():
    async def made():
        conn = guard.connector(limit=3)
        try:
            return conn._resolver, conn.limit
        finally:
            await conn.close()
    resolver, limit = _run(made())
    assert isinstance(resolver, guard.GuardedResolver) and limit == 3


def test_the_default_resolver_is_aiohttps_own_made_inside_a_loop():
    from aiohttp.resolver import ThreadedResolver
    resolver = guard.GuardedResolver()  # outside any loop: must not raise
    _run(resolver.close())  # nothing made yet, nothing to close

    async def made():
        inner = resolver._lookup()
        assert resolver._lookup() is inner
        await resolver.close()
        return inner
    assert isinstance(_run(made()), ThreadedResolver)


# --------------------------------------------------------------------------- fetch
DOC = "https://docs.python.org/3/"


def test_a_plain_fetch_returns_the_page_with_its_tier():
    client = FakeClient({DOC: ok(b"<p>hi</p>", ETag="e1")})
    got = _run(guard.fetch(client, DOC, found(), {"X-A": "1"}))
    assert (got.status, got.body, got.tier, got.hops, got.truncated) == (200, b"<p>hi</p>", 1, (DOC,), False)
    assert got.headers["ETag"] == "e1"
    method, _, kw = client.requests[0]
    assert method == "GET" and kw["allow_redirects"] is False and kw["headers"] == {"X-A": "1"}


@pytest.mark.parametrize("target,reason", [
    ("http://docs.python.org/3/", "scheme"), ("https://127.0.0.1/admin", "address"),
    ("https://169.254.169.254/latest/meta-data/", "address"), ("https://evil.com/", "host"),
    ("https://[fd00::1]/", "address"),
])
def test_a_redirect_hop_the_guard_refuses_is_never_requested(target, reason):
    client = FakeClient({DOC: redirect(target)})
    with pytest.raises(guard.WebRefused) as refused:
        _run(guard.fetch(client, DOC, found()))
    assert refused.value.reason == reason and client.urls == [DOC]


def test_a_relative_redirect_is_followed_and_checked():
    client = FakeClient({DOC: redirect("/3/library/"), "https://docs.python.org/3/library/": ok(b"lib")})
    got = _run(guard.fetch(client, DOC, found()))
    assert got.url == "https://docs.python.org/3/library/" and got.hops == (DOC, got.url) and got.body == b"lib"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_every_redirect_status_is_followed_by_hand(status):
    client = FakeClient({DOC: redirect("https://pypi.org/x", status), "https://pypi.org/x": ok(b"p")})
    assert _run(guard.fetch(client, DOC, found())).body == b"p"


def test_more_redirects_than_policy_allows_are_refused():
    pages = {f"https://pypi.org/{i}": redirect(f"https://pypi.org/{i + 1}") for i in range(10)}
    client = FakeClient(pages)
    with pytest.raises(guard.WebRefused) as refused:
        _run(guard.fetch(client, "https://pypi.org/0", found(max_redirects=2)))
    assert refused.value.reason == "redirects" and len(client.urls) == 3


def test_exactly_the_allowed_redirects_are_followed():
    pages = {f"https://pypi.org/{i}": redirect(f"https://pypi.org/{i + 1}") for i in range(2)}
    pages["https://pypi.org/2"] = ok(b"end")
    assert _run(guard.fetch(FakeClient(pages), "https://pypi.org/0", found(max_redirects=2))).body == b"end"


def test_no_redirects_allowed_means_the_first_redirect_is_refused():
    client = FakeClient({DOC: redirect("https://pypi.org/")})
    with pytest.raises(guard.WebRefused, match="redirects"):
        _run(guard.fetch(client, DOC, found(max_redirects=0)))


def test_a_redirect_without_location_is_refused():
    client = FakeClient({DOC: (302, {}, b"")})
    with pytest.raises(guard.WebRefused) as refused:
        _run(guard.fetch(client, DOC, found()))
    assert refused.value.reason == "status"


def test_a_body_is_read_to_the_bound_and_no_further():
    client = FakeClient({DOC: ok(b"x" * 50)})
    got = _run(guard.fetch(client, DOC, found(max_fetch_bytes=10)))
    assert got.body == b"x" * 10 and got.truncated


def test_only_one_byte_past_the_bound_is_ever_read():
    client = FakeClient({DOC: ok(b"x" * 50)})
    _run(guard.fetch(client, DOC, found(max_fetch_bytes=10)))
    assert client.responses[0].content.asked == [11]


def test_a_body_exactly_at_the_bound_is_whole():
    got = _run(guard.fetch(FakeClient({DOC: ok(b"x" * 10)}), DOC, found(max_fetch_bytes=10)))
    assert got.body == b"x" * 10 and not got.truncated


def test_a_form_is_posted_once_and_a_redirect_is_a_get():
    ddg = "https://html.duckduckgo.com/html/"
    client = FakeClient({ddg: redirect("https://html.duckduckgo.com/html/2"),
                         "https://html.duckduckgo.com/html/2": ok(b"r")})
    _run(guard.fetch(client, ddg, found(), form={"q": "x"}, also=frozenset({"html.duckduckgo.com"})))
    assert [(m, kw.get("data")) for m, _, kw in client.requests] == [("POST", {"q": "x"}), ("GET", None)]


def test_a_redirect_off_the_extra_host_is_checked_against_the_allowlist():
    ddg = "https://html.duckduckgo.com/html/"
    client = FakeClient({ddg: redirect("https://tracker.example/")})
    with pytest.raises(guard.WebRefused, match="allowlist"):
        _run(guard.fetch(client, ddg, found(), also=frozenset({"html.duckduckgo.com"})))


def test_a_caller_rule_replaces_the_allowlist_but_not_the_hop_checks():
    client = FakeClient({"http://example.com/": redirect("http://192.168.0.1/")})
    with pytest.raises(guard.WebRefused, match="address"):
        _run(guard.fetch(client, "http://example.com/", guard.Limits(3, 100), rule=guard.open_web()))
    assert client.urls == ["http://example.com/"]


def test_a_refusal_carries_its_reason_and_detail():
    refused = guard.WebRefused("host", "evil.com")
    assert (refused.reason, refused.detail, str(refused)) == ("host", "evil.com", "host: evil.com")
