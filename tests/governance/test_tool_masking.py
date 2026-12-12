"""Stateful Tool Masking — the schema-compiler (prompt) mask + in-loop levers.

The Iron Gate rejects a GENERATE candidate emitted with too few exploration tool
calls POST-hoc, costing a whole GENERATE_RETRY. Stateful Tool Masking makes that
premature-patch state unrepresentable IN-LOOP: while below the exploration floor,
the write-tool advertisement is stripped from the prompt (Progressive Schema
Injection) and a premature final candidate is rejected + re-prompted for
exploration (the load-bearing lever, exercised live).

These tests pin the pure "schema compiler" (masked_prompt): the initial compile
strictly OMITS mutation tools, and flipping the exploration state flag (crossing
the floor) RESTORES them.
"""
from __future__ import annotations

import pytest

from backend.core.ouroboros.governance import tool_masking as tm


# A prompt shaped like providers._build_tool_section output: a read-tools block,
# the write-tools block (Iron-Gate header), then a trailing section.
_PROMPT = (
    "**Read/navigate tools:**\n"
    "- `read_file(path)` — read a file.\n"
    "- `search_code(query)` — ripgrep the repo.\n\n"
    "**Write tools (Iron-Gate-governed, env: JARVIS_TOOL_EDIT_ALLOWED=true):**\n"
    "- `edit_file(path, old_text, new_text)` — surgical find-and-replace.\n"
    "- `write_file(path, content)` — create or overwrite.\n"
    "- `delete_file(path)` — remove a file.\n\n"
    "**External MCP tools:**\n"
    "- `mcp_foo(x)` — external.\n\n"
)
# The route contract's masked_tools today (route_gate_contract).
_WRITE = frozenset({"edit_file", "write_file", "delete_file"})


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for v in ("JARVIS_TOOL_MASKING_ENABLED", "JARVIS_TOOL_MASK_REJECT_CAP"):
        monkeypatch.delenv(v, raising=False)
    yield


# ===========================================================================
# A. masked_prompt — the schema compiler (mandate 4 core assertion)
# ===========================================================================


def test_initial_compile_omits_mutation_tools():
    """Below the exploration floor → the write-tools block is stripped; the
    read/navigate + MCP sections survive intact."""
    out = tm.masked_prompt(_PROMPT, explore_count=0, floor=2, withheld=_WRITE)
    assert "edit_file" not in out
    assert "write_file" not in out
    assert "delete_file" not in out
    assert "**Write tools" not in out
    # ...read + downstream sections preserved.
    assert "read_file(path)" in out
    assert "search_code(query)" in out
    assert "External MCP tools" in out and "mcp_foo" in out


def test_flag_flip_restores_mutation_tools():
    """At/above the floor (state flag flipped) → the prompt is unchanged: mutation
    tools are restored verbatim."""
    out = tm.masked_prompt(_PROMPT, explore_count=2, floor=2, withheld=_WRITE)
    assert out == _PROMPT
    assert "edit_file" in out and "write_file" in out and "**Write tools" in out


def test_partial_exploration_still_masked():
    # 1 of 2 required calls → still below floor → still masked.
    out = tm.masked_prompt(_PROMPT, explore_count=1, floor=2, withheld=_WRITE)
    assert "write_file" not in out


def test_masking_disabled_is_passthrough(monkeypatch):
    monkeypatch.setenv("JARVIS_TOOL_MASKING_ENABLED", "false")
    out = tm.masked_prompt(_PROMPT, explore_count=0, floor=2, withheld=_WRITE)
    assert out == _PROMPT                      # unchanged — legacy behavior


def test_masked_prompt_never_raises_on_garbage():
    assert tm.masked_prompt(_PROMPT, explore_count="x", floor="y", withheld=_WRITE) == _PROMPT  # type: ignore[arg-type]


# ===========================================================================
# B. withhold_tool_advertisements — entry-based, fail-open surgery
# ===========================================================================


def test_withhold_all_entries_removes_the_whole_block():
    out = tm.withhold_tool_advertisements(_PROMPT, _WRITE)
    assert "**Write tools" not in out and "edit_file" not in out
    assert "read_file(path)" in out and "mcp_foo" in out


def test_withhold_some_entries_keeps_the_rest_of_the_block():
    out = tm.withhold_tool_advertisements(_PROMPT, frozenset({"delete_file"}))
    assert "delete_file" not in out
    assert "**Write tools" in out and "edit_file(path" in out and "write_file(path" in out


def test_withhold_drops_an_entrys_own_continuation_lines_only():
    p = ("**W:**\n- `a(x)` — one.\n    a detail.\n- `b(y)` — two.\n    b detail.\n"
         "  shared trailer:\n    shared detail.\n\nrest\n")
    out = tm.withhold_tool_advertisements(p, frozenset({"b"}))
    assert out == "**W:**\n- `a(x)` — one.\n    a detail.\n  shared trailer:\n    shared detail.\n\nrest\n"


def test_withhold_nothing_or_absent_tool_is_unchanged():
    assert tm.withhold_tool_advertisements(_PROMPT, frozenset()) == _PROMPT
    assert tm.withhold_tool_advertisements(_PROMPT, frozenset({"no_such_tool"})) == _PROMPT


def test_withhold_failopen_on_empty():
    assert tm.withhold_tool_advertisements("", _WRITE) == ""
    assert tm.withhold_tool_advertisements(None, _WRITE) is None  # type: ignore[arg-type]


def test_withhold_failopen_when_block_runs_to_eof():
    # header present but no terminating blank line → don't risk corrupting.
    p = "x\n\n**Write tools (Iron-Gate-governed):**\n- `edit_file(p)`"
    assert tm.withhold_tool_advertisements(p, _WRITE) == p


def test_withholding_the_write_tools_matches_the_old_block_strip_on_the_real_section():
    """Byte-identical to main's lever 1 on the real tool section: the old
    strip cut from the Write-tools header to its blank line."""
    from backend.core.ouroboros.governance.providers import _build_tool_section
    sec = _build_tool_section(provider_route="standard")
    i = sec.index("**Write tools")
    j = sec.index("\n\n", i)
    assert tm.withhold_tool_advertisements(sec, _WRITE) == sec[:i] + sec[j + 2:]


# ===========================================================================
# C. knobs + notice
# ===========================================================================


def test_enabled_default_on():
    assert tm.tool_masking_enabled() is True


def test_reject_cap_default_and_override(monkeypatch):
    assert tm.tool_mask_reject_cap() == 2
    monkeypatch.setenv("JARVIS_TOOL_MASK_REJECT_CAP", "5")
    assert tm.tool_mask_reject_cap() == 5
    monkeypatch.setenv("JARVIS_TOOL_MASK_REJECT_CAP", "garbage")
    assert tm.tool_mask_reject_cap() == 2


def test_force_notice_steers_to_exploration():
    note = tm.exploration_force_notice(0, 2)
    assert "read_file" in note and "search_code" in note
    assert "REJECTED" in note and "0/2" in note
