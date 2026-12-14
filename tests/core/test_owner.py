"""JARVIS names the operator one way, by the best evidence there is."""
from __future__ import annotations

import pytest

from backend.core import host_platform, owner


@pytest.fixture(autouse=True)
def _no_declarations(monkeypatch):
    for var in ("JARVIS_OWNER_NAME", "JARVIS_USER_NAME", "JARVIS_OWNER_ADDRESS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(host_platform, "_account_full_name", "")


def test_the_declaration_wins(monkeypatch):
    monkeypatch.setattr(host_platform, "_account_full_name", "Someone Else")
    monkeypatch.setenv("JARVIS_OWNER_NAME", "operator")
    assert owner.owner_name() == "operator"
    assert owner.owner_full_name() == "operator"


def test_the_legacy_variable_is_an_alias(monkeypatch):
    monkeypatch.setenv("JARVIS_USER_NAME", "Ada")
    assert owner.owner_name() == "Ada"


def test_then_the_os_accounts_full_name(monkeypatch):
    monkeypatch.setattr(host_platform, "_account_full_name", "Grace Hopper")
    assert owner.owner_name() == "Grace"


def test_never_the_login_name_and_never_there(monkeypatch):
    monkeypatch.setenv("USERNAME", "Jarvis")
    monkeypatch.setenv("USER", "Jarvis")
    assert owner.owner_name() == "Sir"


def test_the_form_of_address_is_declared(monkeypatch):
    monkeypatch.setenv("JARVIS_OWNER_ADDRESS", "Ma'am")
    assert owner.owner_name() == "Ma'am"


def test_a_name_the_caller_was_given_wins(monkeypatch):
    monkeypatch.setenv("JARVIS_OWNER_NAME", "Ada Lovelace")
    assert owner.owner_full_name("Grace Hopper") == "Grace Hopper"
    assert owner.owner_name("Grace") == "Grace"


def test_no_name_given_means_the_owner(monkeypatch):
    monkeypatch.setenv("JARVIS_OWNER_NAME", "Ada Lovelace")
    assert owner.owner_full_name(None) == "Ada Lovelace"
    assert owner.owner_name(None) == "Ada"


def test_an_empty_name_is_given_not_replaced(monkeypatch):
    # a caller that rejects a blank speaker must still see the blank
    monkeypatch.setenv("JARVIS_OWNER_NAME", "Ada Lovelace")
    assert owner.owner_full_name("") == ""
    assert owner.owner_name("") == ""
