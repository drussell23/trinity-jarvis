"""A request for approval that nobody answered is denied, whatever it said about itself.

2026-12-28: ``_get_timeout_decision`` approved an unanswered request when the proposer's own
confidence was 0.85 or more and its urgency high or critical, and said "Proceeding with the action."
"""
from __future__ import annotations

import asyncio

import pytest

from backend.agi_os.voice_approval_manager import (
    ApprovalRequest,
    ApprovalStatus,
    ApprovalUrgency,
    VoiceApprovalManager,
)


class Voice:
    """Stands where the voice communicator does: keeps what was said, plays nothing."""

    def __init__(self):
        self.said = []

    async def speak(self, text, **_):
        self.said.append(text)


def _ask(urgency, confidence):
    manager, voice = VoiceApprovalManager(), Voice()
    manager._voice = voice
    manager.configure_quiet_hours(enabled=False)      # at night a low-urgency request is put off, never asked
    request = ApprovalRequest(action_type="fix_error", target="a file", confidence=confidence, reasoning="because",
                              urgency=urgency, timeout=0.05, allow_auto_approval=False)
    return manager, voice, asyncio.run(manager.request_approval(request))


@pytest.mark.parametrize("urgency", list(ApprovalUrgency))
@pytest.mark.parametrize("confidence", [0.0, 0.85, 1.0])
def test_silence_is_never_a_yes(urgency, confidence):
    manager, voice, response = _ask(urgency, confidence)
    assert response.approved is False and response.status is ApprovalStatus.TIMED_OUT
    assert response.response_method == "timeout" and manager._stats["timed_out"] == 1
    assert voice.said[-1] == "No response received. Cancelling the action." and len(voice.said) == 2


def test_an_unanswered_request_leaves_nothing_pending():
    manager, _, response = _ask(ApprovalUrgency.CRITICAL, 1.0)
    assert manager._pending_requests == {} and manager._request_responses == {} and manager._resolved_responses == {}
    assert manager.get_pending_request_summary() is None and response.confidence_used == 1.0


def test_a_cancelled_request_leaves_no_answer_behind_for_the_next_one():
    async def cancelled_as_its_answer_arrives():
        manager = VoiceApprovalManager()
        manager._voice = Voice()
        manager.configure_quiet_hours(enabled=False)
        request = ApprovalRequest(action_type="fix_error", target="a file", confidence=0.5, reasoning="because",
                                  timeout=30.0, allow_auto_approval=False)
        asking = asyncio.ensure_future(manager.request_approval(request))
        for _ in range(100):
            if request.request_id in manager._request_responses:
                break
            await asyncio.sleep(0)
        manager._resolved_responses[request.request_id] = "an answer nobody will read"
        asking.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asking
        return manager

    manager = asyncio.run(cancelled_as_its_answer_arrives())
    assert manager._pending_requests == {} and manager._request_responses == {} and manager._resolved_responses == {}


def test_no_code_is_left_that_decides_for_a_silent_user():
    assert not hasattr(VoiceApprovalManager, "_get_timeout_decision")
