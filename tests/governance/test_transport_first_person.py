"""The production cockpit transcript talks, in Claude Code's block layout.

Pins the 2026-10-20 design the operator approved: every block opens with
``●`` at column 0 and continues with ``  ⎿``; O+V opens an op with what it
noticed and closes it with how it ended, in the first person; a hold already
announced is not announced again; and when several ops run at once, one is
followed flat while the rest are task blocks (latest step + count) that
freeze to a summary, with failures and holds breaking through.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from rich.text import Text

from backend.core.ouroboros.governance import claude_style_transport as cst
from backend.core.ouroboros.ui.block_store import BlockStore, block_lines


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    for name in ("JARVIS_CLAUDE_STYLE_TOOL_TIMING", "JARVIS_OV_FOCUS_MODE",
                 "JARVIS_CLAUDE_STYLE_LINE_CHARS", "JARVIS_OV_VOICE_PHRASEBOOK"):
        monkeypatch.delenv(name, raising=False)
    from backend.core.ouroboros.governance import intent_prompter as _ip
    monkeypatch.setattr(_ip, "is_master_flag_enabled", lambda: False)
    from backend.core.ouroboros.battle_test import narrative_channel as _nc
    from backend.core.ouroboros.battle_test import op_block_buffer as _ob
    from backend.core.ouroboros.battle_test import tool_render_store as _ts
    _nc.reset_default_channel_for_tests()
    _ob.reset_default_buffer_for_tests()
    _ts.reset_default_store_for_tests()
    from backend.core.ouroboros.governance import flag_registry as fr
    fr.reset_default_registry()
    yield
    _nc.reset_default_channel_for_tests()
    _ob.reset_default_buffer_for_tests()
    fr.reset_default_registry()


class _Console:
    def __init__(self) -> None:
        self.prints: List[str] = []

    def print(self, text: Any, **_kw: Any) -> None:
        self.prints.append(str(text))


def _msg(kind: str, op: str, **payload: Any) -> Any:
    return SimpleNamespace(msg_type=SimpleNamespace(value=kind), op_id=op, payload=payload)


class _Cockpit:
    """The transport plus a cockpit's receiving side: mirrored lines and
    frozen blocks land in one transcript, live blocks in the live area."""

    def __init__(self, *, mine=(), blocks=True) -> None:
        self.lines: List[str] = []
        self.t = cst.ClaudeStyleTransport(_Console())
        self.t.markup_mirror = self.lines.append
        self.t._focus._is_operators = lambda op: op in mine
        self.store = BlockStore(on_freeze=lambda b: self.lines.extend(block_lines(b)),
                                on_live=lambda _b: None)
        if blocks:
            self.t.block_sink = self.store.apply

    def send(self, kind: str, op: str, **payload: Any) -> None:
        asyncio.run(self.t.send(_msg(kind, op, **payload)))

    def plain(self) -> List[str]:
        return [Text.from_markup(ln).plain for ln in self.lines]

    def text(self) -> str:
        return "\n".join(self.plain())

    def live_task(self, op: str) -> List[str]:
        for b in self.store.live():
            if b.op_id == op and b.kind == "pipeline":
                return [Text.from_markup(x).plain for x in b.meta.get("task") or []]
        return []

    def start(self, op: str, goal: str, files=("tests/test_x.py",)) -> None:
        self.send("INTENT", op, goal=goal, target_files=list(files), risk_tier="SAFE_AUTO")

    def tool(self, op: str, name="read_file", args="backend/x.py", result="a\nb\n") -> None:
        self.send("HEARTBEAT", op, tool_name=name, tool_args_summary=args, tool_starting=True)
        self.send("HEARTBEAT", op, tool_name=name, tool_args_summary=args,
                  result_preview=result, status="success", duration_ms=13.0)


GOAL = "`backend/x.py` has no corresponding test module. CREATE `tests/test_x.py`."


# ---------------------------------------------------------------------------
# One op: the layout and the voice
# ---------------------------------------------------------------------------


def test_an_op_opens_with_what_o_v_noticed_at_column_zero():
    c = _Cockpit()
    c.start("op-1", GOAL)
    first = c.plain()[0]
    assert first.startswith("● ") and "backend/x.py has no tests yet, so I'm writing some." in first
    assert "TestFailure" not in c.text() and "SAFE_AUTO" not in c.text()


def test_a_tool_is_a_column_zero_block_without_its_timing():
    c = _Cockpit()
    c.start("op-1", GOAL)
    c.tool("op-1")
    head = next(ln for ln in c.plain() if "Read(" in ln)
    assert head.startswith("● Read(") and "13ms" not in head
    result = c.plain()[c.plain().index(head) + 1]
    assert result.startswith("  ⎿")


def test_tool_timing_is_an_opt_in(monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_STYLE_TOOL_TIMING", "true")
    c = _Cockpit()
    c.start("op-1", GOAL)
    c.tool("op-1")
    assert any("13ms" in ln for ln in c.plain())


def test_a_landing_is_said_with_its_commit_and_no_recap_line():
    c = _Cockpit()
    c.start("op-1", GOAL)
    c.send("DECISION", "op-1", outcome="applied", reason_code="verified_landed",
           commit_sha="1a2b3c4", diff_summary="tests/test_x.py", duration_s=41.0)
    last = c.plain()[-1]
    assert last == "● Done. tests/test_x.py is verified and committed as 1a2b3c4 (41.0s)."
    assert not any(ln.lstrip().startswith(("✓", "✻")) for ln in c.plain())


def test_a_failure_says_why_in_words():
    c = _Cockpit()
    c.start("op-1", GOAL)
    c.send("DECISION", "op-1", outcome="failed", reason_code="l2_soft_stop_retries_exhausted:1",
           target_files=["tests/test_x.py"], terminal_state="failed", duration_s=60.0)
    assert c.plain()[-1] == "● I couldn't finish tests/test_x.py: I ran out of repair attempts (1m 0s)."


def test_the_models_own_words_continue_the_closing_block():
    c = _Cockpit()
    c.start("op-1", GOAL)
    c.send("DECISION", "op-1", outcome="noop", reason_code="noop",
           reason="The file already covers this.", duration_s=3.0)
    assert c.plain()[-2].startswith("● Nothing to change in tests/test_x.py")
    assert c.plain()[-1].startswith("  ⎿") and "already covers this" in c.plain()[-1]


def test_a_hold_is_said_once_and_a_run_states_its_reason_once():
    c = _Cockpit()
    for op, f in (("op-1", "a.md"), ("op-1", "a.md"), ("op-2", "b.md")):
        c.send("DECISION", op, outcome="escalated", reason_code="self_modification_unsanctioned_source",
               target_files=[f], terminal_state="blocked", duration_s=4.0)
    said = [ln for ln in c.plain() if ln.startswith("● ")]
    # Terminal holds are BLOCKED: a refusal, not a question (nothing waits).
    assert said == [
        "● I won't change a.md on my own: that's part of my own governance. "
        "If it should change, that's yours to make.",
        "● I also won't change b.md, for the same reason.",
    ]


def test_a_notice_keeps_the_op_open_so_its_landing_is_still_said():
    """notify_apply used to drop the op's state, so the landing that followed
    found no op and was never shown."""
    c = _Cockpit()
    c.start("op-1", GOAL)
    c.send("DECISION", "op-1", outcome="notify_apply", reason_code="notify_apply",
           target_files=["tests/test_x.py"])
    c.send("DECISION", "op-1", outcome="applied", reason_code="verified_landed",
           commit_sha="9f3e2a1", diff_summary="tests/test_x.py", duration_s=12.0)
    text = c.text()
    assert "I'll apply my change to tests/test_x.py with a notice" in text
    assert "committed as 9f3e2a1" in text


# ---------------------------------------------------------------------------
# Several ops: focus and background
# ---------------------------------------------------------------------------


def test_an_op_out_of_focus_is_a_task_block_not_lines():
    c = _Cockpit()
    c.start("op-a", GOAL)
    c.start("op-b", "Make the retry policy one constant.", files=("backend/r.py",))
    c.tool("op-b", args="backend/r.py")
    assert not any("I'll make the retry policy" in ln for ln in c.plain())
    assert not any("backend/r.py)" in ln for ln in c.plain())
    task = c.live_task("op-b")
    assert task[0].startswith("● I'll make the retry policy one constant.")
    assert task[1].startswith("  ⎿") and "Read(backend/r.py)" in task[1]


def test_a_background_op_ends_as_one_summary_with_its_record():
    c = _Cockpit()
    c.start("op-a", GOAL)
    c.start("op-b", "Make the retry policy one constant.", files=("backend/r.py",))
    c.tool("op-b", args="backend/r.py")
    c.send("DECISION", "op-b", outcome="applied", reason_code="verified_landed",
           commit_sha="9f3e2a1", diff_summary="backend/r.py", duration_s=38.0)
    head, line = c.plain()[-2:]
    assert head.startswith("● I'll make the retry policy one constant.")
    assert line.startswith("  ⎿  Done. backend/r.py is verified and committed as 9f3e2a1 (38.0s)")
    assert "1 step" in line and "/expand op-b" in line      # no spine here: named by its op id, never a made-up o-N
    from backend.core.ouroboros.battle_test.op_block_buffer import get_default_buffer
    ref = line.rsplit("/expand ", 1)[1].strip()
    record = get_default_buffer().lookup(ref)
    assert record is not None and any("Read(" in Text.from_markup(x).plain for x in record.lines)


def test_a_background_failure_breaks_through_in_full():
    c = _Cockpit()
    c.start("op-a", GOAL)
    c.start("op-b", "Make the retry policy one constant.", files=("backend/r.py",))
    c.send("DECISION", "op-b", outcome="failed", reason_code="review_expired",
           target_files=["backend/r.py"], terminal_state="failed", duration_s=300.0)
    assert any(ln.startswith("● I couldn't finish backend/r.py: nobody reviewed it")
               for ln in c.plain())


def test_the_operators_op_takes_focus_and_focus_moves_on():
    c = _Cockpit(mine={"op-goal"})
    c.start("op-a", GOAL)
    c.start("op-goal", "Lift the retry policy into constants.", files=("backend/r.py",))
    assert c.t._focus.current() == "op-goal"
    assert any("I'll lift the retry policy" in ln for ln in c.plain())
    c.send("DECISION", "op-goal", outcome="applied", reason_code="verified_landed",
           commit_sha="1a2b3c4", diff_summary="backend/r.py", duration_s=9.0)
    assert c.t._focus.current() == "op-a"
    live = {b.op_id: b for b in c.store.live() if b.kind == "pipeline"}
    assert live["op-a"].meta.get("focus") is True and "task" not in live["op-a"].meta


def test_without_a_block_renderer_a_background_op_still_ends_in_a_summary():
    c = _Cockpit(blocks=False)
    c.start("op-a", GOAL)
    c.start("op-b", "Make the retry policy one constant.", files=("backend/r.py",))
    c.send("DECISION", "op-b", outcome="applied", reason_code="verified_landed",
           commit_sha="9f3e2a1", diff_summary="backend/r.py", duration_s=38.0)
    assert c.plain()[-1].startswith("  ⎿  Done. backend/r.py is verified")


def test_lens_all_restores_the_flat_view(monkeypatch):
    monkeypatch.setenv("JARVIS_OV_FOCUS_MODE", "all")
    c = _Cockpit()
    c.start("op-a", GOAL)
    c.start("op-b", "Make the retry policy one constant.", files=("backend/r.py",))
    assert any("I'll make the retry policy" in ln for ln in c.plain())


# ---------------------------------------------------------------------------
# The model's reason is asked for, not optional
# ---------------------------------------------------------------------------


def test_the_tool_call_grammar_requires_a_bounded_preamble():
    """Optional, the 30B skipped it on essentially every round, so every 🗣
    line was the synthetic template."""
    from backend.core.ouroboros.governance import providers
    schema = providers.build_response_json_schema(
        frozenset({providers._TOOL_SCHEMA_VERSION}))

    def shapes(node):
        if isinstance(node, dict):
            if "tool_calls" in (node.get("properties") or {}):
                yield node
            for v in node.values():
                yield from shapes(v)
        elif isinstance(node, list):
            for v in node:
                yield from shapes(v)
    found = list(shapes(schema))
    assert found, "no tool-call shape in the response grammar"
    for shape in found:
        assert "preamble" in shape["required"]
        assert shape["properties"]["preamble"].get("minLength") == 1


# ---------------------------------------------------------------------------
# Supporting seams
# ---------------------------------------------------------------------------


def test_a_file_of_a_removed_worktree_is_named_by_its_repo_path(tmp_path):
    """An op's worktree is deleted once it lands; a diff rendered after that
    read `.worktrees/<op>/tests/x.py` and never matched the op's `tests/x.py`."""
    from backend.core.ouroboros.battle_test.file_updates import display_path
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".worktrees").mkdir()
    gone = repo / ".worktrees" / "ouroboros__auto__bt-1-abc" / "tests" / "test_x.py"
    assert display_path(str(gone)) == "tests/test_x.py".replace("/", __import__("os").sep)
    assert display_path(str(repo / "backend" / "a.py")).endswith("a.py")


def test_arrange_expands_the_followed_op_and_shows_the_others_as_tasks():
    from backend.core.ouroboros.ui.block_protocol import Block
    from backend.core.ouroboros.ui.pipeline_view import arrange

    def pipe(op, seq, **meta):
        return Block(id=op, seq=seq, rev=1, kind="pipeline", state="live", op_id=op,
                     lines=(f"{op} expanded",), meta=meta)
    blocks = [pipe("op-a", 1, collapsed="a one-line", task=["a task", "  ⎿  Read(x)"]),
              pipe("op-b", 2, collapsed="b one-line", focus=True, generating=False)]
    assert arrange(blocks, rows=None) == ["a task", "  ⎿  Read(x)", "op-b expanded"]
    # The cockpit's own selection still wins.
    assert arrange(blocks, rows=None, focused_op="op-a")[0] == "op-a expanded"


def test_an_op_whose_decision_never_comes_lets_focus_go(monkeypatch):
    """Focus is held until the op's decision says how it ended; a decision
    that never arrives must not hold the transcript for good."""
    monkeypatch.setenv("JARVIS_CLAUDE_STYLE_CLOSE_GRACE_S", "1")
    c = _Cockpit()

    async def run():
        await c.t.send(_msg("INTENT", "op-a", goal=GOAL, target_files=["tests/test_x.py"]))
        await c.t.send(_msg("INTENT", "op-b", goal="Make it one constant.",
                            target_files=["backend/r.py"]))
        c.t._pipeline_phase("op-a", "COMPLETE")
        assert c.t._focus.current() == "op-a"          # its decision may still come
        await asyncio.sleep(1.3)
        assert c.t._focus.current() == "op-b" and "op-a" not in c.t._op_state
    asyncio.run(run())


def test_a_decision_inside_the_grace_is_still_said(monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_STYLE_CLOSE_GRACE_S", "1")
    c = _Cockpit()

    async def run():
        await c.t.send(_msg("INTENT", "op-a", goal=GOAL, target_files=["tests/test_x.py"]))
        c.t._pipeline_phase("op-a", "COMPLETE")
        await c.t.send(_msg("DECISION", "op-a", outcome="applied", reason_code="verified_landed",
                            commit_sha="1a2b3c4", duration_s=5.0))
        await asyncio.sleep(1.3)                        # the expiry finds nothing to end
    asyncio.run(run())
    assert c.plain()[-1].startswith("● Done. tests/test_x.py is verified and committed as 1a2b3c4")
