"""A paired device's credentials, read from the Keychain at run time.

The device id, its shared secret and the cloud URL are three Keychain items
(accounts ``device_id``, ``device_secret``, ``vercel_url``) under one service,
named once in ``brain_selection_policy.yaml``
(``security.device_secret_keychain_service``). The Apple apps read the same
items (``KeychainStore``, ``DeviceCredentialKey``); a test holds the account
names and the service equal on both sides.

They are never read from the environment: an environment variable is visible
to ``ps eww``, inherited by every child, and was once written into a tracked
Xcode scheme. A missing item is an error that names the account, never a value.

Store them once after pairing::

    python3 -m brainstem.credentials store --device-id <id> --url <cloud url>

The secret is asked for at a prompt that does not echo, so it is in no shell
history and no process list.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import dataclass
from typing import Dict, Mapping, Optional, Protocol, Sequence

DEVICE_ID = "device_id"
DEVICE_SECRET = "device_secret"
VERCEL_URL = "vercel_url"
#: The accounts, in the order the Apple apps declare them (``DeviceCredentialKey``).
ACCOUNTS = (DEVICE_ID, DEVICE_SECRET, VERCEL_URL)
#: The shared secret is 32 bytes, written as hex.
SECRET_HEX_LENGTH = 64


class SecretStore(Protocol):
    def get_secret(self, secret_id: str) -> Optional[str]: ...

    def set_secret(self, secret_id: str, value: str) -> bool: ...


class MemoryStore:
    """Credentials in memory only: for tests and headless CI (no Keychain)."""

    def __init__(self, values: Optional[Mapping[str, str]] = None) -> None:
        self._values: Dict[str, str] = dict(values or {})

    def get_secret(self, secret_id: str) -> Optional[str]:
        return self._values.get(secret_id)

    def set_secret(self, secret_id: str, value: str) -> bool:
        self._values[secret_id] = value
        return True


def service_name() -> str:
    """The Keychain service the policy names; ValueError when it names none."""
    from backend.core import policy_file

    named = str(policy_file.section("security").get("device_secret_keychain_service") or "").strip()
    if not named:
        raise ValueError("brain_selection_policy.yaml names no security.device_secret_keychain_service")
    return named


def keychain() -> SecretStore:
    """The login Keychain under the policy's service (``KeychainBackend``)."""
    from backend.core.secret_manager import KeychainBackend

    return KeychainBackend(service_name=service_name())


@dataclass(frozen=True)
class DeviceCredentials:
    device_id: str
    device_secret: str
    vercel_url: str


def is_secret(value: str) -> bool:
    text = value.strip()
    return len(text) >= SECRET_HEX_LENGTH and len(text) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in text)


def load(store: Optional[SecretStore] = None) -> DeviceCredentials:
    """The paired credentials; ValueError naming the first missing or unusable
    account (its value is never part of the message)."""
    source = store if store is not None else keychain()
    found = {account: (source.get_secret(account) or "").strip() for account in ACCOUNTS}
    for account in ACCOUNTS:
        if not found[account]:
            raise ValueError(f"the Keychain holds no {account}: pair this Mac, then run "
                             "python3 -m brainstem.credentials store")
    if not is_secret(found[DEVICE_SECRET]):
        raise ValueError(f"the Keychain's {DEVICE_SECRET} is not {SECRET_HEX_LENGTH}+ hex characters")
    return DeviceCredentials(found[DEVICE_ID], found[DEVICE_SECRET], found[VERCEL_URL].rstrip("/"))


def store(device_id: str, url: str, secret: str, target: Optional[SecretStore] = None) -> None:
    """Write the three items; ValueError when the secret is unusable or a write fails."""
    if not is_secret(secret):
        raise ValueError(f"a device secret is {SECRET_HEX_LENGTH}+ hex characters")
    sink = target if target is not None else keychain()
    for account, value in ((DEVICE_ID, device_id.strip()), (DEVICE_SECRET, secret.strip()), (VERCEL_URL, url.strip())):
        if not value or not sink.set_secret(account, value):
            raise ValueError(f"could not write {account} to the Keychain")


def main(argv: Optional[Sequence[str]] = None, ask=getpass.getpass) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m brainstem.credentials", description="a paired device's credentials in the Keychain")
    commands = parser.add_subparsers(dest="command", required=True)
    put = commands.add_parser("store", help="store this Mac's pairing in the Keychain")
    put.add_argument("--device-id", required=True)
    put.add_argument("--url", required=True, help="the cloud URL the pairing belongs to")
    commands.add_parser("check", help="say whether the Keychain holds a usable pairing (never its value)")
    args = parser.parse_args(argv)
    try:
        if args.command == "store":
            store(args.device_id, args.url, ask("Device secret (hidden): "))
        load()
    except ValueError as exc:
        print(f"[brainstem] {exc}", file=sys.stderr)
        return 1
    print("[brainstem] the Keychain holds a usable pairing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
