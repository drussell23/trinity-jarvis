"""The live-fire driver passes only on THIS run's op (paper §114.8 defect 18).

``scripts/attach_livefire.py`` passed when any of four substrings appeared
anywhere in ``debug.log`` -- from any operation, any sensor, or the prompt
itself -- read from the newest ``bt-*`` folder by modification time, and it
set a ``JARVIS_PROVIDER_OVERRIDE`` only the plan simulator reads. Its verdict
(:func:`judge`) now needs, all for the op id it submitted: the hoist line in
its own session's log, a provider's ``multi_modal`` line for that op, the op's terminal message on the comm wire, the
operator's ``--expect`` words in what that message says, and no
``op.attachment`` (withheld) event on the event spine. Nothing here boots a
harness or calls a provider.
"""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest

from scripts import attach_livefire as lf

OP = "op-019da893-d0aa-7000-8000-000000000001-voice"
OTHER = "op-019da893-d0aa-7000-8000-000000000002-voice"
HOIST_ONLY = f"[IntakeRouter] attachments_hoisted op={OP} kind=user_provided hash8=ece18c59 source=voice_human\n"
SENT = f"[ClaudeProvider] multi_modal op={OP} blocks=1 attachments=1 bytes=900 kinds=[user_provided]\n"
HOIST = HOIST_ONLY + SENT
REPLY = "The PDF says the bug is a division by zero at line 42 of compute.py."


def _decision(reason: str = REPLY, op_type: str = "DECISION"):
    return [{"type": "INTENT", "payload": {"goal": "read the pdf"}},
            {"type": op_type, "payload": {"outcome": "noop", "reason_code": "noop", "reason": reason}}]


def test_this_ops_hoist_terminal_message_and_reply_pass():
    verdict = lf.judge(OP, HOIST, _decision(), [], "division by zero at line 42")
    assert verdict.passed and verdict.reply == REPLY and verdict.hoist_line.startswith("[IntakeRouter]")


def test_the_words_anywhere_else_in_the_log_do_not_pass():
    """The old check: any operation, any line, the prompt itself."""
    log = HOIST + f"[Prompt] op={OTHER} please explain the division by zero at line 42 of compute.py\n"
    verdict = lf.judge(OP, log, _decision(reason="I could not read the attachment."), [],
                       "division by zero at line 42")
    assert not verdict.passed
    assert any("does not contain" in f for f in verdict.failures)


def test_another_ops_hoist_line_does_not_count():
    log = HOIST_ONLY.replace(OP, OTHER) + HOIST_ONLY.replace(OP, OP + "-retry") + SENT
    verdict = lf.judge(OP, log, _decision(), [], "division by zero")
    assert not verdict.passed and len(verdict.failures) == 1 and "attachments_hoisted" in verdict.failures[0]


def test_an_op_that_never_ended_does_not_pass():
    verdict = lf.judge(OP, HOIST, [{"type": "INTENT", "payload": {"reason": REPLY}}], [], "division by zero")
    assert not verdict.passed and any("never ended" in f for f in verdict.failures)


def test_a_postmortem_is_an_ending_but_its_words_must_still_match():
    assert lf.judge(OP, HOIST, _decision(op_type="POSTMORTEM"), [], "line 42").passed
    assert not lf.judge(OP, HOIST, _decision(reason="timeout", op_type="POSTMORTEM"), [], "line 42").passed


def test_a_withheld_attachment_event_for_this_op_fails_and_one_for_another_op_does_not():
    withheld = {"kind": "op.attachment", "say": "a.pdf withheld: route background", "data": {"op_id": OP}}
    other = {"kind": "op.attachment", "say": "b.png withheld", "data": {"op_id": OTHER}}
    assert not lf.judge(OP, HOIST, _decision(), [withheld], "line 42").passed
    assert lf.judge(OP, HOIST, _decision(), [other, {"kind": "op.completed", "data": {"op_id": OP}}],
                    "line 42").passed


def test_the_words_must_be_in_the_terminal_message_not_an_earlier_one():
    messages = [{"type": "INTENT", "payload": {"goal": REPLY}},
                {"type": "DECISION", "payload": {"outcome": "noop", "reason": "nothing to change"}}]
    verdict = lf.judge(OP, HOIST, messages, [], "division by zero")
    assert not verdict.passed and verdict.reply is None


@pytest.mark.parametrize("expect", ["Division By Zero AT LINE 42", "the pdf SAYS"])
def test_the_expected_words_match_whatever_their_case(expect):
    assert lf.judge(OP, HOIST, _decision(), [], expect).passed


def test_empty_expect_never_passes():
    verdict = lf.judge(OP, HOIST, _decision(), [], "  ")
    assert not verdict.passed and verdict.reply is None
    assert verdict.failures == ["no --expect words to look for"]


def test_the_multi_modal_line_is_required_and_only_this_ops_counts():
    unsent = HOIST_ONLY + "[ClaudeProvider] multi_modal op=- blocks=1\n"
    unsent += f"[ClaudeProvider] multi_modal op={OTHER} blocks=1\n"
    verdict = lf.judge(OP, unsent, _decision(), [], "line 42")
    assert not verdict.passed and verdict.multi_modal_line is None
    assert any("multi_modal" in f for f in verdict.failures)
    verdict = lf.judge(OP, HOIST, _decision(), [], "line 42")
    assert verdict.passed and verdict.multi_modal_line.endswith("kinds=[user_provided]")


@pytest.mark.parametrize("tag", ["[ClaudeProvider]", "[PrimeProvider]", "[DoublewordProvider]"])
def test_any_provider_that_routing_picked_counts(tag):
    log = HOIST_ONLY + f"{tag} multi_modal op={OP} blocks=1 attachments=1\n"
    verdict = lf.judge(OP, log, _decision(), [], "line 42")
    assert verdict.passed and verdict.multi_modal_line.startswith(tag)


def test_a_line_that_is_not_a_providers_does_not_count():
    log = HOIST_ONLY + f"[IntakeRouter] multi_modal op={OP} blocks=1\n"
    assert not lf.judge(OP, log, _decision(), [], "line 42").passed


def test_the_recorder_keeps_only_its_op_and_wakes_on_the_end():
    async def go():
        rec = lf.OpRecorder(OP)

        def msg(op, kind):
            return SimpleNamespace(op_id=op, msg_type=SimpleNamespace(value=kind), payload={"reason": kind})
        await rec.send(msg(OTHER, "DECISION"))
        assert not rec.ended.is_set() and rec.messages == []
        await rec.send(msg(OP, "HEARTBEAT"))
        assert not rec.ended.is_set()
        await rec.send(msg(OP, "DECISION"))
        assert rec.ended.is_set() and [m["type"] for m in rec.messages] == ["HEARTBEAT", "DECISION"]
    asyncio.run(go())


def test_expect_is_required_on_the_command_line():
    with pytest.raises(SystemExit):
        lf._parse_args(["a.pdf", "what does it say"])
    assert lf._parse_args(["a.pdf", "q", "--expect", "w"]).expect == "w"


def test_the_driver_sets_no_override_nothing_reads_and_guesses_no_session_folder():
    source = inspect.getsource(lf)
    assert "JARVIS_PROVIDER_OVERRIDE" not in source
    assert "JARVIS_VISION_SENSOR_ENABLED" not in source
    assert "st_mtime" not in source
