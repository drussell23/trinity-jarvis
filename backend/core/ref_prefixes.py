"""ref_prefixes -- every short reference prefix, once, with its one owner.

WHY
---
A person reads ``o-82`` in the cockpit, greps the supervisor's log for it,
types ``/expand t-3`` or ``/btw cancel a-2``. A short reference only works if
its prefix names ONE kind of thing. Each store used to choose its own letter,
and four letters came to mean two things each: ``t-`` was a tool body and a
background command, ``s-`` a ``/btw`` aside and a foreground session, ``m-`` a
transcript milestone and a Moltbook post, ``p-`` a permission decision and a
reasoning chain's unnamed plan -- and ``o-`` was the event spine's operation
number and, with no spine in the process, the op-block buffer's own per-run
count, the same numbers for different operations.

WHAT
----
Every prefix of one or two letters minted anywhere in ``backend`` is declared
here: the prefix, what one names, and the module that mints it. The owner
imports its prefix from here; nothing else spells it. Two guards, in
``tests/core/test_ref_prefixes.py``:

* every prefix is unique (no exceptions, no allowlist), and
* no literal one- or two-letter ``x-`` prefix appears anywhere else in
  ``backend`` -- so a new kind of reference is declared here first, where a
  collision is seen before it ships.

Longer prefixes (``unit-``, ``saga-``, ``task-``) name themselves; they are
not declared here.

``KEY_NAMES`` are prompt_toolkit's modifier spellings (``c-x``, ``s-tab``):
key names in the cockpit's key map, never references. They live here so the
second guard sees every short prefix, and they are kept apart from ``REFS``.

The event spine's families (``o f i v``) are the spine's numbers: each is
issued from one counter kept on disk (``event_spine.Ids``), so a number is
never issued twice, across processes and restarts.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

#: The shape of every declared prefix: one or two lowercase letters and "-".
SHAPE = re.compile(r"^[a-z]{1,2}-$")


@dataclass(frozen=True)
class Ref:
    prefix: str
    names: str
    owner: str


# -- an operation's and a battle-test session's own ids ------------------------------------------
OPERATION_ID = "op-"
BATTLE_SESSION = "bt-"

# -- the event spine's families (backend.core.event_spine.ID_PREFIX) -----------------------------
OP = "o-"
FINDING = "f-"
INCIDENT = "i-"
TURN = "v-"

# -- the cockpit's stores ------------------------------------------------------------------------
TOOL_BODY = "t-"
DIFF = "d-"
NARRATIVE = "n-"
MILESTONE = "ms-"
BACKGROUND_COMMAND = "bg-"

# -- governance archives and rings ---------------------------------------------------------------
ASIDE = "a-"
SESSION = "s-"
MOLT_POST = "m-"
PERMISSION = "p-"
QA = "q-"
REPAIR_BRANCH = "b-"
TIMELINE = "r-"
COMMIT_AUTHORITY = "c-"
BOOKMARK = "bk-"
LINK_FRAME = "l-"
CONTEXT_MANIFEST = "mf-"
PHASE_BOUNDARY_CALL = "pb-"
GRANT = "ga-"
META_GOAL = "mg-"
MEMORY_ADMISSION = "ma-"
WORKSPACE_CHECKPOINT = "cp-"
REFACTOR_CHECKPOINT = "rc-"
UTTERANCE = "u-"
COMPUTER_USE_SESSION = "cu-"
WEBSOCKET_REQUEST = "ws-"
DOUBLEWORD_OP = "dw-"
WAKEUP = "wk-"
CONSOLE_FOLD = "fd-"

#: A context ledger entry's prefix, per entry kind (one ledger per op).
CONTEXT_ENTRY: Dict[str, str] = {
    "file_read": "cf-", "tool_call": "ct-", "error": "ce-", "decision": "cd-", "question": "cq-",
}
#: The context ledger's prefix for an entry of a kind it does not know.
CONTEXT_ENTRY_OTHER = "cx-"

_SPINE = "backend.core.event_spine"
_GOV = "backend.core.ouroboros.governance"
_BT = "backend.core.ouroboros.battle_test"

REFS: Tuple[Ref, ...] = (
    Ref(OPERATION_ID, "an operation's engine id (op-<uuid7>-<origin>)", f"{_GOV}.operation_id"),
    Ref(BATTLE_SESSION, "a battle-test session (its folder)", f"{_BT}.harness"),
    Ref(OP, "an operation (the spine's number; the op-block buffer shows it)", _SPINE),
    Ref(FINDING, "a sense's finding", _SPINE),
    Ref(INCIDENT, "an incident", _SPINE),
    Ref(TURN, "a spoken turn", _SPINE),
    Ref(TOOL_BODY, "a tool result's body", f"{_BT}.tool_render_store"),
    Ref(DIFF, "a diff", f"{_BT}.diff_archive"),
    Ref(NARRATIVE, "a narrative frame", f"{_BT}.narrative_channel"),
    Ref(MILESTONE, "an APPLY / VERIFY / commit milestone", f"{_BT}.transcript_milestones"),
    Ref(BACKGROUND_COMMAND, "a command running in the background", f"{_BT}.command_plane"),
    Ref(ASIDE, "a /btw aside", f"{_GOV}.side_channel"),
    Ref(SESSION, "a foreground session (its log is kept on disk)", f"{_GOV}.foreground_session"),
    Ref(MOLT_POST, "a Moltbook post (kept in SQLite)", f"{_GOV}.moltbook"),
    Ref(PERMISSION, "a permission decision", f"{_GOV}.permission_decision_archive"),
    Ref(QA, "a fast-path answer", f"{_GOV}.fast_path_qa"),
    Ref(REPAIR_BRANCH, "an L2 repair branch", f"{_GOV}.repair_tree_archive"),
    Ref(TIMELINE, "an operation timeline entry", f"{_GOV}.operation_timeline"),
    Ref(COMMIT_AUTHORITY, "a commit authority decision", f"{_GOV}.commit_authority_archive"),
    Ref(BOOKMARK, "a conversation bookmark", f"{_GOV}.conversation_repl"),
    Ref(LINK_FRAME, "a Body-Engine link frame", f"{_GOV}.link_protocol"),
    Ref(CONTEXT_MANIFEST, "an op's context manifest", f"{_GOV}.context_manifest"),
    Ref(PHASE_BOUNDARY_CALL, "a phase-boundary prompt", f"{_GOV}.inline_prompt_gate_runner"),
    Ref(GRANT, "a remembered inline permission grant", f"{_GOV}.inline_permission_memory"),
    Ref(META_GOAL, "an aggregated meta goal", f"{_GOV}.meta_goal_aggregator"),
    Ref(MEMORY_ADMISSION, "a memory admission pass", f"{_GOV}.memory_admission"),
    Ref(WORKSPACE_CHECKPOINT, "a workspace checkpoint", f"{_GOV}.workspace_checkpoint"),
    Ref(REFACTOR_CHECKPOINT, "a multi-file refactor checkpoint", f"{_GOV}.multi_file_refactor"),
    Ref(UTTERANCE, "an utterance on the duplex audio link", f"{_GOV}.comms.duplex.audio_state_ipc"),
    Ref(COMPUTER_USE_SESSION, "a computer-use session", "backend.core.computer_use_bridge"),
    Ref(WEBSOCKET_REQUEST, "a websocket request", "backend.api.unified_websocket"),
    Ref(DOUBLEWORD_OP, "a DoubleWord operation with no op id", f"{_GOV}.doubleword_provider"),
    Ref(WAKEUP, "a scheduled wakeup", f"{_GOV}.schedule_wakeup"),
    Ref(CONSOLE_FOLD, "a text folded in the kernel's console", "backend.core.console_view"),
) + tuple(Ref(prefix, f"a context ledger {kind.replace('_', ' ')} entry", f"{_GOV}.context_ledger")
          for kind, prefix in CONTEXT_ENTRY.items()) + (
    Ref(CONTEXT_ENTRY_OTHER, "a context ledger entry of another kind", f"{_GOV}.context_ledger"),
)

#: prompt_toolkit's modifier spellings in the cockpit's key map: key names, not references.
KEY_CTRL = "c-"
KEY_SHIFT = "s-"
KEY_NAMES: Tuple[str, ...] = (KEY_CTRL, KEY_SHIFT)


def ref_of(prefix: str) -> Optional[Ref]:
    """The declared reference whose prefix is *prefix* (None: not declared)."""
    return next((ref for ref in REFS if ref.prefix == prefix), None)


def kind_of(ref: str) -> Optional[Ref]:
    """What *ref* (``t-3``, ``bk-2``) names, by its prefix; None when its
    prefix is not declared. Every prefix ends at its first ``-``."""
    head, dash, _rest = str(ref or "").partition("-")
    return ref_of(head + dash) if dash else None


def value_of(node: Any) -> Optional[str]:
    """The prefix an AST expression spells: ``ref_prefixes.NAME`` (or a bare
    ``NAME`` imported from here) naming a declared prefix or key name gives
    its value; anything else (another module, another constant) gives None. For a module's own source pins: its constant is the
    registry's, and the registry's tests pin the bytes."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
            and node.value.id == "ref_prefixes":
        name = node.attr
    elif isinstance(node, ast.Name):
        name = node.id
    else:
        return None
    value = globals().get(name)
    return value if isinstance(value, str) and name.isupper() and (
        ref_of(value) is not None or value in KEY_NAMES) else None


__all__ = ["CONTEXT_ENTRY", "CONTEXT_ENTRY_OTHER", "KEY_NAMES", "REFS", "Ref", "SHAPE", "kind_of", "ref_of", "value_of"]
