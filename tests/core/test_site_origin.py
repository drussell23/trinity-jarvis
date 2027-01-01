"""site_origin: one strict reading of an address, for the site asked for and the site shown."""
import dataclasses

import pytest

from backend.core import site_origin as so

LIMITS = so.limits()


def of(address, **over):
    return so.of(address, dataclasses.replace(LIMITS, **over))


def why(address, **over):
    with pytest.raises(so.NotASite) as refused:
        of(address, **over)
    assert str(address) == "" or str(address) not in str(refused.value)      # the address is never repeated
    return refused.value.reason


@pytest.mark.parametrize("address, host, port", [
    ("https://example.com", "example.com", 443), ("https://EXAMPLE.com:443/a?b#c", "example.com", 443),
    ("https://example.com./x", "example.com", 443), ("https://example.com:8443/", "example.com", 8443),
    ("https://bücher.example/", "xn--bcher-kva.example", 443), ("https://xn--bcher-kva.example", "xn--bcher-kva.example", 443),
    ("https://93.184.216.34/", "93.184.216.34", 443)])
def test_an_address_comes_to_its_scheme_host_and_port(address, host, port):
    assert of(address) == so.Origin("https", host, port)


def test_a_bare_host_is_the_site_at_its_secure_address():
    assert so.named("Example.com", LIMITS) == of("https://example.com")
    for wrong in ("example.com/login", "https://example.com", "a@example.com", "example", ""):
        with pytest.raises(so.NotASite):
            so.named(wrong, LIMITS)


def test_two_sites_are_one_only_when_all_three_match():
    site = of("https://example.com")
    others = [of(a) for a in ("https://mail.example.com", "https://example.com.evil.io", "https://example.com:8443",
                              "https://notexample.com")] + [of("http://example.com:443", schemes=("http", "https"))]
    assert site not in others and len(set(others)) == 5


@pytest.mark.parametrize("address", ["http://example.com", "file:///etc/hosts", "chrome://settings", "javascript:alert(1)",
                                     "data:text/html,hi", "ftp://example.com", "about:blank", "example.com", "", None])
def test_only_a_scheme_of_the_policy_is_a_site(address):
    assert why(address) == "scheme"


@pytest.mark.parametrize("address, reason", [
    ("https://example.com@evil.io", "userinfo"), ("https://a:" + "b@example.com", "userinfo"), ("https://@example.com", "userinfo"),
    ("https://example.com\\@evil.io", "characters"), ("https://exa mple.com", "characters"),
    ("https://example.com\t", "characters"), ("https://exam\nple.com", "characters"), ("https://example.com/\x00", "characters"),
    ("https://", "host"), ("https://[::1]/", "host"), ("https://[::1", "host"), ("https://exa%6dple.com", "host"), ("https://-a.example", "host"),
    ("https://a..example", "host"), ("https://example", "host"), ("https://faß.example", "host"),
    ("https://ｅxample.com", "host"), ("https://exa_mple.com", "host"), ("https://" + "a" * 64 + ".com", "host"),
    ("https://example.com:0", "port"), ("https://example.com:99999", "port"), ("https://example.com:x", "port")])
def test_what_could_be_read_two_ways_is_no_site(address, reason):
    assert why(address) == reason


@pytest.mark.parametrize("address", ["https://127.0.0.1", "https://10.1.2.3", "https://192.168.1.1:8443", "https://172.16.0.9",
                                     "https://169.254.169.254/latest", "https://0.0.0.0", "https://localhost",
                                     "https://a.localhost", "https://127.0.0.1.", "https://localhost.", "https://printer.local", "https://db.internal"])
def test_this_mac_and_the_home_network_are_not_sites_unless_opted_in(address):
    assert why(address) == "private_network"
    assert of(address if not address.startswith("https://localhost") else "https://a.localhost", private_networks=(), private_names=())


@pytest.mark.parametrize("address", ["https://127.1", "https://2130706433", "https://0x7f.0.0.1", "https://0177.0.0.1",
                                     "https://1.2.3.4.5", "https://example.0x10"])
def test_a_number_written_another_way_is_no_site(address):
    assert why(address, private_networks=()) == "host"


@pytest.mark.parametrize("where, private", [
    ("/login", True), ("/account/Sign-In", True), ("/a/oauth/authorize", True), ("/%6cogin", True), ("/x/../login", True),
    ("/#/login", True), ("/app#!/billing/cards", True), ("/login.html", True), ("/shop/checkout/", True),
    ("/", False), ("/flights/paris", False), ("/loginhelp", False), ("/authors/smith", False), ("/?next=/login", False)])
def test_sign_in_and_payment_pages_are_known_by_a_whole_step_of_the_path(where, private):
    assert so.private_page("https://example.com" + where, LIMITS) is private


def test_the_policy_says_every_limit():
    assert LIMITS.schemes == ("https",) and {"login", "checkout", "password", "2fa"} <= LIMITS.private_steps
    assert len(LIMITS.private_networks) >= 5 and "localhost" in LIMITS.private_names
