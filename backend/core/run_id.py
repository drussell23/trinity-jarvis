"""run_id - this run of JARVIS, named once.

What "in separate runs" means to anything that counts recurrence across
sessions (the senses' ledgers: hearing outcomes, the turn trace): every
ledger of one process stamps the same id, so what two senses recorded in one
run can be told to be the same run. Random per process; it names a run, not a
person or a machine.
"""
from __future__ import annotations

import secrets

#: This run of JARVIS.
RUN: str = secrets.token_hex(8)

__all__ = ["RUN"]
