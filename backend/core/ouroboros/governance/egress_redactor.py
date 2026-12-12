"""Moved to ``backend.core.redaction.egress_redactor`` (it imports nothing from O+V, and the
desktop engine and a consumer build use it). This name is the same module
(``module_identity.moved``): an import or a patch of it reaches that code."""
from __future__ import annotations

from backend.core.module_identity import moved
from backend.core.redaction.egress_redactor import *  # noqa: F401,F403 -- for readers of this name's types

moved(__name__, "backend.core.redaction.egress_redactor")
