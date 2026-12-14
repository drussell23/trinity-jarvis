"""What a failed step says about itself never carries the secret the user spoke.

2026-11-23 09:55, live: "jarvis is my test code is four hundred and a one
thousand five hundred and ninety nine tip" was refused, and the refusal --
"Did not work: <the sentence> (declined: not done -- it needed your approval
(<the sentence>), and it was not approved)" -- went word for word into the
kernel's log, the console's log, the turn trace and the turn's memory record.
Every one of those already passes through the one redactor; it did not know
"my test code is ..." was a code. These are the exact lines, at each seam.
"""
from __future__ import annotations

import pytest

from backend.core import action_descriptor as ad
from backend.core import session_log, turn_trace, voice_memory

HEARD = "jarvis is my test code is four hundred and a one thousand five hundred and ninety nine tip"
SAID_AGAIN = "four hundred and a one thousand five hundred and ninety nine"
ENVELOPES = [
    f"[UNIFIED] Processing: '{HEARD}' [request_id=audiod-b9a8b9dd2f6d]",
    f"[RuntimeTask] task-b4db75b08c51: {HEARD}",
    f"[DAGExecutor] node-0 FAILED: declined: not done -- it needed your approval ({HEARD}), and it was not approved",
    f"[RuntimeTask] the remember fact failed: declined: not done -- it needed your approval ({HEARD}), "
    "and it was not approved",
    f"Did not work: {HEARD} (declined: not done -- it needed your approval ({HEARD}), and it was not approved)",
    f"› {HEARD}",
    '🎙 heard, not for JARVIS: “no drivers my test code is four hundred and eighty one nine two”',
]
#: 2026-11-23 12:35, the next live run: a sentence JARVIS IGNORED (the wake word was
#: misheard) was kept in the log with its number, the "four" written as "for".
IGNORED = '🎙 heard, not for JARVIS: “eight drivers remember that my test code is for eight one five nine continuing”'


def test_a_sentence_that_was_not_for_jarvis_is_scrubbed_like_any_other_line():
    kept = session_log.scrubbed_line(IGNORED + "\n")
    assert "eight one five nine" not in kept and "for eight" not in kept
    assert kept == '🎙 heard, not for JARVIS: “eight drivers remember that my test code is [REDACTED] continuing”\n'


@pytest.mark.parametrize("line", ENVELOPES)
def test_the_session_log_keeps_none_of_it(line):
    kept = session_log.scrubbed_line(line + "\n")
    assert SAID_AGAIN not in kept and "eighty one nine two" not in kept
    assert "[REDACTED" in kept and kept.endswith("\n")
    assert "test code is" in kept                          # the line is still readable: only the number went


def test_the_turns_memory_record_keeps_none_of_it():
    record = (f"user: {HEARD}\ndid: remember_fact -> Did not work: {HEARD} (declined: not done -- it needed your "
              f"approval ({HEARD}), and it was not approved)\nJARVIS: I couldn't save that test code because the "
              "request needed your approval and it wasn't approved, so nothing was remembered.")
    kept, found = voice_memory.scrub(record, voice_memory.secret_values(record))
    assert found >= 3 and SAID_AGAIN not in kept and "[REDACTED" in kept
    actions, found = voice_memory.scrub_actions(
        [{"name": "remember_fact", "arguments": {"fact": "The operator's test code is 401599"},
          "outcome": ["Did not work", HEARD]}])
    assert found >= 2 and "401599" not in str(actions) and SAID_AGAIN not in str(actions)


def test_the_turn_trace_keeps_none_of_it():
    record = {"schema": "turn_trace.1", "turn_id": "audiod-b9a8b9dd2f6d", "text": HEARD, "outcome": "answered",
              "spans": [{"name": "step.remember_fact", "status": "error", "attrs": {
                  "error.message": f"declined: not done -- it needed your approval ({HEARD}), and it was not approved"}}]}
    kept = str(turn_trace.scrubbed(record))
    assert SAID_AGAIN not in kept and "[REDACTED" in kept


def test_the_step_as_it_is_asked_about_and_refused_keeps_none_of_it():
    step = ad.describe({"description": HEARD, "capability": "forget_fact",
                        "args": {"fact": f"The operator's test code is {SAID_AGAIN}"}}, words=HEARD)
    said = step.said()
    assert said.startswith("forget fact: The operator's test code is [REDACTED") and SAID_AGAIN not in said
    refusal = f"not done -- it needed your approval ({said}), and it was not approved"
    assert SAID_AGAIN not in refusal
