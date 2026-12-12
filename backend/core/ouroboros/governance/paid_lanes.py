"""O+V's half of the paid-lane authority, which moved to ``backend.core.paid_lanes``.

The authority imports nothing from O+V (the desktop engine asks it, and a
consumer build carries no O+V). What only O+V knows registers into it from
here, each imported only when first asked -- as the authority did before the
move:

* ``economic_state``'s veto: a lane the economic ledger observed refusing for
  lack of money is unavailable while that observation stands;
* Aegis, which can hold every paid lane's credentials.

This name is the same module as the authority (``module_identity.moved``):
an import or a patch of ``governance.paid_lanes`` reaches the code that runs.
The kernel imports it at boot, before anything dispatches; so does every O+V
module that names it.
"""
from __future__ import annotations

from typing import Optional, Tuple

from backend.core import paid_lanes as _authority
from backend.core.module_identity import moved
from backend.core.paid_lanes import *  # noqa: F401,F403 -- for readers of this name's types

#: The names O+V registers under.
ECONOMIC_VETO = "economic_state"
AEGIS_CREDENTIALS = "aegis"


def _economic_veto(names: Tuple[str, ...]) -> Optional[str]:
    """The economic ledger's standing ECONOMIC observation for a lane known
    by *names*, or None."""
    from backend.core.ouroboros.governance.economic_state import ECONOMIC, economic_view

    for name in names:
        view = economic_view(name) or {}
        if view.get("state") == ECONOMIC:
            return str(view.get("reason") or "observed out of funds")
    return None


def _aegis_holds_credentials() -> bool:
    from backend.core.ouroboros.aegis.client import is_enabled

    return bool(is_enabled())


_authority.register_veto(ECONOMIC_VETO, _economic_veto)
_authority.register_credential_source(AEGIS_CREDENTIALS, _aegis_holds_credentials)

moved(__name__, "backend.core.paid_lanes")
