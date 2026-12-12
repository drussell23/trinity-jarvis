#!/usr/bin/env python3
"""Diagnose the JARVIS screen unlock -- eradicated.

ERADICATED (2026-11-20). This script read the macOS login password out of the
keychain in cleartext (``find-generic-password -w``) and typed it into the lock
screen to see what happened. JARVIS never stores, reads or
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

sys.path.insert(0, str(Path(__file__).resolve().parent))   # this checkout

from backend.security.credential_eradication import refuse  # noqa: E402


def main() -> int:
    return refuse("diagnose_unlock.py")


if __name__ == "__main__":
    sys.exit(main())
