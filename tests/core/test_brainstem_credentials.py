"""The brainstem's pairing comes from the Keychain (an in-memory store here), never
the environment; a missing or unusable item fails closed and names only the account."""
from __future__ import annotations

import pytest

from brainstem import credentials as cr
from brainstem.config import BrainstemConfig

SECRET = "ab" * 32
PAIRED = {cr.DEVICE_ID: "mac-test", cr.DEVICE_SECRET: SECRET, cr.VERCEL_URL: "https://jarvis.example.com/"}


def test_the_pairing_is_read_from_the_store_and_the_environment_is_not_consulted(monkeypatch):
    monkeypatch.setenv("JARVIS_DEVICE_SECRET", "cd" * 32)
    monkeypatch.setenv("JARVIS_DEVICE_ID", "from-env")
    cfg = BrainstemConfig.load(cr.MemoryStore(PAIRED))
    assert (cfg.device_id, cfg.device_secret, cfg.vercel_url) == ("mac-test", SECRET, "https://jarvis.example.com")


@pytest.mark.parametrize("account", cr.ACCOUNTS)
def test_a_missing_account_fails_closed_naming_it(account, monkeypatch):
    monkeypatch.setenv("JARVIS_" + account.upper(), "x" * 64)
    with pytest.raises(ValueError, match=account):
        cr.load(cr.MemoryStore({k: v for k, v in PAIRED.items() if k != account}))


@pytest.mark.parametrize("bad", ["a" * 63, "zz" * 32, "abc", "  "])
def test_a_secret_that_is_not_hex_of_the_right_length_is_refused_without_showing_it(bad):
    with pytest.raises(ValueError) as caught:
        cr.load(cr.MemoryStore({**PAIRED, cr.DEVICE_SECRET: bad}))
    assert bad.strip() == "" or bad not in str(caught.value)


def test_store_writes_every_account_and_refuses_an_unusable_secret():
    sink = cr.MemoryStore()
    cr.store(" mac-test ", "https://jarvis.example.com", SECRET, target=sink)
    assert cr.load(sink) == cr.DeviceCredentials("mac-test", SECRET, "https://jarvis.example.com")
    with pytest.raises(ValueError):
        cr.store("mac-test", "https://jarvis.example.com", "not-hex", target=cr.MemoryStore())


def test_a_store_that_refuses_a_write_is_an_error():
    class Refusing(cr.MemoryStore):
        def set_secret(self, secret_id, value):
            return False
    with pytest.raises(ValueError, match=cr.DEVICE_ID):
        cr.store("mac-test", "https://jarvis.example.com", SECRET, target=Refusing())


def test_the_command_asks_for_the_secret_without_echo_and_never_prints_it(monkeypatch, capsys):
    sink = cr.MemoryStore()
    monkeypatch.setattr(cr, "keychain", lambda: sink)
    asked = []
    code = cr.main(["store", "--device-id", "mac-test", "--url", "https://jarvis.example.com"],
                   ask=lambda prompt: asked.append(prompt) or SECRET)
    out = capsys.readouterr()
    assert code == 0 and asked and SECRET not in out.out + out.err
    assert cr.load(sink).device_secret == SECRET


def test_the_service_is_the_one_the_policy_names_and_none_is_an_error(monkeypatch):
    from backend.core import policy_file
    assert cr.service_name() == policy_file.section("security")["device_secret_keychain_service"]
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    with pytest.raises(ValueError, match="device_secret_keychain_service"):
        cr.service_name()
