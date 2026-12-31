"""Which windows may be in a picture that leaves the Mac (operator rule W2(a))."""
from __future__ import annotations

from dataclasses import replace

import pytest

from backend.core import policy_file, preference_files
from backend.core.egress_verdict import CLEAN, sensitive, unknown
from backend.core.secure_input import SecureInput
from backend.vision import protected_domains, sending_rule, system_layers
from backend.vision.sending_rule import App, Kind, Unreadable

LEVELS = {"desktop_icon": -100, "normal": 0, "floating": 3, "modal_panel": 8, "main_menu": 24, "status": 25}
EDITOR = App("com.example.Editor", "com.example.Editor", None, Kind.OTHER)
BROWSER = App("com.example.browser", "com.example.browser", None, Kind.BROWSER)
SERVER = App(None, "com.apple.WindowServer", "com.apple.WindowServer")


@pytest.fixture(autouse=True)
def _own_files(monkeypatch, tmp_path):
    monkeypatch.setattr(protected_domains, "personal_file", lambda declared=None: tmp_path / "none.yaml")
    monkeypatch.setattr(preference_files, "forbidden_apps", lambda root=None: frozenset({"com.example.forbidden"}))
    monkeypatch.setattr(system_layers, "level_named", LEVELS.__getitem__)
    monkeypatch.setattr(system_layers.declared, "__defaults__", (LEVELS.__getitem__,))


@pytest.fixture
def known(_own_files):
    return sending_rule.rule()


@pytest.mark.parametrize("change, verdict", [
    ({}, CLEAN), ({"kind": Kind.BROWSER}, CLEAN), ({"signed_as": "COM.example.editor"}, CLEAN),
    ({"bundle_id": None}, unknown("app_unnamed")), ({"bundle_id": "  "}, unknown("app_unnamed")),
    ({"signed_as": None}, unknown("app_unverified")), ({"signed_as": "com.example.other"}, unknown("app_unverified")),
    ({"kind": Kind.UNKNOWN}, unknown("app_kind_unread")), ({"kind": Kind.MAIL}, sensitive("mail_app"))])
def test_an_app_is_sent_only_when_it_is_known_all_through(change, verdict, known):
    assert sending_rule.app_verdict(replace(EDITOR, **change), known) == verdict


@pytest.mark.parametrize("bundle, reason", [
    ("com.1password.mac", "protected_app"), ("COM.APPLE.keychainaccess", "protected_app"), ("com.apple.mail", "protected_app"),
    ("com.example.forbidden", "protected_app"), ("com.microsoft.Outlook", "private_app"), ("NET.whatsapp.WhatsApp", "private_app"),
    ("com.apple.ScreenContinuity", "private_app")])
def test_private_apps_stay_home_as_the_policy_ships_whatever_they_open(bundle, reason, known):
    for kind in Kind:
        assert sending_rule.app_verdict(App(bundle, bundle, None, kind), known) == sensitive(reason)


@pytest.mark.parametrize("app, verdict", [
    (EDITOR, CLEAN), (BROWSER, unknown("page_address_unread")), (replace(EDITOR, kind=Kind.MAIL), sensitive("mail_app")),
    (replace(BROWSER, signed_as=None), unknown("app_unverified"))])
def test_a_title_is_told_only_of_a_known_app_that_shows_no_web_page(app, verdict, known):
    assert sending_rule.words_verdict(app, known) == verdict


def test_the_level_answers_before_the_app_and_what_is_left_is_looked_into(known):
    assert sending_rule.settled(-101, SERVER, known) == CLEAN
    assert sending_rule.settled(24, SERVER, known) == sensitive("system_layer")
    assert sending_rule.settled(103, EDITOR, known) == unknown("unrecognized_layer")
    assert sending_rule.settled(-101, EDITOR, known) == unknown("unverified_layer_owner")
    assert sending_rule.settled(0, SERVER, known) == unknown("app_unnamed")
    assert sending_rule.settled(0, EDITOR, known) is None


@pytest.mark.parametrize("addresses, verdict", [
    ([], unknown("page_address_unread")), ([None], unknown("page_not_known_clear")), (["about:blank"], unknown("page_not_known_clear")),
    (["https://example.com", None], unknown("page_not_known_clear")), (["https://secure.chase.com/a"], sensitive("protected_page")),
    (["https://mail.google.com/mail"], sensitive("protected_page")), (["https://example.com/login"], sensitive("protected_page")),
    (["https://example.com", "https://chase.com"], sensitive("protected_page")), ([None, "https://chase.com"], sensitive("protected_page")),
    (["https://notchase.com"], CLEAN)])
def test_a_browser_is_judged_by_every_page_its_window_shows(addresses, verdict, known):
    assert sending_rule.page_verdict(BROWSER, addresses, known) == verdict


def test_another_app_has_no_page_to_judge_unless_it_names_one(known):
    assert sending_rule.page_verdict(EDITOR, [], known) == CLEAN
    assert sending_rule.page_verdict(EDITOR, ["https://chase.com"], known) == sensitive("protected_page")


@pytest.mark.parametrize("said, mine, other", [
    (SecureInput(False), CLEAN, CLEAN), (SecureInput(True, 7), sensitive("secure_input"), CLEAN),
    (SecureInput(True, None), unknown("secure_input_holder_unread"), unknown("secure_input_holder_unread")),
    (SecureInput(None, 7), unknown("secure_input_unread"), unknown("secure_input_unread")),
    (None, unknown("secure_input_unread"), unknown("secure_input_unread"))])
def test_the_app_holding_the_keyboard_in_secure_entry_stays_home(said, mine, other):
    """sudo in a terminal: no password field, only this."""
    assert sending_rule.secure_input_verdict(7, said) == mine and sending_rule.secure_input_verdict(8, said) == other


def test_what_a_window_shows_needs_both_its_page_and_its_fields(known):
    page = ["https://example.com"]
    assert sending_rule.shown_verdict(BROWSER, page, CLEAN, known) == CLEAN
    assert sending_rule.shown_verdict(BROWSER, page, unknown("page_kept_back"), known) == unknown("page_kept_back")
    assert sending_rule.shown_verdict(BROWSER, [], sensitive("password_field"), known) == sensitive("password_field")


@pytest.mark.parametrize("sending", [None, {}, [], {"private_app_classes": []}, {"private_app_classes": "com.example.mail"},
                                     {"private_app_classes": ["com.example.mail", ""]}, {"private_app_classes": [3]}])
def test_a_policy_that_does_not_say_what_is_private_lets_nothing_be_sent(sending, monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: {"sending": sending} if name == "vision_egress" else real(name))
    with pytest.raises(Unreadable, match="private_app_classes"):
        sending_rule.rule()


@pytest.mark.parametrize("module, name, error", [
    (protected_domains, "rules", protected_domains.Unreadable), (system_layers, "declared", system_layers.Unreadable),
    (policy_file, "section", ValueError)])
def test_any_part_of_the_policy_that_cannot_be_read_lets_nothing_be_sent(module, name, error, monkeypatch):
    def broken(*_):
        raise error("scripted")
    monkeypatch.setattr(module, name, broken)
    with pytest.raises(Unreadable):
        sending_rule.rule()
