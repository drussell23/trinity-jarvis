"""
refusal - a step that will NOT run, by decision: the task ends there.

WHY
---
2026-11-23 12:32 and 12:33, live. JARVIS was not sure "texas edit" meant
TextEdit and declined the step with a question: "Did you mean TextEdit? Say it
again and I'll do it." The question went back to the PLANNER as a failed step.
The planner planned the same step again -- three, four times, each declined
with the same words -- and the user heard nothing for sixteen and eighteen
seconds. The second time, the planner then got round the decline: it wrote an
AppleScript and ran it as a shell command, and the document was changed by a
path that never asked.

A decline that asks the user something, an approval the user did not give, a
policy that forbids the step: none of these is an error a better plan fixes.
They are DECISIONS. Handing one to a planner as a retryable failure invites
exactly what happened -- retry, then route around it.

WHAT
----
:class:`Refusal` is the typed outcome: ``is_terminal`` (the task ends) and
``allow_replan`` (never, for these). Where a step is declined
(``runtime_task_orchestrator._authorize``) and where a step's own handler
answers with a question for the user, a Refusal is made; the orchestrator
runs NO step of a plan that holds a question (:attr:`Refusal.halts_plan`);
the deep brain's task (``voice_deep_brain.DeepTask.refuse``) ends its
planning loop on any refusal -- the same way it ends on a pause -- so there
is no further round in which to plan again or reach for a shell; and the
turn says the refusal's words, scrubbed, at once.

Pure data. NEVER raises.
"""
from __future__ import annotations

from dataclasses import dataclass

#: JARVIS needs the user to say something before it can act (who, which app).
QUESTION = "question"
#: The user was asked to approve it and did not.
NOT_APPROVED = "not_approved"
#: A rule forbids it as planned (an unsigned message, a kill switch).
POLICY = "policy"


@dataclass(frozen=True)
class Refusal:
    """Why a step will not run, and what the user is told."""

    kind: str
    #: What is said to the user, as it was written (scrubbed where it is spoken).
    said: str
    #: The task ends here: nothing else of it runs.
    is_terminal: bool = True
    #: The goal may not be planned again, by another step or another tool, in this turn.
    allow_replan: bool = False

    @property
    def halts_plan(self) -> bool:
        """Does NOTHING of its plan run? A question does: the request is not
        understood until it is answered, and "say it again" restates all of
        it. A step the user declined to approve, or a rule forbade, was
        decided before anything ran -- the plan's other steps were not in
        question and go on; the task then ends, and is not planned again."""
        return self.kind == QUESTION

    def spoken(self) -> str:
        """:attr:`said` as it may be spoken, logged or kept: through the one scrub."""
        try:
            from backend.core.action_descriptor import scrubbed
            return scrubbed(self.said) or "I didn't do that."
        except Exception:  # noqa: BLE001 -- unread is unsaid
            return "I didn't do that."


def of_result(result: object) -> "Refusal | None":
    """The Refusal a step's own result is, or None: a handler that could not
    act and answers with words FOR THE USER (``addressed_to_user``, not
    succeeded) is asking them -- a question, never a failure to plan around."""
    if isinstance(result, dict) and result.get("addressed_to_user") and result.get("success") is False:
        said = str(result.get("result") or result.get("question") or "").strip()
        if said:
            return Refusal(QUESTION, said)
    return None


__all__ = ["NOT_APPROVED", "POLICY", "QUESTION", "Refusal", "of_result"]
