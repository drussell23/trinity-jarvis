"""redaction - keeping secrets out of what leaves the machine, shared by the desktop engine and O+V.

The redactor (``egress_redactor``: token shapes, high-entropy strings, the
marker) and the spoken-secret rules (``spoken_secrets``: secrets as people
say them) lived in O+V's governance tree, though the voice memory, the
session log, the vault, the command line and the vision engine use them
too, and a consumer build carries no O+V (docs/architecture/
desktop_distribution.md D2; reports/ferrari-pr2-audit-2026-11-25.md §4).
They import nothing from O+V. Their old O+V names are the same modules
(``backend.core.module_identity.moved``), so O+V's callers and every test
patching them reach this code.

Nothing is imported here: each module is imported by name.
"""
