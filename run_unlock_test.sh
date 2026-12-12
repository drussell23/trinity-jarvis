#!/bin/bash
# JARVIS screen unlock test -- ERADICATED (2026-11-20).
#
# This ran diagnose_unlock.py, which read the macOS login password out of the
# keychain and typed it into the lock screen. JARVIS never stores, reads or
# types that password (the 2026-08-07 rule, backend/security/credential_eradication.py),
# so this refuses before asking anything. The old script is in git history.
python3 -I "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/backend/security/credential_eradication.py" \
    refuse run_unlock_test.sh
exit 3
