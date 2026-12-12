#!/usr/bin/env python3
"""Check and sync the screen unlock password -- eradicated.

ERADICATED (2026-11-20). This script read the macOS login password out of one keychain item in cleartext and
copied it into a second one. JARVIS never stores, reads or
types the macOS login password (the 2026-08-07 rule; written down in
``backend/security/credential_eradication.py``): lock-screen keystrokes land in
a SecureEventInput void, and a stored copy is a liability readable by any
process running as the user. Running it now refuses and names the replacement.
The file is kept so the name keeps pointing at the reason; the old body is in
git history.

If an old copy of the password is still in your keychain, remove it:

    security delete-generic-password -s <service> -a <account>

for each pair in ``credential_eradication.eradicated_credentials()``.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # this checkout

from backend.security.credential_eradication import refuse  # noqa: E402


def main() -> int:
    return refuse("backend/check_and_sync_password.py")


if __name__ == "__main__":
    sys.exit(main())
