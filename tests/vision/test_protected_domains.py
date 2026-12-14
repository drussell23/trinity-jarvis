"""Protected web pages (Privacy Layer 1b, the rules): exact hosts and whole path segments, never a substring.

Nothing is captured and no browser is asked: addresses are judged against
the real policy's categories and against rules written here.
"""
from __future__ import annotations

import os
import types

import pytest

from backend.core import policy_file, state_dirs
from backend.vision import protected_domains as pd
from backend.vision.protected_domains import CLEAR, PROTECTED, UNCONFIRMED, Rules, Site, Unreadable

BANK = Rules(sites=(Site("bank.example", "", "money"), Site("code.example", "/settings/tokens", "keys")),
             paths=(("/login", "sign_in"),))


@pytest.fixture
def no_personal_file(monkeypatch, tmp_path):
    """The config folder is an empty one: the user's own file is not there."""
    monkeypatch.setattr(state_dirs, "get", lambda: types.SimpleNamespace(config_dir=tmp_path))
    return tmp_path


# ------------------------------------------------------------------ a host is matched whole
@pytest.mark.parametrize("address", [
    "https://bank.example/", "https://bank.example", "http://bank.example/accounts?x=1#top",
    "https://secure.bank.example/a", "https://a.b.bank.example:8443/", "HTTPS://Bank.EXAMPLE./",
    "https" "://user:secret@bank.example/",
])
def test_a_site_and_every_subdomain_of_it_is_protected(address):
    assert pd.verdict(address, BANK) == (PROTECTED, "money")


@pytest.mark.parametrize("address", [
    "https://notbank.example/", "https://bank.example.evil.test/", "https://bank-example.test/",
    "https://evil.test/bank.example", "https://evil.test/?next=https://bank.example/",
    "https://bank.example@evil.test/", "https://bankexample/",
])
def test_a_name_that_only_contains_or_resembles_a_site_is_not_it(address):
    assert pd.verdict(address, BANK) == (CLEAR, "")


def test_an_international_name_and_its_punycode_form_are_one_host():
    rule = Rules(sites=(Site(pd.host_of("bücher.example"), "", "books"),))
    assert rule.sites[0].host == "xn--bcher-kva.example"
    for address in ("https://bücher.example/", "https://xn--bcher-kva.example/", "https://www.BÜCHER.example/"):
        assert pd.verdict(address, rule) == (PROTECTED, "books")
    assert pd.verdict("https://bucher.example/", rule) == (CLEAR, "")        # another name, however alike


# ------------------------------------------------------------------ a path is matched by whole segments
@pytest.mark.parametrize("address", [
    "https://any.test/login", "https://any.test/login/", "https://any.test/login/next?x=1",
    "https://any.test/LOGIN", "https://any.test/%6Cogin", "https://any.test/a/../login", "https://any.test//login",
])
def test_a_path_rule_protects_any_site_at_or_under_that_path(address):
    assert pd.verdict(address, BANK) == (PROTECTED, "sign_in")


@pytest.mark.parametrize("address", [
    "https://any.test/loginhelp", "https://any.test/blog/login", "https://any.test/?login", "https://any.test/",
    "https://any.test/log/in",
])
def test_a_path_that_only_contains_the_rule_is_not_under_it(address):
    assert pd.verdict(address, BANK) == (CLEAR, "")


def test_a_site_with_a_path_is_protected_only_under_that_path():
    assert pd.verdict("https://code.example/settings/tokens", BANK) == (PROTECTED, "keys")
    assert pd.verdict("https://www.code.example/settings/tokens/new", BANK) == (PROTECTED, "keys")
    assert pd.verdict("https://code.example/settings/tokensmith", BANK) == (CLEAR, "")
    assert pd.verdict("https://code.example/someone/project", BANK) == (CLEAR, "")


# ------------------------------------------------------------------ what cannot be confirmed is not clear
@pytest.mark.parametrize("address", [
    None, "", "   ", "about:blank", "chrome://settings/passwords", "file:///Users/someone/taxes.pdf",
    "bank.example/accounts", "https://", "https:///path", "ftp://bank.example/", "https://exa mple.test/",
    "https://[::1/", "javascript:alert(1)",
])
def test_an_address_that_is_not_an_http_address_with_a_host_is_unconfirmed(address):
    assert pd.verdict(address, BANK)[0] == UNCONFIRMED


def test_a_window_may_be_seen_only_when_every_address_it_shows_is_clear():
    assert pd.may_be_seen(["https://news.test/", "https://docs.test/a"], BANK)
    assert not pd.may_be_seen(["https://news.test/", "https://bank.example/"], BANK)
    assert not pd.may_be_seen(["https://news.test/", None], BANK)
    assert not pd.may_be_seen([], BANK)                               # nothing confirmed: not seen


# ------------------------------------------------------------------ the policy's categories
def test_the_policys_categories_are_read_and_judge_as_the_operator_locked_them(no_personal_file):
    known = pd.rules()
    assert {site.category for site in known.sites} == {"auth_sso", "password_vaults", "financial_tax",
                                                       "health_portals", "private_messaging"}
    expected = {
        "https://accounts.google.com/signin/v2": "auth_sso", "https://github.com/login": "auth_sso",
        "https://github.com/settings/tokens": "auth_sso", "https://my.1password.com/vaults": "password_vaults",
        "https://secure07a.chase.com/web/auth": "financial_tax", "https://www.irs.gov/payments": "financial_tax",
        "https://mychart.org/": "health_portals", "https://mail.google.com/mail/u/0/": "private_messaging",
        "https://shop.test/checkout": "auth_sso", "https://dashboard.test/api-keys/new": "auth_sso",
    }
    assert {address: pd.verdict(address, known) for address in expected} == {
        address: (PROTECTED, category) for address, category in expected.items()}
    for address in ("https://github.com/drussell23/JARVIS", "https://www.google.com/search?q=login",
                    "https://docs.python.org/3/library/urllib.parse.html", "https://notchase.com/"):
        assert pd.verdict(address, known) == (CLEAR, "")


def test_no_personal_site_is_in_the_repository(no_personal_file):
    assert all(site.category != pd.PERSONAL for site in pd.rules().sites)
    assert pd.personal_file().parent == no_personal_file and pd.personal_file().name.endswith(".local.yaml")


@pytest.mark.parametrize("broken", [
    None, {}, {"categories": {}}, {"categories": []}, {"categories": {"x": ["bank.example"]}},
    {"categories": {"x": {"sites": "bank.example"}}}, {"categories": {"x": {"sites": ["bank.example", ""]}}},
    {"categories": {"x": {"sites": ["https://bank.example"]}}}, {"categories": {"x": {"paths": ["login"]}}},
    {"categories": {"x": {"paths": ["/"]}}}, {"categories": {"x": {"hosts": ["bank.example"]}}},
])
def test_rules_the_policy_does_not_declare_or_declares_wrongly_are_unreadable(broken, monkeypatch, no_personal_file):
    real = policy_file.section

    def section(name):
        found = real(name)
        if name != "vision_loop":
            return found
        scope = {**found["capture"]["scope"], "protected_domains": broken}
        if isinstance(broken, dict) and broken.get("categories"):
            scope["protected_domains"] = {"local_file": "own.local.yaml", **broken}
        return {**found, "capture": {**found["capture"], "scope": scope}}
    monkeypatch.setattr(policy_file, "section", section)
    with pytest.raises(Unreadable):
        pd.rules()


def test_a_policy_that_cannot_be_read_is_unreadable(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: (_ for _ in ()).throw(OSError("scripted: gone")))
    with pytest.raises(Unreadable, match="cannot be read"):
        pd.rules()


@pytest.mark.parametrize("name", [None, "", "../elsewhere.yaml", "folder/own.yaml", 7])
def test_the_personal_files_name_must_be_a_plain_file_name(name):
    with pytest.raises(Unreadable, match="local_file"):
        pd.personal_file({"local_file": name})


# ------------------------------------------------------------------ the user's own file
def test_the_users_own_sites_are_added_from_their_private_file(no_personal_file):
    own = pd.personal_file()
    own.write_text("sites: [mybank.example, payroll.example/portal]\npaths: [/my-accounts]\n", encoding="utf-8")
    os.chmod(own, 0o600)
    known = pd.rules()
    assert pd.verdict("https://online.mybank.example/", known) == (PROTECTED, pd.PERSONAL)
    assert pd.verdict("https://payroll.example/portal/payslips", known) == (PROTECTED, pd.PERSONAL)
    assert pd.verdict("https://payroll.example/careers", known) == (CLEAR, "")
    assert pd.verdict("https://any.test/my-accounts", known) == (PROTECTED, pd.PERSONAL)
    assert pd.verdict("https://secure.chase.com/", known) == (PROTECTED, "financial_tax")   # the policy's still hold


def test_a_private_file_that_is_absent_or_empty_adds_nothing(no_personal_file):
    assert pd.personal(no_personal_file / "absent.yaml") == Rules()
    empty = no_personal_file / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    assert pd.personal(empty) == Rules()


@pytest.mark.parametrize("text", [
    "sites: [mybank.example\n", "- mybank.example\n", "sites: mybank.example\n", "sites: [mybank.example, 7]\n",
    "sites: ['https://mybank.example']\n", "domains: [mybank.example]\n", "sites: [a.example]\nsites: [b.example]\n",
    "paths: [accounts]\n",
])
def test_a_private_file_that_is_there_and_malformed_is_unreadable(text, no_personal_file):
    pd.personal_file().write_text(text, encoding="utf-8")
    with pytest.raises(Unreadable):
        pd.rules()


def test_a_private_file_that_is_there_and_cannot_be_read_is_unreadable(no_personal_file):
    own = pd.personal_file()
    own.mkdir()                                                    # there, and not a readable file
    with pytest.raises(Unreadable, match="cannot be read"):
        pd.rules()
    own.rmdir()
    own.write_bytes(b"sites: [\xff\xfe]\n")                        # there, and not text
    with pytest.raises(Unreadable, match="cannot be read"):
        pd.rules()
